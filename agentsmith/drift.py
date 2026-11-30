"""Drift detection: where an existing AGENTS.md disagrees with the repository.

Generating an AGENTS.md is a one-time convenience. Keeping one true is an
ongoing problem, and it is the more valuable of the two — a stale instruction
file is worse than no instruction file, because an agent will follow it
confidently into a wall.

Three classes of problem are reported, in descending severity:

``contradiction``
    The file states something the repository disproves. "Run ``npm install``"
    in a pnpm workspace. These are the ones that actively cause damage, and
    they are the only class that fails the check by default.

``stale``
    The file references a path, or imports a file, that no longer exists.
    Usually a rename nobody propagated. Harmless in isolation, corrosive in
    aggregate, because it teaches readers the file is unreliable. (A package
    script that does not exist is a contradiction: running it fails.)

``undocumented``
    A convention the repository holds strongly that the file never mentions.
    The weakest signal and the noisiest, so it is informational by default.

False positives are the enemy here. A drift checker that cries wolf gets
removed from CI within a week, so each rule below is deliberately narrow and
declines to guess.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Pattern, Sequence, Set, Tuple

from .evidence import Confidence, Finding
from .lockfiles import js_managers, lockfile_of
from .repo import EXCLUDED_DIRS, MAX_DOCUMENT_BYTES, Repo

__all__ = ["AGENT_FILES", "Drift", "check", "imports"]

#: Instruction files worth checking, in the order they are looked for.
#: GEMINI.md is last so that adding it changed no existing repository's pick.
AGENT_FILES = (
    "AGENTS.md",
    "CLAUDE.md",
    ".claude/CLAUDE.md",
    ".github/copilot-instructions.md",
    ".cursorrules",
    ".cursor/rules/agentsmith.mdc",
    "GEMINI.md",
)

#: An instruction to use a package manager: its name and a subcommand that
#: installs, adds or runs. The bare word "yarn" appears in prose constantly
#: ("we migrated off yarn"), so every manager needs a subcommand.
PACKAGE_MANAGERS = {
    "npm": re.compile(r"\bnpm (install|ci|run|i)\b"),
    "pnpm": re.compile(r"\bpnpm (install|run|add|i)\b"),
    "yarn": re.compile(r"\byarn (install|add|run)\b"),
    "bun": re.compile(r"\bbun (install|run|add)\b"),
}

#: Subcommands that take package names, so `-g` or a package manager as the
#: package means the line installs a tool rather than the project.
INSTALLING = frozenset({"install", "i", "add"})

#: A package that is itself a package manager: `npm install -g pnpm`,
#: `npm i -g npm@11` install the tool the repository uses.
MANAGER_PACKAGE_RE = re.compile(r"^(npm|pnpm|yarn|bun|corepack|@pnpm/exe)(@\S*)?$")

GLOBAL_FLAG_RE = re.compile(r"(^|\s)(-g|--global|--location[= ]global)(?=\s|$)")

#: Words that, earlier in the same sentence, turn a command into one the
#: reader is told not to run, or one the project used to run: "never run
#: `npm install` here", "we migrated from npm", "use pnpm, not `npm install`".
NEGATION_RE = re.compile(
    r"\b(?:never|not|no longer|don'?t|do not|doesn'?t|does not|avoid|instead of|"
    r"rather than|stop using|deprecated|wrong|incorrect|outdated|obsolete|"
    r"forbidden|used to|(?:migrated|migrating|moved|moving|switched|switching)"
    r"(?: away)? from)\b",
    re.IGNORECASE,
)

#: "Don't forget to run `npm install`" tells the reader to run it.
REMINDER_RE = re.compile(r"\b(?:don'?t|do not)\s+forget\b", re.IGNORECASE)

#: A sentence addressed to people who install the package, not to people who
#: work on the repository: "users can add it with `yarn add x`".
END_USER_RE = re.compile(
    r"\b(?:end[- ]users?|users?|consumers?|downstream|dependents|"
    r"(?:your|their) own (?:project|app|application))\b",
    re.IGNORECASE,
)

#: A fenced block introduced, or labelled, as what not to do.
COUNTER_EXAMPLE_RE = re.compile(
    r"\b(?:wrong|bad|don'?t|do not|never|avoid|incorrect|anti-?pattern)\b"
    r"|\u274c|\u2717|\u2718|\U0001f6ab",
    re.IGNORECASE,
)

#: Words that say a referenced path is not expected in a checkout: it is
#: made later, generated, ignored, or gone on purpose.
ABSENCE_CUE_RE = re.compile(
    r"\b(?:creates?|created|creating|copy|copies|copied|add (?:a )?new|new \w+ as|"
    r"deleted|removed|recreate|generated|gitignored|ignored|untracked|"
    r"will (?:be )?(?:write|written|produce|produced)|output)\b",
    re.IGNORECASE,
)

#: Where a sentence ends, in text whose code spans have been blanked out:
#: terminal punctuation, a blank line, or the start of a list item, heading
#: or table row. A single newline does not end one, because instruction
#: files are hard-wrapped.
SENTENCE_END_RE = re.compile(
    r"[.!?](?=\s|$)|\n[ \t]*\n|\n(?=[ \t]*(?:[-*+]|\d+[.)])[ \t])"
    r"|\n(?=[ \t]*#)|\n(?=[ \t]*\|)"
)

#: Looks like a repo path: has a slash or a known source extension, no spaces,
#: no URL scheme, no glob.
PATH_LIKE = re.compile(
    r"^(?!https?:)(?!.*[\s*?])"
    r"(?=.*[/.])"
    r"[\w./@\[\]-]+"
    r"(\.\w{1,6}|/)$"
)

#: The same shape, but containing placeholders: `data/<slug>/facts.toml`,
#: `src/**/*.test.ts`, `docs/{name}.md`. Requires a slash — a bare `*.test.ts`
#: describes a naming convention, not a file anyone expects to exist.
PLACEHOLDER_PATH_LIKE = re.compile(r"^(?!https?:)[\w./@<>{}*…\[\]-]+$")

#: Placeholder tokens inside one path segment. `[id]` is deliberately absent:
#: Next.js, expo-router, and SvelteKit use literal bracketed names, so a
#: bracketed path is first checked as the real file it usually is.
PLACEHOLDER_TOKEN = re.compile(
    r"<[^<>/]+>|\{[^{}/]+\}|\*"
    r"|(?<![A-Za-z])(?:N{3,}|X{3,}|x{3,}|YYYY(?:-MM(?:-DD)?)?)(?![A-Za-z])"
)

#: Brackets are tried as a placeholder only after the literal reading fails,
#: so `docs/[topic].md` still resolves when it was meant as a template. The
#: cost: a route renamed within the same directory (`[id]` to `[slug]`) is
#: missed. That miss is accepted — the alternative is reporting every
#: bracketed template as a missing file.
BRACKET_TOKEN = re.compile(r"\[[^\[\]/]+\]")

#: A whole segment standing for "some directories here".
ELLIPSIS_SEGMENTS = frozenset({"**", "...", "…"})

SCRIPT_RE = re.compile(r"\b(npm|pnpm|yarn|bun)[ \t]+run[ \t]+([\w:.-]+)")
# npm interprets options after the name, up to the command end or its own
# argument separator. Other runners may forward those options to the script.
NPM_OPTIONS_END = re.compile(r"[`\r\n;&|]|[ \t]+--(?=\s|$)")
NPM_OPTIONAL_OR_SCOPED = re.compile(
    r"[ \t](?:(?:--if-present|--workspaces|-ws)(?:=true)?(?![=\w-])"
    r"|(?:--workspace|--prefix|-w)(?=[=\s]|$))"
)
# CICommand.render() qualifies a whole command, including arguments and chains.
SCOPED_COMMAND_RE = re.compile(r"`([^`\n]+)`[ \t]+\(in `([^`\n]+)`\)")

#: `cd web && npm run dev`, or `(cd web && npm run dev)`: everything after the
#: `&&`, up to the end of the command, runs in `web/`.
CD_COMMAND_RE = re.compile(r"(?<![\w./-])cd[ \t]+([^\s;&|`()'\"$]+)[ \t]*&&([^`\n;)]*)")

#: Source files Bun runs directly (`bun run src/index.ts`), not script names.
SOURCE_FILE_RE = re.compile(r"\.(?:[cm]?[jt]sx?)$")

#: Binaries whose name differs from the package that installs them. yarn,
#: pnpm and bun fall back to a dependency's binary when `run <name>` names
#: no script, so `yarn run tsc` is correct with `typescript` installed.
PACKAGE_BINARIES = {
    "typescript": ("tsc", "tsserver"),
    "@biomejs/biome": ("biome",),
    "@playwright/test": ("playwright",),
    "@angular/cli": ("ng",),
    "@nestjs/cli": ("nest",),
    "@changesets/cli": ("changeset",),
    "npm-run-all": ("run-s", "run-p", "npm-run-all"),
    "npm-run-all2": ("run-s", "run-p", "npm-run-all"),
    "@storybook/cli": ("storybook", "sb"),
    "@vue/cli-service": ("vue-cli-service",),
}

#: Claude Code and Gemini CLI follow `@` imports five hops deep.
MAX_IMPORT_DEPTH = 5

#: The `@path` import Claude Code and Gemini CLI resolve (`@AGENTS.md`,
#: `@./AGENTS.md`), restricted to Markdown files. `@types/node` and `@alice`
#: are not imports anyone meant, and treating them as such would report
#: packages and people as missing files.
IMPORT_RE = re.compile(r"(?<![\w`/@])@((?:\.{0,2}/)?[\w.-]+(?:/[\w.-]+)*\.md)\b", re.I)


class Drift:
    __slots__ = ("kind", "message", "severity", "source", "suggestion")

    def __init__(
        self,
        kind: str,
        severity: str,
        message: str,
        source: str,
        suggestion: Optional[str] = None,
    ) -> None:
        self.kind = kind
        self.severity = severity
        self.message = message
        self.source = source
        self.suggestion = suggestion

    def to_dict(self) -> Dict[str, str]:
        payload = {
            "kind": self.kind,
            "severity": self.severity,
            "message": self.message,
            "source": self.source,
        }
        if self.suggestion:
            payload["suggestion"] = self.suggestion
        return payload


def find_agent_file(repo: Repo) -> Optional[str]:
    for candidate in AGENT_FILES:
        if os.path.isfile(repo.path(candidate)):
            return candidate
    return None


def check(
    repo: Repo,
    findings: Sequence[Finding],
    agent_file: Optional[str] = None,
) -> Dict[str, object]:
    """Compare an instruction file, and the files it imports, against reality."""
    target = agent_file or find_agent_file(repo)
    if target is None:
        return _not_checked(
            None,
            "No instruction file found (looked for %s). Run without --check to "
            "generate one." % ", ".join(AGENT_FILES),
        )

    text = repo.read(target)
    if text is None:
        return _not_checked(
            target, "Could not read %s: %s." % (target, _unreadable(repo, target))
        )

    documents, missing, unreadable, too_deep = _with_imports(repo, target, text)
    if unreadable:
        # The rules in that file are what the agent reads, so a check that
        # skipped them would pass without having looked.
        importer, imported = unreadable[0]
        return _not_checked(
            target,
            "Could not read %s, which %s imports: %s."
            % (imported, importer, _unreadable(repo, imported)),
        )

    drift: List[Drift] = []
    for path, raw in missing:
        drift.append(
            Drift(
                kind="stale",
                severity="warning",
                message="%s imports `@%s`, which does not exist." % (path, raw),
                source=path,
                suggestion="Update or remove the import.",
            )
        )

    notes: List[str] = []
    for path, raw in too_deep:
        drift.append(
            Drift(
                kind="stale",
                severity="warning",
                message=(
                    "%s imports `@%s`, more than %d imports deep. Claude Code "
                    "and Gemini CLI stop following imports there, so an agent "
                    "never reads it, and it was not checked."
                    % (path, raw, MAX_IMPORT_DEPTH)
                ),
                source=path,
                suggestion="Import it from a file nearer the top, or inline it.",
            )
        )

    index = _ReferenceIndex(repo)
    for path, body in documents:
        drift.extend(_package_manager_drift(repo, body, path, notes))
        drift.extend(_stale_paths(repo, body, path, index))
        drift.extend(_stale_scripts(repo, body, path))

    # Whether a topic is documented is a question about everything the reader
    # loads, so a CLAUDE.md that only imports AGENTS.md is judged on both.
    combined = "\n\n".join(body for _, body in documents)
    prose = _strip_fences_but_keep_commands(combined)
    drift.extend(_undocumented(repo, findings, prose, target, combined))

    order = {"error": 0, "warning": 1, "info": 2}
    drift.sort(key=lambda d: (order.get(d.severity, 3), d.kind, d.message))

    return {
        "file": target,
        "imports": [path for path, _ in documents[1:]],
        "checked": True,
        "drift": [item.to_dict() for item in drift],
        "errors": sum(1 for d in drift if d.severity == "error"),
        "warnings": sum(1 for d in drift if d.severity == "warning"),
        "infos": sum(1 for d in drift if d.severity == "info"),
        "generated_by_agentsmith": any(
            "agentsmith:generated" in body for _, body in documents
        ),
        "notes": repo.notes + [n for n in notes if n not in repo.notes],
    }


def imports(text: str) -> List[str]:
    """`@path.md` imports in an instruction file, outside code."""
    body = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)
    body = re.sub(r"`[^`\n]*`", " ", body)
    return IMPORT_RE.findall(body)


def _not_checked(target: Optional[str], message: str) -> Dict[str, object]:
    """The result when nothing was checked. ``file`` is set when a file was
    there to check but could not be read, which the CLI treats as an error."""
    return {"file": target, "drift": [], "checked": False, "message": message}


def _unreadable(repo: Repo, relative: str) -> str:
    """Why :meth:`Repo.read` returned nothing for this path."""
    full = repo.path(relative)
    if not os.path.lexists(full):
        return "it does not exist"
    if os.path.isdir(full):
        return "it is a directory"
    if repo.too_large(relative):
        return "it is larger than %d MB, the most --check reads" % (
            MAX_DOCUMENT_BYTES // 1_000_000
        )
    try:
        with open(full, "rb"):
            pass
    except OSError as exc:
        return "it could not be opened (%s)" % (exc.strerror or exc)
    # Windows PowerShell 5.1 writes UTF-16 with `>`, which is how an
    # instruction file most often ends up in another encoding.
    return "it is not UTF-8 text"


def _with_imports(
    repo: Repo, target: str, text: str
) -> Tuple[
    List[Tuple[str, str]],
    List[Tuple[str, str]],
    List[Tuple[str, str]],
    List[Tuple[str, str]],
]:
    """The file plus everything it imports, then imports that point nowhere,
    imports of files that exist but cannot be read, and imports deeper than
    the agents follow, each as (importer, path).

    Claude Code and Gemini CLI follow `@path` imports up to five hops deep. A
    CLAUDE.md that is nothing but `@AGENTS.md` has no rules of its own, so
    checking it alone
    would find nothing and report the topics as undocumented — while the file
    the reader actually gets has all of them.
    """
    documents = [(target, _strip_frontmatter(text))]
    missing: List[Tuple[str, str]] = []
    unreadable: List[Tuple[str, str]] = []
    too_deep: List[Tuple[str, str]] = []
    seen = {os.path.normpath(target).replace(os.sep, "/")}
    queue = [(target, text, 0)]
    while queue:
        path, body, depth = queue.pop(0)
        if depth >= MAX_IMPORT_DEPTH:
            # The agent stops here too, so the rules in a deeper file are
            # never read. Saying nothing made a contradiction there invisible.
            for raw in imports(body):
                too_deep.append((path, raw))
            continue
        base = os.path.dirname(path)
        for raw in imports(body):
            if raw.startswith("/"):
                continue  # an absolute path is outside this repository
            resolved = os.path.normpath(os.path.join(base, raw)).replace(os.sep, "/")
            if resolved.startswith("..") or resolved in seen:
                continue
            seen.add(resolved)
            imported = repo.read(resolved)
            if imported is None:
                if os.path.isfile(repo.path(resolved)):
                    unreadable.append((path, resolved))
                else:
                    missing.append((path, raw))
                continue
            documents.append((resolved, _strip_frontmatter(imported)))
            queue.append((resolved, imported, depth + 1))
    return documents, missing, unreadable, too_deep


def _strip_frontmatter(text: str) -> str:
    """Drop a leading `---` YAML block, as Cursor `.mdc` rules carry.

    The frontmatter describes the rule file to the editor; its `description:`
    is not an instruction to check, and a glob in `globs:` is not a path.
    Files are read as raw bytes, so a rule saved on Windows arrives with CRLF
    line endings and sometimes a byte-order mark; both are accepted.
    """
    match = re.match(
        r"^\ufeff?---[ \t]*\r?\n.*?\r?\n---[ \t]*(\r?\n|$)", text, re.DOTALL
    )
    return text[match.end() :] if match else text


def _package_manager_drift(
    repo: Repo, text: str, source: str, notes: Optional[List[str]] = None
) -> List[Drift]:
    """The highest-value check: an instruction file naming the wrong tool.

    Only an instruction to use the other tool counts. A mention is not one:
    "never run `npm install` here", "install pnpm with `npm install -g pnpm`",
    "users can add it with `yarn add x`", a question, or a fenced block
    labelled as the wrong way are all correct sentences in a pnpm
    repository, and flagging them is the false alarm that gets a drift
    checker deleted from CI.
    """
    managers = js_managers(repo)
    if not managers:
        return []
    actual = managers[0]
    if len(managers) > 1:
        declared = _declared_manager(repo)
        if declared not in managers:
            # The generator already says to confirm which one is
            # authoritative; picking one here would make every instruction
            # for the other a contradiction.
            if notes is not None:
                note = (
                    "this repository has lockfiles for %s, and package.json "
                    "does not say which one is used, so package-manager "
                    "commands were not checked" % " and ".join(managers)
                )
                if note not in notes:
                    notes.append(note)
            return []
        actual = declared

    context = _Context(text)
    out: List[Drift] = []
    for name, pattern in PACKAGE_MANAGERS.items():
        if name == actual:
            continue
        match = next(
            (m for m in pattern.finditer(text) if context.is_instruction(m)), None
        )
        if match is None:
            continue
        out.append(
            Drift(
                kind="contradiction",
                severity="error",
                message=(
                    "%s says to use `%s` (found %r), but this repository's "
                    "lockfile is %s. An agent following this will produce a "
                    "divergent dependency tree."
                    % (source, name, match.group(0), lockfile_of(repo, actual))
                ),
                source=source,
                suggestion="Replace `%s` commands with `%s`." % (name, actual),
            )
        )
    return out


def _declared_manager(repo: Repo) -> Optional[str]:
    package = repo.read_json("package.json")
    raw = package.get("packageManager") if isinstance(package, dict) else None
    if isinstance(raw, str) and "@" in raw:
        return raw.split("@", 1)[0].strip()
    return None


class _Context:
    """Where a command sits in an instruction file, and what surrounds it."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.fences = list(_fences(text))
        masked = list(text)
        for match in re.finditer(r"`[^`\n]*`", text):
            for i in range(match.start(), match.end()):
                if masked[i] in ".!?":
                    masked[i] = " "
        for start, end, _label in self.fences:
            for i in range(start, end):
                if masked[i] != "\n":
                    masked[i] = " "
        self.masked = "".join(masked)
        self.ends = [
            (m.start(), m.end()) for m in SENTENCE_END_RE.finditer(self.masked)
        ]

    def is_instruction(self, match: "re.Match[str]") -> bool:
        if self._installs_a_tool(match):
            return False
        fence = next((f for f in self.fences if f[0] <= match.start() < f[1]), None)
        if fence is not None:
            if COUNTER_EXAMPLE_RE.search(fence[2]):
                return False
            # Inside a fence each line is its own statement; a comment such
            # as `# not npm install` still negates what follows it.
            line_start = self.text.rfind("\n", 0, match.start()) + 1
            before = self.text[line_start : match.start()]
            return not _negated(before)
        start, end = self._sentence(match.start())
        sentence = _without_code(self.text[start:end])
        before = _without_code(self.text[start : match.start()])
        if _negated(before):
            return False
        if END_USER_RE.search(sentence):
            return False
        return not (end < len(self.masked) and self.masked[end] == "?")

    def _installs_a_tool(self, match: "re.Match[str]") -> bool:
        if match.group(1) not in INSTALLING:
            return False
        rest = re.split(r"[`\n;|&)]", self.text[match.end() :], maxsplit=1)[0]
        if GLOBAL_FLAG_RE.search(rest):
            return True
        packages = [token for token in rest.split() if not token.startswith("-")]
        return any(MANAGER_PACKAGE_RE.match(token) for token in packages)

    def _sentence(self, position: int) -> Tuple[int, int]:
        start = 0
        for begin, finish in self.ends:
            if finish <= position:
                start = finish
            elif begin >= position:
                return start, begin
        return start, len(self.masked)


def _negated(prose: str) -> bool:
    return bool(NEGATION_RE.search(REMINDER_RE.sub(" ", prose)))


def _without_code(text: str) -> str:
    """Prose only: complete code spans removed, and a span the text ends inside."""
    prose = re.sub(r"`[^`\n]*`", " ", text)
    return prose.rsplit("`", 1)[0] if prose.count("`") % 2 else prose


def _fences(text: str) -> Iterator[Tuple[int, int, str]]:
    """(start, end, label) of each fenced block. The label is what says what
    the block is: its info string, a comment on its first line, and the
    nearest line of prose above it ("Wrong, do not do this:")."""
    lines = re.findall(r"[^\n]*\n|[^\n]+$", text)
    position = 0
    offsets = []
    for line in lines:
        offsets.append(position)
        position += len(line)
    opened = None  # (index, character, length)
    for index, line in enumerate(lines):
        match = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line.rstrip("\r\n"))
        if opened is None:
            if match and not (match.group(1)[0] == "`" and "`" in match.group(2)):
                opened = (index, match.group(1)[0], len(match.group(1)))
            continue
        if (
            match
            and match.group(1)[0] == opened[1]
            and len(match.group(1)) >= opened[2]
            and not match.group(2).strip()
        ):
            yield _fence(lines, offsets, opened[0], index)
            opened = None
    if opened is not None:
        yield _fence(lines, offsets, opened[0], len(lines) - 1)


def _fence(lines, offsets, first: int, last: int) -> Tuple[int, int, str]:
    label = [lines[first].strip().lstrip("`~")]
    if first + 1 < last and lines[first + 1].lstrip().startswith(("#", "//")):
        label.append(lines[first + 1])
    for index in range(first - 1, -1, -1):
        if lines[index].strip():
            label.append(lines[index])
            break
    return offsets[first], offsets[last] + len(lines[last]), " ".join(label)


class _ReferenceIndex:
    """Every project file and directory, for asking "does this exist anywhere?".

    Built from :meth:`Repo.all_files`, so in a git repository it is what git
    tracks (plus untracked files that are not ignored), with vendored
    directories excluded either way.
    """

    def __init__(self, repo: Repo) -> None:
        self.files = repo.all_files()
        self.basenames: Set[str] = {path.rsplit("/", 1)[-1] for path in self.files}
        self.directories: Set[str] = set()
        for path in self.files:
            parts = path.split("/")[:-1]
            for i in range(1, len(parts) + 1):
                self.directories.add("/".join(parts[:i]))

    def matches(self, pattern: Pattern[str], directory: bool) -> bool:
        pool = self.directories if directory else self.files
        return any(pattern.match(path) for path in pool)


def _stale_paths(
    repo: Repo, text: str, source: str, index: Optional[_ReferenceIndex] = None
) -> List[Drift]:
    """Backticked paths in the file that no longer exist on disk.

    Three readings, in order, each tried only when the previous one fails:
    the literal path; for a bare filename, the same name anywhere in the
    project ("then run `install.sh`" names a file in `automation/`, it does
    not claim one at the root); and for a path with placeholders, a glob.
    """
    index = index or _ReferenceIndex(repo)
    out: List[Drift] = []
    seen = set()
    context = _Context(text)

    for match in re.finditer(r"`([^`\n]{2,80})`", text):
        candidate = match.group(1).strip()
        if candidate in seen:
            continue
        seen.add(candidate)
        if _not_expected_to_exist(context, match.start(), candidate):
            continue

        if " " in candidate:
            continue
        if _has_placeholder(candidate):
            drift = _stale_pattern(repo, candidate, source, index)
            if drift:
                out.append(drift)
            continue
        if not PATH_LIKE.match(candidate):
            continue
        # Bare filenames with a dot are usually tool names (`package.json` is
        # a path, `Node.js` is not). Require either a slash or a plausible
        # source extension.
        if "/" not in candidate and not re.search(
            r"\.(json|toml|ya?ml|md|ts|tsx|js|jsx|py|go|rs|rb|lock|cfg|ini|txt|sh)$",
            candidate,
        ):
            continue

        probe = candidate.rstrip("/")
        if repo.exists(probe):
            continue
        # A directory the walker excluded still exists; do not report it.
        if os.path.exists(os.path.join(repo.root, probe)):
            continue
        if "/" not in probe and probe in index.basenames:
            continue
        if not _is_repo_rooted(repo, probe):
            continue
        if BRACKET_TOKEN.search(probe) and _matches_pattern(probe, index):
            continue

        out.append(
            Drift(
                kind="stale",
                severity="warning",
                message="%s references `%s`, which does not exist."
                % (source, candidate),
                source=source,
                suggestion="Update or remove the reference.",
            )
        )

    ignored = _ignored_by_git(repo, [_reference_path(d.message) for d in out])
    return [d for d in out if _reference_path(d.message) not in ignored]


def _reference_path(message: str) -> str:
    return message.split("`", 2)[1].rstrip("/")


def _ignored_by_git(repo: Repo, paths: List[str]) -> Set[str]:
    """The paths `.gitignore` matches: build output, scratch directories and
    local config are described in instruction files, and are rightly absent
    from a checkout (zod's AGENTS.md: "the gitignored `.triage/` tree")."""
    if not paths or not repo.is_git:
        return set()
    output = repo.git("check-ignore", "--no-index", "--", *paths)
    return {line.strip().rstrip("/") for line in (output or "").splitlines()}


def _not_expected_to_exist(context: "_Context", position: int, candidate: str) -> bool:
    """Is this a path the sentence says is absent, to be created, or output?

    "Copy `config.example.json` to `config.json`", "add new pages as
    `src/pages/about.tsx`", "`src/legacy.ts` was deleted; do not recreate
    it" and `.next/` are all correct instructions about files a checkout
    does not have.
    """
    first = candidate.strip("./").split("/", 1)[0]
    if first in EXCLUDED_DIRS or ("." + first) in EXCLUDED_DIRS:
        return True
    start, end = context._sentence(position)
    return bool(ABSENCE_CUE_RE.search(_without_code(context.text[start:end])))


def _is_repo_rooted(repo: Repo, probe: str) -> bool:
    """Is this path plausibly meant to be inside *this* repository?

    Instruction files legitimately reference sibling repositories, deploy
    targets, and paths on other machines. Flagging `../other-repo/` or
    `nalee-site/` as "stale" is a false positive, and a drift checker that
    cries wolf gets deleted from CI within a week.

    So a missing path is only reported when it is anchored to something that
    actually exists here: either its first segment is a real top-level entry
    (making it a repo-relative path whose tail has gone stale), or it is a bare
    filename with a source extension, which is unambiguously local.
    """
    if probe.startswith(("..", "/", "~")):
        return False

    segments = probe.split("/")
    if len(segments) == 1:
        # A bare filename. Technology names are written in backticks constantly
        # — `Node.js`, `Next.js`, `Vue.js` — and every one of them ends in a
        # real extension. Requiring lowercase separates `package.json` from
        # `Node.js` without needing a list of framework names to maintain.
        return "." in probe and probe == probe.lower()

    first = segments[0]
    return os.path.exists(os.path.join(repo.root, first))


def _has_placeholder(candidate: str) -> bool:
    segments = candidate.strip("/").split("/")
    return any(
        segment in ELLIPSIS_SEGMENTS or PLACEHOLDER_TOKEN.search(segment)
        for segment in segments
    )


def _stale_pattern(
    repo: Repo, candidate: str, source: str, index: _ReferenceIndex
) -> Optional[Drift]:
    """A path with placeholders that no longer matches any file.

    Only judged when anchored: it needs a slash, and the literal directories
    before the first placeholder must hold project files. `<your-repo>/x`
    and a gitignored `dist/*` are about places this check cannot see, so
    they are left alone rather than reported.
    """
    if "/" not in candidate.strip("/") or not PLACEHOLDER_PATH_LIKE.match(candidate):
        return None
    if candidate.startswith(("..", "/", "~")):
        return None
    segments = candidate.strip("/").split("/")
    prefix: List[str] = []
    for segment in segments:
        if segment in ELLIPSIS_SEGMENTS or PLACEHOLDER_TOKEN.search(segment):
            break
        prefix.append(segment)
    if not prefix or "/".join(prefix) not in index.directories:
        return None

    if _matches_pattern(candidate, index):
        return None
    return Drift(
        kind="stale",
        severity="warning",
        message="%s references `%s`, but no file matches it." % (source, candidate),
        source=source,
        suggestion="Update or remove the reference.",
    )


def _matches_pattern(candidate: str, index: _ReferenceIndex) -> bool:
    """Does any project file or directory match the path read as a template?"""
    segments = candidate.strip("/").split("/")
    for brackets in (False, True):
        if brackets and not BRACKET_TOKEN.search(candidate):
            break
        pattern = _placeholder_regex(segments, brackets)
        if index.matches(pattern, directory=False) or index.matches(
            pattern, directory=True
        ):
            return True
    return False


def _placeholder_regex(segments: List[str], brackets: bool = False) -> Pattern[str]:
    tokens = PLACEHOLDER_TOKEN
    if brackets:
        tokens = re.compile(
            "%s|%s" % (PLACEHOLDER_TOKEN.pattern, BRACKET_TOKEN.pattern)
        )
    parts: List[str] = []
    for i, segment in enumerate(segments):
        last = i == len(segments) - 1
        if segment in ELLIPSIS_SEGMENTS:
            parts.append("(?:[^/]+/)*" + ("[^/]+" if last else ""))
            continue
        found = list(tokens.finditer(segment))
        if not found:
            parts.append(re.escape(segment) + ("" if last else "/"))
            continue
        # A segment with a placeholder is a template for a name, and the
        # words around the placeholder are usually template too:
        # `NNNN-title.md` means "a numbered ADR", not a file whose name ends
        # in "-title". Only the extension after the last placeholder is held
        # fixed — looser than a literal reading, which is the safe direction
        # for a check whose false positives get it removed from CI.
        tail = segment[found[-1].end() :]
        extension = tail[tail.index(".") :] if "." in tail else ""
        parts.append("[^/]*" + re.escape(extension) + ("" if last else "/"))
    return re.compile("^" + "".join(parts) + "$")


def _script_contexts(text: str) -> Iterator[Tuple[str, Optional[str]]]:
    """Split the document into unqualified text and commands with explicit locations.

    A location comes from the "(in `dir/`)" this tool writes after a CI
    command, or from a `cd dir &&` in front of it, which is how a person
    writes the same thing.
    """
    start = 0
    for match in SCOPED_COMMAND_RE.finditer(text):
        yield from _cd_contexts(text[start : match.start()])
        yield match[1], match[2]
        start = match.end()
    yield from _cd_contexts(text[start:])


def _cd_contexts(text: str) -> Iterator[Tuple[str, Optional[str]]]:
    start = 0
    for match in CD_COMMAND_RE.finditer(text):
        yield text[start : match.start()], None
        yield match.group(2), match.group(1)
        start = match.end()
    yield text[start:], None


def _script_manifest(repo: Repo, directory: Optional[str]) -> Optional[str]:
    """Find the nearest package in the specified working directory or its ancestors."""
    if directory is None:
        return "package.json"
    root = Path(repo.root).resolve()
    try:
        current = (root / directory).resolve()
        if not current.is_relative_to(root) or not current.is_dir():
            return None
        while True:
            manifest = current / "package.json"
            if manifest.is_file():
                if manifest.resolve().is_relative_to(root):
                    return manifest.relative_to(root).as_posix()
                return None
            if current == root:
                return None
            current = current.parent
    except (OSError, RuntimeError, ValueError):
        return None


def _required_script_names(snippet: str) -> Iterator[Tuple[str, str]]:
    """Yield (manager, script name) for each script this command requires in
    its current package."""
    for match in SCRIPT_RE.finditer(snippet):
        manager, name = match.groups()
        if name.startswith("-"):
            continue
        if manager == "npm":
            end = NPM_OPTIONS_END.search(snippet, match.end())
            stop = end.start() if end else len(snippet)
            if NPM_OPTIONAL_OR_SCOPED.search(snippet, match.end(), stop):
                continue
        elif snippet[match.end() : match.end() + 1] == "/" or SOURCE_FILE_RE.search(
            name
        ):
            # `bun run src/index.ts` runs a file; yarn and pnpm take paths
            # to binaries the same way. Neither is a script name.
            continue
        yield manager, name


def _binaries(*packages: object) -> Set[str]:
    """Command names the packages' dependencies install, as far as their
    names tell: `eslint` from eslint, `biome` from @biomejs/biome."""
    names: Set[str] = set()
    for package in packages:
        if not isinstance(package, dict):
            continue
        for key in (
            "dependencies",
            "devDependencies",
            "optionalDependencies",
            "peerDependencies",
        ):
            deps = package.get(key)
            if not isinstance(deps, dict):
                continue
            for dep in deps:
                dep = str(dep)
                names.add(dep.rsplit("/", 1)[-1])
                names.update(PACKAGE_BINARIES.get(dep, ()))
    return names


def _stale_scripts(repo: Repo, text: str, source: str) -> List[Drift]:
    """Package scripts the file says to run that the package does not define.

    These are contradictions, not stale references: the command fails when
    an agent runs it, the same harm as naming the wrong package manager.
    """
    out: List[Drift] = []
    seen = set()
    for snippet, directory in _script_contexts(text):
        names = list(_required_script_names(snippet))
        if not names:
            continue
        manifest = _script_manifest(repo, directory)
        if manifest is None:
            continue
        package = repo.read_json(manifest)
        if not isinstance(package, dict):
            continue
        scripts = package.get("scripts", {} if directory is not None else None)
        if not isinstance(scripts, dict):
            continue
        binaries = _binaries(package, repo.read_json("package.json"))
        for manager, name in names:
            key = (manifest, name)
            if key in seen or name in scripts:
                continue
            if manager != "npm" and name in binaries:
                continue
            seen.add(key)
            out.append(
                Drift(
                    kind="contradiction",
                    severity="error",
                    message=(
                        "%s tells the reader to run `%s`, but %s defines "
                        "no such script." % (source, name, manifest)
                    ),
                    source=source,
                    suggestion="Available scripts: %s"
                    % (", ".join(sorted(scripts)[:10]) or "(none)"),
                )
            )
    return out


#: (finding key, words that show the topic is covered, what the topic is).
#: Whole words: "specific" used to count as a mention of CI.
UNDOCUMENTED_TOPICS = (
    (
        "ci-commands",
        re.compile(
            r"\b(?:ci|continuous integration|workflows?|github actions|pipelines?)\b",
            re.IGNORECASE,
        ),
        "what CI runs",
    ),
    (
        "test-framework",
        re.compile(
            r"\b(?:tests?|testing|vitest|jest|pytest|unittest|mocha|playwright|cypress)\b",
            re.IGNORECASE,
        ),
        "how to run tests",
    ),
    (
        "boundaries",
        re.compile(
            r"\b(?:do not edit|don'?t edit|never edit|hand-edit(?:ed)?|generated|"
            r"migrations?|lockfiles?)\b",
            re.IGNORECASE,
        ),
        "which paths must not be hand-edited",
    ),
    (
        "commit-convention",
        re.compile(r"\b(?:commits?|conventional)\b", re.IGNORECASE),
        "commit conventions",
    ),
)


def _undocumented(
    repo: Repo,
    findings: Sequence[Finding],
    prose: str,
    source: str,
    raw: str = "",
) -> List[Drift]:
    """Strong conventions the file never mentions.

    Deliberately conservative: only a handful of keys are checked, each with
    words whose absence really does mean the topic is missing. Reporting
    every undocumented finding would bury the two that matter. A file that
    lists the commands CI runs documents CI, whatever words it uses: kit's
    "Pre-submission Checklist" of exactly those commands was flagged because
    it never says "CI".
    """
    available = {f.key: f for f in findings if Confidence.rank(f.confidence) <= 1}
    out: List[Drift] = []
    for key, words, description in UNDOCUMENTED_TOPICS:
        if key not in available or words.search(prose):
            continue
        commands = re.findall(r"`([^`\n]+)`", available[key].rule)
        if key == "ci-commands" and any(command in raw for command in commands):
            continue
        out.append(
            Drift(
                kind="undocumented",
                severity="info",
                message=(
                    "%s does not mention %s, which this repository has a clear "
                    "convention for." % (source, description)
                ),
                source=source,
                suggestion="Run `agentsmith` to see the detected rule.",
            )
        )
    return out


def _strip_fences_but_keep_commands(text: str) -> str:
    """Remove fenced blocks for prose checks.

    Command drift is checked against the raw text (commands live in fences);
    the "is this topic documented" check runs against prose, so that a stray
    mention inside an unrelated code sample does not count as documentation.
    """
    return re.sub(r"```.*?```", " ", text, flags=re.DOTALL)
