"""Writing the rules where each coding agent looks for them.

AGENTS.md is read by Codex, Cursor, Copilot's coding agent, and others, but a
team is rarely on one tool. Claude Code reads CLAUDE.md, Gemini CLI reads
GEMINI.md, Cursor reads `.cursor/rules/*.mdc`, Copilot Chat reads
`.github/copilot-instructions.md`. Generating each of those separately would
mean five copies of the same rules drifting apart — the exact problem this
tool exists to remove.

So every target goes through the same marker/merge machinery as ``--merge``:
generated rules live between the markers, and everything outside them is
never touched. And where a tool can import a file instead of duplicating it —
Claude Code resolves ``@AGENTS.md``, Gemini CLI ``@./AGENTS.md`` — the target
is an import, not a copy.
"""

from __future__ import annotations

import os
from typing import Callable, Dict, List, Optional, Sequence

from .drift import imports
from .merge import MergeError, has_markers, merge, preview, split_managed
from .render import GENERATED_MARKER

__all__ = ["TARGETS", "Plan", "parse_targets", "plan"]

#: Target name -> conventional path, in the order they are written. AGENTS.md
#: comes first so that a CLAUDE.md or GEMINI.md written in the same run can
#: import it.
TARGETS = (
    ("agents", "AGENTS.md"),
    ("claude", "CLAUDE.md"),
    ("cursor", ".cursor/rules/agentsmith.mdc"),
    # Repository-wide instructions, applied to every request in the repository:
    # https://docs.github.com/en/copilot/how-tos/copilot-on-github/customize-copilot/add-custom-instructions/add-repository-instructions
    # (Path-specific `.github/instructions/*.instructions.md` files apply only
    # to files matching their `applyTo` glob, so they are not a target.)
    ("copilot", ".github/copilot-instructions.md"),
    # GEMINI.md is Gemini CLI's default context file, sent with every prompt,
    # and it resolves `@./file.md` imports (relative paths, five levels deep):
    # https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/gemini-md.md
    # https://github.com/google-gemini/gemini-cli/blob/main/docs/reference/memport.md
    ("gemini", "GEMINI.md"),
)

TITLES = {
    "agents": "AGENTS.md",
    "claude": "CLAUDE.md",
    "cursor": "Repository conventions",
    "copilot": "Copilot instructions",
    "gemini": "GEMINI.md",
}

#: Cursor only applies a rule file whose frontmatter says when to. An
#: always-on rule needs no `globs`.
CURSOR_FRONTMATTER = """---
description: Repository conventions derived by agentsmith from the code, configuration, and git history
alwaysApply: true
---
"""

CLAUDE_IMPORT = """Rules for this repository live in AGENTS.md, which agentsmith derives from
the code and checks for drift. Claude Code reads them through this import:

@AGENTS.md"""

#: Gemini CLI's documentation writes every relative import with a leading
#: `./`, so that is the form generated here.
GEMINI_IMPORT = """Rules for this repository live in AGENTS.md, which agentsmith derives from
the code and checks for drift. Gemini CLI reads them through this import:

@./AGENTS.md"""

#: Targets that import AGENTS.md rather than repeating its rules.
IMPORTS = {"claude": CLAUDE_IMPORT, "gemini": GEMINI_IMPORT}

#: (title, check command) -> rendered rules markdown.
Renderer = Callable[[Optional[str], str], str]


class Plan:
    """What one target would do: the content to write, or why not."""

    __slots__ = (
        "content",
        "error",
        "existing",
        "name",
        "note",
        "path",
        "summary",
        "warning",
    )

    def __init__(self, name: str, path: str) -> None:
        self.name = name
        self.path = path
        self.existing: Optional[str] = None
        self.content: Optional[str] = None  # None: nothing to write
        self.summary = ""
        self.note: Optional[str] = None
        self.warning: Optional[str] = None
        #: Set when this target must not be written. Any error stops the run.
        self.error: Optional[str] = None


def parse_targets(values: Sequence[str]) -> List[str]:
    """``["claude,cursor", "agents"]`` -> canonical order, deduplicated."""
    known = [name for name, _ in TARGETS]
    requested = set()
    for value in values:
        for part in value.split(","):
            name = part.strip().lower()
            if not name:
                continue
            if name not in known:
                raise ValueError(
                    "unknown target %r (choose from %s)" % (name, ", ".join(known))
                )
            requested.add(name)
    return [name for name in known if name in requested]


def plan(root: str, names: Sequence[str], render: Renderer) -> List[Plan]:
    """Work out every target's new content without writing anything.

    Planning everything first means a malformed file in one target stops the
    whole run before any file is written, rather than leaving the repository
    half-updated.
    """
    plans: List[Plan] = []
    resolved_root = _resolved_path(root)
    # Resolved path -> the target that writes it. `ln -s CLAUDE.md GEMINI.md`
    # makes two targets one file, and planning both rewrote it on every run,
    # alternating between the two imports. The first target in TARGETS wins.
    owners: Dict[str, str] = {}
    for name, path in TARGETS:
        if name not in names:
            continue
        item = Plan(name, path)
        full = os.path.join(root, path)
        resolved = _resolved_path(full)
        try:
            contained = os.path.commonpath([resolved_root, resolved]) == resolved_root
        except ValueError:
            contained = False
        if not contained:
            item.error = "%s points outside the repository; nothing was written" % path
            plans.append(item)
            continue
        agents_path = os.path.join(root, "AGENTS.md")
        agents_available = "agents" in names or os.path.isfile(agents_path)
        if (
            name in IMPORTS
            and agents_available
            and resolved == _resolved_path(agents_path)
        ):
            item.summary = "already links to AGENTS.md; left unchanged"
            plans.append(item)
            continue
        if resolved in owners:
            item.summary = "the same file as %s; left to that target" % owners[resolved]
            plans.append(item)
            continue
        owners[resolved] = path
        if os.path.exists(full):
            item.existing = _read(full)
            if item.existing is None:
                item.error = "%s exists but could not be read as UTF-8 text" % path
                plans.append(item)
                continue
        if name in IMPORTS:
            _plan_importer(item, render, agents_available)
        else:
            _plan_rules(item, render)
        if item.content is not None and not item.error:
            item.error = write_problem(full, root)
        plans.append(item)
    return plans


def write_problem(full: str, root: str) -> Optional[str]:
    """Why this file cannot be written, as the end of one sentence, or None.

    Checked while planning, so that a read-only AGENTS.md or a `.cursor` that
    is a file stops the run before any target is written, the way a
    malformed marker does, instead of failing with a traceback after the
    first target was already written.
    """
    real = os.path.realpath(full)
    if os.path.isdir(real):
        return "it is a directory"
    directory = os.path.dirname(real)
    ancestor = directory
    while not os.path.exists(ancestor):
        parent = os.path.dirname(ancestor)
        if parent == ancestor:
            break
        ancestor = parent
    if os.path.exists(ancestor) and not os.path.isdir(ancestor):
        return "%s is a file, not a directory" % _shown(ancestor, root)
    if os.path.exists(real) and not os.access(real, os.W_OK):
        # The rename that replaces the file would succeed in a writable
        # directory, but a read-only file is a request not to change it.
        return "it is read-only"
    if not os.access(ancestor, os.W_OK | os.X_OK):
        return "%s is not writable" % _shown(ancestor, root)
    return None


def _shown(path: str, root: str) -> str:
    """A path relative to the repository, or as given when outside it."""
    try:
        relative = os.path.relpath(path, os.path.realpath(root))
    except ValueError:  # another drive on Windows
        return path
    if relative == ".":
        return "the repository directory"
    return path if relative.startswith("..") else relative.replace(os.sep, "/")


def _resolved_path(path: str) -> str:
    resolved = os.path.realpath(path)
    # On Windows a dangling link can resolve to a textual target whose parent
    # still uses an 8.3 name (RUNNER~1). Canonicalize that existing parent too,
    # so it compares equally with the long repository path before the file is
    # created. normcase also accounts for Windows' case-insensitive paths.
    return os.path.normcase(
        os.path.join(
            os.path.realpath(os.path.dirname(resolved)), os.path.basename(resolved)
        )
    )


def _plan_rules(item: Plan, render: Renderer) -> None:
    check = "agentsmith --check"
    if item.name in ("cursor", "copilot"):
        check = "agentsmith --check --file %s" % item.path
    existing = item.existing
    if existing is None and item.name == "cursor":
        existing = CURSOR_FRONTMATTER
    body = render(_title(item.name, existing), check)
    _merge_into(item, existing or "", body)


def _plan_importer(item: Plan, render: Renderer, agents_available: bool) -> None:
    """CLAUDE.md or GEMINI.md: an import of AGENTS.md, or the rules themselves."""
    existing = item.existing or ""
    if not agents_available:
        # Importing a file that will not exist is worse than duplicating, so
        # the rules go into the file itself. CLAUDE.md is the file a bare
        # `--check` finds once AGENTS.md is absent; GEMINI.md has to be named.
        check = "agentsmith --check"
        if item.name != "claude":
            check = "agentsmith --check --file %s" % item.path
        body = render(_title(item.name, existing), check)
        _merge_into(item, existing, body)
        item.note = (
            "AGENTS.md does not exist and was not requested, so the rules are "
            "written into %s directly (add --target agents to keep one "
            "copy and import it)" % item.path
        )
        return

    outside = existing
    if has_markers(existing):
        try:
            before, _managed, after = split_managed(existing)
            outside = before + after
        except MergeError as exc:
            item.error = str(exc)
            return
    if any(_is_agents(path) for path in imports(outside)):
        item.summary = "already imports AGENTS.md; left unchanged"
        return

    body = IMPORTS[item.name]
    if not outside.strip():
        body = "# %s\n\n%s" % (TITLES[item.name], body)
    _merge_into(item, existing, body)


def _merge_into(item: Plan, existing: str, body: str) -> None:
    try:
        merged = merge(existing, body)
    except MergeError as exc:
        item.error = str(exc)
        return
    if item.existing is None:
        item.summary = "would create"
    else:
        item.summary = preview(existing, body)
        if merged == existing:
            item.summary = "already up to date"
    item.content = merged if merged != item.existing else None
    item.warning = legacy_warning(existing, item.path)


def legacy_warning(existing: str, path: str) -> Optional[str]:
    """Warn when a previous full generation sits outside the managed block.

    A file written by plain ``--out`` has the generated marker but no
    begin/end markers. Merging into it keeps every line, as promised — which
    means the old rules stay too, outside the block, never updated again.
    Deleting them would break the promise; saying nothing would leave stale
    rules in the file forever. So say it.
    """
    if GENERATED_MARKER not in existing:
        return None
    try:
        before, _managed, after = split_managed(existing)
    except MergeError:
        return None
    if GENERATED_MARKER in before + after:
        return (
            "%s contains rules from an earlier full generation outside the "
            "managed block; they will not be updated. Delete everything outside "
            "the agentsmith markers that you did not write yourself." % path
        )
    return None


def _title(name: str, existing: Optional[str]) -> Optional[str]:
    """An H1 only when the rules are the whole file.

    Merged into a file that already has content (or Cursor's frontmatter),
    the block is a section of someone else's document and must not add a
    second title to it.
    """
    if existing and existing.strip():
        try:
            before, _managed, after = split_managed(existing)
        except MergeError:
            return None
        if (before + after).strip():
            return None
    return TITLES[name] if name != "cursor" else None


def _is_agents(path: str) -> bool:
    return os.path.normpath(path).replace(os.sep, "/") == "AGENTS.md"


def _read(path: str) -> Optional[str]:
    try:
        # newline="" keeps CRLF line endings; see merge.merge().
        with open(path, encoding="utf-8", newline="") as handle:
            return handle.read()
    except (OSError, UnicodeDecodeError):
        return None
