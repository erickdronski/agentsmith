"""Explain default instruction discovery from a repository working directory.

Separate tool policies keep discovery independent of generation and --check.
The inventory contains repository-relative paths and reasons, never file bodies.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Iterator, Optional

from .drift import MAX_INSTRUCTION_BYTES, imports
from .repo import Repo, RepoError

CODEX_BUDGET = 32 * 1024
MAX_IMPORTS = 256
PROBLEMS = {"blocked", "missing", "truncated", "unreadable", "limit"}
SCOPE = (
    "Static preview for default settings inside this repository. "
    "Personal settings, managed policies, additional roots and live agent behavior "
    "can change the result."
)
DOCS = {
    "codex": "https://developers.openai.com/codex/guides/agents-md/",
    "claude": "https://code.claude.com/docs/en/memory",
    "cursor": "https://cursor.com/docs/context/rules",
    "copilot": "https://docs.github.com/en/copilot/how-tos/copilot-on-github/customize-copilot/add-custom-instructions/add-repository-instructions",
    "gemini": "https://geminicli.com/docs/cli/gemini-md/",
}


class _Tree:
    """Hold the declared root fixed even if the process launched elsewhere."""

    def __init__(self, repo: Repo, working: str) -> None:
        self.root = Path(repo.root).resolve()
        try:
            location = (self.root / working).resolve(strict=True)
            if not working or not location.is_dir():
                raise ValueError
            self.cwd = location.relative_to(self.root)
        except (ValueError, RuntimeError, OSError) as exc:
            raise RepoError(
                "--effective needs an existing directory inside the repository"
            ) from exc
        self.chain = [*reversed(self.cwd.parents), self.cwd]

    def contains(self, path: Path) -> bool:
        """Check the resolved target before accessing a file through any symlink."""
        try:
            (self.root / path).resolve().relative_to(self.root)
            return True
        except (OSError, RuntimeError, ValueError):
            return False

    def exists(self, path: Path) -> bool:
        return os.path.lexists(self.root / path)

    def candidates(self, *names: str) -> list[Path]:
        """Ancestors precede children. Ignore unrelated siblings."""
        return [d / n for d in self.chain for n in names if self.exists(d / n)]


class _View:
    """The ordered evidence for one tool."""

    def __init__(self, tree: _Tree, tool: str, note: str) -> None:
        self.tree = tree
        self.tool = tool
        self.note = note
        self.files: list[dict] = []
        self.seen: set[Path] = set()
        self.import_count = 0

    def add(self, path: Path, status: str, reason: str, **evidence) -> None:
        self.files.append(
            dict(path=path.as_posix(), status=status, reason=reason, **evidence)
        )

    def read(self, path: Path, reason: str) -> Optional[str]:
        """Never silently drop a present but uninspectable instruction."""
        source = self.tree.root / path
        if not self.tree.contains(path):
            self.add(
                path, "blocked", reason + ". Target leaves the repository or loops"
            )
            return None
        if not self.tree.exists(path):
            self.add(path, "missing", reason + ". File does not exist")
            return None
        try:
            if not source.is_file():
                self.add(path, "unreadable", reason + ". Expected a regular file")
                return None
            with source.open("rb") as handle:
                raw = handle.read(MAX_INSTRUCTION_BYTES + 1)
            if len(raw) > MAX_INSTRUCTION_BYTES:
                self.add(path, "limit", reason + ". Exceeds 1 MiB inspection limit")
                return None
            if b"\0" in raw:
                raise ValueError
            text = raw.decode("utf-8")
        except (OSError, ValueError):
            self.add(path, "unreadable", reason + ". Check permissions and UTF-8 text")
            return None
        if not text.lstrip("\ufeff").strip():
            self.add(path, "empty", reason + ". Contains no instructions")
            return None
        return text

    def include(
        self, path: Path, reason: str, depth: int = 0, text: Optional[str] = None
    ) -> None:
        """Resolve relative Markdown imports only for tools that expand them."""
        if path in self.seen:
            self.add(path, "repeat", reason + ". Already visited")
            return
        self.seen.add(path)
        if text is None:
            text = self.read(path, reason)
        if text is None:
            return
        self.add(path, "expected", reason, bytes=len(text.encode()))
        if self.tool not in {"claude", "gemini"}:
            return
        for raw in dict.fromkeys(imports(text)):
            # A depth cap alone still allows an enormous fan-out.
            if self.import_count >= MAX_IMPORTS:
                if self.import_count == MAX_IMPORTS:
                    self.add(
                        path,
                        "limit",
                        f"More than {MAX_IMPORTS} imports for {self.tool}",
                    )
                    self.import_count += 1
                break
            self.import_count += 1
            child = Path(os.path.normpath(path.parent / raw))
            via = f"Imported by {path.as_posix()}"
            if child.is_absolute() or ".." in child.parts:
                self.add(child, "blocked", via + ". Outside repository")
            elif depth >= (4 if self.tool == "claude" else 5):
                self.add(child, "limit", via + ". Import depth limit reached")
            else:
                self.include(child, via, depth + 1)

    def rules(self, folder: Path, extension: str) -> Iterator[Path]:
        """Walk just the relevant rule directory without following directory links."""
        if not self.tree.exists(folder):
            return
        if not self.tree.contains(folder):
            self.add(folder, "blocked", "Rules directory escapes the repository")
            return
        root = self.tree.root / folder
        if not root.is_dir():
            self.add(folder, "unreadable", "Expected a rules directory")
            return

        def onerror(error: OSError) -> None:
            self.add(folder, "unreadable", "Could not list all rules")

        for base, dirs, files in os.walk(root, onerror=onerror):
            relative = Path(base).relative_to(self.tree.root)
            for name in sorted(dirs):
                if (Path(base) / name).is_symlink():
                    self.add(relative / name, "blocked", "Directory link skipped")
            dirs.sort()
            for name in sorted(files):
                if name.endswith(extension):
                    yield relative / name

    def result(self) -> dict:
        return {
            "note": self.note,
            "documentation": DOCS[self.tool],
            "files": self.files,
        }


def _codex(tree: _Tree) -> dict:
    """One candidate per directory, closer guidance last, shared byte budget."""
    view = _View(
        tree,
        "codex",
        "Root first. Closer instructions take precedence. Default project budget is 32 KiB.",
    )
    remaining = CODEX_BUDGET
    for directory in tree.chain:
        override = directory / "AGENTS.override.md"
        normal = directory / "AGENTS.md"
        path = override if tree.exists(override) else normal
        if not tree.exists(path):
            continue
        text = view.read(path, "Codex project instructions")
        if text is not None:
            size = len(text.encode())
            if size > remaining:
                view.add(
                    path,
                    "truncated",
                    f"Only {remaining} bytes remain in the default budget",
                    bytes=size,
                    included_bytes=remaining,
                )
            else:
                reason = (
                    "Directory override" if path == override else "Project instructions"
                )
                view.add(path, "expected", reason, bytes=size)
            remaining = max(0, remaining - size)
        if path == override and tree.exists(normal):
            if text is None:
                view.add(
                    normal,
                    "conditional",
                    "Override is empty or unreadable. Verify fallback in the client",
                )
            else:
                view.add(
                    normal,
                    "shadowed",
                    f"{override.as_posix()} takes this directory's slot",
                )
    return view.result()


def _header(text: str) -> Optional[str]:
    """Extract common frontmatter. An unclosed header has uncertain behavior."""
    lines = text.lstrip("\ufeff").splitlines()
    if not lines or lines[0].strip() != "---":
        return ""
    for i, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            return "\n".join(lines[1:i])
    return None


def _claude(tree: _Tree) -> dict:
    """Model the default project instructions setting with AGENTS support."""
    view = _View(
        tree,
        "claude",
        "Claude Code 2.1.277+ with default AGENTS support. Verify imports and local settings in /memory.",
    )
    native = tree.candidates("CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md")
    fallback = tree.candidates("AGENTS.md", ".claude/AGENTS.md")
    for path in native or fallback:
        view.include(
            path,
            "Claude project instructions"
            if native
            else "No Claude project files on this path",
        )
    if native:
        for path in fallback:
            if path not in view.seen:
                view.add(
                    path,
                    "shadowed",
                    f"{native[0].as_posix()} disables automatic AGENTS fallback",
                )
    for directory in tree.chain:
        for path in view.rules(directory / ".claude/rules", ".md"):
            body = view.read(path, "Claude rule")
            if body is None:
                continue
            header = _header(body)
            if header is None or re.search(r"(?m)^\s*paths\s*:", header):
                view.add(
                    path, "conditional", "Check rule paths against the files in use"
                )
            else:
                view.include(path, "Claude rule without a paths filter", text=body)
    return view.result()


def _cursor(tree: _Tree) -> dict:
    """Agent window rules depend on the files in context and selected rule type."""
    view = _View(
        tree,
        "cursor",
        "Cursor project rules for the agent window. Matching files or manual selection can add more rules.",
    )
    for path in tree.candidates("AGENTS.md"):
        if path.parent == Path("."):
            view.include(path, "Project root")
        else:
            view.add(
                path, "conditional", "When working with a file under this directory"
            )
    for directory in tree.chain:
        for path in view.rules(directory / ".cursor/rules", ".mdc"):
            text = view.read(path, "Cursor project rule")
            if text is None:
                continue
            header = _header(text)
            keys = re.findall(r"(?m)^alwaysApply:", header or "")
            if directory != Path("."):
                view.add(
                    path,
                    "conditional",
                    "Nested rule. Check the open workspace and file scope",
                )
            elif (
                header
                and len(keys) == 1
                and re.search(r"(?mi)^alwaysApply:[ \t]+true[ \t]*(?:#.*)?$", header)
            ):
                view.add(
                    path, "expected", "alwaysApply is true", bytes=len(text.encode())
                )
            elif header and re.search(r"(?m)^globs:", header):
                view.add(path, "conditional", "Check globs against files in context")
            else:
                view.add(
                    path,
                    "conditional",
                    "Check rule metadata, relevance or manual selection",
                )
    if tree.exists(Path(".cursorrules")):
        view.add(
            Path(".cursorrules"), "conditional", "Legacy format. Check client support"
        )
    return view.result()


def _copilot(tree: _Tree) -> dict:
    """Distinguish repository, nearest-agent and path-specific scopes."""
    view = _View(
        tree,
        "copilot",
        "Copilot coding agent on GitHub. File context and client support determine which scoped rules apply.",
    )
    global_file = Path(".github/copilot-instructions.md")
    if tree.exists(global_file):
        view.include(global_file, "Repository-wide instructions")
    scoped = tree.candidates("AGENTS.md")
    for path in scoped:
        if path == scoped[-1]:
            view.include(path, "Nearest AGENTS.md for files in this directory")
        else:
            view.add(
                path, "lower priority", f"{scoped[-1].as_posix()} takes precedence"
            )
    if not scoped:
        for name in ("CLAUDE.md", "GEMINI.md"):
            if tree.exists(Path(name)):
                view.add(
                    Path(name),
                    "conditional",
                    "Alternative root instructions. Check agent support",
                )
    for path in view.rules(Path(".github/instructions"), ".instructions.md"):
        view.add(
            path, "conditional", "Check applyTo and excluded agents against the task"
        )
    return view.result()


def _gemini(tree: _Tree) -> dict:
    view = _View(
        tree,
        "gemini",
        "Gemini CLI with the selected directory as workspace. Check /memory show for trusted roots and on-demand context.",
    )
    for path in tree.candidates("GEMINI.md"):
        view.include(path, "Workspace or ancestor context")
    return view.result()


def effective(repo: Repo, working: str) -> dict:
    """Preview all five tools without running detectors or querying a client."""
    tree = _Tree(repo, working)
    managers = []
    for directory in tree.chain:
        locks = repo.js_lockfiles("" if directory == Path(".") else str(directory))
        if locks:
            managers.append(
                {
                    "directory": directory.as_posix(),
                    "lockfiles": [name for name, _ in locks],
                    "managers": sorted({manager for _, manager in locks}),
                }
            )
    tools = {
        "codex": _codex(tree),
        "claude": _claude(tree),
        "cursor": _cursor(tree),
        "copilot": _copilot(tree),
        "gemini": _gemini(tree),
    }
    issues = sum(
        entry["status"] in PROBLEMS
        for tool in tools.values()
        for entry in tool["files"]
    )
    return {
        "working_directory": tree.cwd.as_posix(),
        "scope": SCOPE,
        "lockfile_evidence": managers,
        "tools": tools,
        "issues": issues,
    }


def render_effective(report: dict) -> str:
    """Show reasons and paths without including the contents of local instructions."""
    lines = [
        f"# Instruction preview for {report['working_directory']}",
        "",
        report["scope"],
    ]
    locks = report["lockfile_evidence"]
    for entry in locks:
        label = "Nearest lockfiles" if entry is locks[-1] else "Ancestor lockfiles"
        names = ", ".join(entry["managers"])
        if len(entry["managers"]) > 1:
            names += " (ambiguous)"
        lines.append(f"- {label} — {names} from {', '.join(entry['lockfiles'])}")
    for name, tool in report["tools"].items():
        lines.extend(["", f"## {name.capitalize()}", "", tool["note"], ""])
        for item in tool["files"]:
            lines.append(f"- {item['status']} · {item['path']} — {item['reason']}")
        if not tool["files"]:
            lines.append("No matching project files found.")
    lines.extend(["", f"Inspection issues — {report['issues']}"])
    return "\n".join(lines) + "\n"
