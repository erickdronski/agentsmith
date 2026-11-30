"""Reading a repository: files, git history, and config, without surprises.

Everything here is read-only and offline. The tool never writes to the target
repository unless you explicitly point ``--out`` at a path, and it never runs a
git command that mutates anything.

Two design decisions worth knowing:

* **Vendored and generated code is excluded from every sample.** A repo with a
  400-file ``node_modules`` checked in would otherwise produce an AGENTS.md
  describing a dependency's house style. The exclusion list is deliberately
  aggressive.
* **In a git repository, git decides what belongs to the project.** Tracked
  files plus untracked ones that are not ignored — so a gitignored build
  directory, or a Claude Code worktree checked out under ``.claude/worktrees/``,
  is never described as this project's convention.
* **Sampled reads are capped and lossy-tolerant.** Detectors sample; they do
  not parse whole codebases. A convention visible in 300 files is visible in
  300 files, and reading 30,000 to confirm it buys nothing but latency.
  Configuration and instruction files are read whole.
"""

from __future__ import annotations

import codecs
import json
import os
import re
import subprocess
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .lockfiles import ALL_LOCKFILES

__all__ = ["Repo", "RepoError"]


class RepoError(RuntimeError):
    """Raised when a path cannot be analyzed."""


#: Directories never sampled for style. Anything here is either someone else's
#: code or machine-generated, and both would poison the conventions.
EXCLUDED_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        "vendor",
        "venv",
        ".venv",
        "env",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "dist",
        "build",
        "out",
        "target",
        ".next",
        ".nuxt",
        ".svelte-kit",
        "coverage",
        "htmlcov",
        ".tox",
        ".gradle",
        "Pods",
        "DerivedData",
        ".terraform",
        "bower_components",
        "site-packages",
        ".cache",
        ".idea",
        ".vscode",
        "__snapshots__",
        ".turbo",
        ".parcel-cache",
    }
)

#: Files that are generated or vendored even when their directory is not.
GENERATED_PATTERNS = (
    re.compile(r"(^|/)(%s)$" % "|".join(re.escape(name) for name in ALL_LOCKFILES)),
    re.compile(r"\.min\.(js|css)$"),
    re.compile(r"\.(pb|generated)\.(go|ts|js|py)$"),
    re.compile(r"(^|/)__generated__/"),
    re.compile(r"\.d\.ts$"),
)

#: Instruction files for coding agents, at the paths `--check` looks for and
#: `--target` writes. They describe the project rather than being part of it,
#: and sampling them made one run depend on the last: `--target copilot`
#: created `.github/copilot-instructions.md`, the next run listed `.github/`
#: under Layout, and running the same command twice changed the rules.
INSTRUCTION_FILES = frozenset(
    {
        "AGENTS.md",
        "CLAUDE.md",
        ".claude/CLAUDE.md",
        ".github/copilot-instructions.md",
        ".cursorrules",
        ".cursor/rules/agentsmith.mdc",
        "GEMINI.md",
    }
)

#: Read at most this much of a file sampled for style. Style is visible in
#: the first few hundred lines; the tail is almost never worth the I/O.
MAX_READ_BYTES = 120_000

#: Configuration and instruction files are read whole, up to this size. They
#: are the subject of a rule or of `--check`, not a sample: a 128 KB
#: AGENTS.md whose last line said "Run `npm install`" used to pass, because
#: only its first 120,000 bytes were read.
MAX_DOCUMENT_BYTES = 5_000_000

#: Files sampled for conventions. A larger project is sampled evenly across
#: its top-level directories, and says so: cutting an alphabetical listing
#: at 20,000 files once dropped `zzz/` entirely, and with it the only tests,
#: so the output claimed there was no test suite.
MAX_FILES = 50_000

#: Without git, walking stops after this many files, so pointing the tool at
#: a home directory still terminates.
MAX_WALK = 200_000


class Repo:
    """A read-only view of a repository."""

    def __init__(self, root: str) -> None:
        root = os.path.abspath(os.path.expanduser(root))
        if not os.path.isdir(root):
            raise RepoError("not a directory: %s" % root)
        self.root = root
        self._files: Optional[List[str]] = None
        self._all_files: Optional[List[str]] = None
        self._excluded: List[str] = []
        self._churn_cache: Dict[int, Tuple[Dict[str, int], int]] = {}
        self._git_available: Optional[bool] = None
        self._text_cache: Dict[str, Optional[str]] = {}
        self._sample_cache: Dict[str, Optional[str]] = {}
        #: Limits that applied to this analysis, as sentences for the reader:
        #: a sampled listing, a subdirectory, no git. The CLI prints them.
        self.notes: List[str] = []
        #: True when :meth:`files` is a sample, so absence is not evidence.
        self.sampled = False
        #: The enclosing repository's root when ``root`` is a subdirectory of
        #: a git repository, and ``root`` relative to it.
        self.toplevel: Optional[str] = None
        self.subdirectory: Optional[str] = None
        self._is_git = os.path.exists(os.path.join(root, ".git"))
        if not self._is_git:
            self._find_enclosing_repository()

    def note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)

    def _find_enclosing_repository(self) -> None:
        """A path inside a repository is analysed with that repository's git.

        Only `<path>/.git` used to count, so `agentsmith flask/src` read no
        history and walked the disk instead of asking git, silently.
        """
        try:
            result = subprocess.run(
                ("git", "-C", self.root, "rev-parse", "--show-toplevel"),
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            self._git_available = False
            self.note(
                "git is not installed or not on PATH, so rules from history "
                "(commit conventions, branch names, often-changed files) were "
                "skipped"
            )
            return
        top = result.stdout.strip() if result.returncode == 0 else ""
        if not top:
            self.note(
                "not a git repository, so rules from history (commit "
                "conventions, branch names, often-changed files) were skipped"
            )
            return
        self._is_git = True
        self.toplevel = os.path.normpath(top)
        # Both resolved: git reports /private/var/... where the path given
        # was /var/... on macOS, and C:/ with forward slashes on Windows.
        self.subdirectory = os.path.relpath(
            os.path.realpath(self.root), os.path.realpath(self.toplevel)
        ).replace(os.sep, "/")
        self.note(
            "analysing %s inside the repository at %s: tests, CI workflows and "
            "configuration are looked for in %s only, and nothing is said about "
            "what it lacks" % (self.subdirectory, self.toplevel, self.subdirectory)
        )

    # -- basic filesystem ------------------------------------------------

    def path(self, *parts: str) -> str:
        return os.path.join(self.root, *parts)

    def exists(self, relative: str) -> bool:
        return os.path.exists(self.path(relative))

    def read(self, relative: str) -> Optional[str]:
        """Read a whole file as text: ``None`` if it is missing, not UTF-8,
        or larger than :data:`MAX_DOCUMENT_BYTES`."""
        if relative in self._text_cache:
            return self._text_cache[relative]
        text: Optional[str] = None
        try:
            with open(self.path(relative), "rb") as handle:
                raw = handle.read(MAX_DOCUMENT_BYTES + 1)
            if len(raw) <= MAX_DOCUMENT_BYTES:
                text = raw.decode("utf-8")
        except (OSError, UnicodeDecodeError):
            text = None
        self._text_cache[relative] = text
        return text

    def too_large(self, relative: str) -> bool:
        """Is this file larger than :meth:`read` will read?"""
        try:
            return os.path.getsize(self.path(relative)) > MAX_DOCUMENT_BYTES
        except OSError:
            return False

    def read_sample(self, relative: str) -> Optional[str]:
        """The first :data:`MAX_READ_BYTES` of a file sampled for style."""
        if relative in self._sample_cache:
            return self._sample_cache[relative]
        text: Optional[str] = None
        try:
            with open(self.path(relative), "rb") as handle:
                raw = handle.read(MAX_READ_BYTES + 1)
            # The cap can cut a longer file partway through a multi-byte
            # character. What was read is still UTF-8 text, so only that
            # character is dropped, not the whole file.
            decoder = codecs.getincrementaldecoder("utf-8")()
            text = decoder.decode(
                raw[:MAX_READ_BYTES], final=len(raw) <= MAX_READ_BYTES
            )
        except (OSError, UnicodeDecodeError):
            text = None
        self._sample_cache[relative] = text
        return text

    def read_json(self, relative: str) -> Optional[dict]:
        """Read a JSON file, tolerating JSONC-style comments and trailing commas.

        ``tsconfig.json`` is JSONC in practice, and refusing to read it because
        it has a comment would drop one of the most informative files in a
        TypeScript repo.
        """
        text = self.read(relative)
        if text is None:
            return None
        # Windows editors save a byte-order mark, and json.loads rejects it,
        # so such a package.json was ignored and its scripts never listed.
        text = text.lstrip("\ufeff")
        for candidate in (text, _strip_jsonc(text)):
            try:
                value = json.loads(candidate)
            except json.JSONDecodeError:
                continue
            # Only an object is a manifest. `[]` or `"str"` used to reach the
            # detectors, whose `.get` failed inside the user's AGENTS.md.
            return value if isinstance(value, dict) else None
        return None

    # -- file walking ----------------------------------------------------

    def files(self) -> List[str]:
        """Files worth sampling for conventions, as repo-relative POSIX paths.

        A subset of :meth:`all_files`: generated files, tooling
        dot-directories and agent instruction files are dropped as well,
        because sampling them would describe the tools rather than the project.
        """
        if self._files is None:
            candidates = [p for p in self.all_files() if _sampleable(p)]
            if len(candidates) > MAX_FILES:
                self._files = _spread_sample(candidates, MAX_FILES)
                self.sampled = True
                self.note(
                    "sampled %d of %d files, spread evenly across the top-level "
                    "directories; rules that say something is absent are not "
                    "made from a sample" % (MAX_FILES, len(candidates))
                )
            else:
                self._files = candidates
        return self._files

    def all_files(self) -> List[str]:
        """Every file that belongs to the project, vendored code excluded.

        This is the set to ask "does this file exist anywhere here?" — it keeps
        lockfiles and tooling directories that :meth:`files` leaves out of
        sampling, because a reference to `.husky/pre-commit` or `install.sh`
        in a tooling directory is still a real reference.
        """
        if self._all_files is not None:
            return self._all_files
        listed = self._git_listing()
        if listed is None or (self.subdirectory and not listed):
            # An ignored directory inside a repository lists nothing through
            # git, but its files are still what the user pointed at.
            listed = self._walk()
        self._all_files = listed
        return listed

    def excluded_files(self) -> List[str]:
        """Files git lists that are left out as vendored or build output
        (`vendor/`, `dist/`, `node_modules/`...). Known only with git: on a
        plain directory there is no telling a committed `dist/` from a local
        build, so this is empty."""
        self.all_files()
        return self._excluded

    def _git_listing(self) -> Optional[List[str]]:
        """Tracked plus untracked-but-not-ignored files, or ``None`` without git.

        Asking git rather than walking the disk is what keeps ignored output
        (a 1,600-file test-artifacts directory, a nested worktree holding a
        full second copy of the repository) out of every count. Before this,
        such a worktree could fill the file budget before `.github/` was ever
        reached, silently deleting the Verification section.
        """
        if not self.is_git:
            return None
        output = self.git(
            "ls-files", "-z", "--cached", "--others", "--exclude-standard", timeout=60
        )
        if output is None:
            return None
        collected = set()
        excluded = set()
        listed = [relative for relative in output.split("\0") if relative]
        environments = _environment_roots(listed)
        for relative in listed:
            if environments and relative.startswith(environments):
                continue
            if _is_vendored(relative):
                excluded.add(relative)
                continue
            # Submodules and nested repositories are listed as a bare directory,
            # and files deleted from the working tree are still in the index.
            # Neither is a file a reader could open.
            if not os.path.isfile(os.path.join(self.root, relative)):
                continue
            collected.add(relative)
        self._excluded = sorted(excluded)
        return sorted(collected)

    def _walk(self) -> List[str]:
        collected: List[str] = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            # A directory with its own `.git` is a separate checkout — a nested
            # repository or a worktree — whose files are not this project's.
            # Sorted, so that where a long walk stops does not depend on the
            # order the filesystem happens to return entries in.
            dirnames[:] = [
                d
                for d in sorted(dirnames)
                if _walk_into(d)
                and not os.path.exists(os.path.join(dirpath, d, ".git"))
                and not _is_environment(os.path.join(dirpath, d))
            ]
            for filename in sorted(filenames):
                full = os.path.join(dirpath, filename)
                collected.append(os.path.relpath(full, self.root).replace(os.sep, "/"))
                if len(collected) >= MAX_WALK:
                    self.sampled = True
                    self.note(
                        "stopped listing files after %d (this is not a git "
                        "repository, so the disk was walked); rules that say "
                        "something is absent are not made from a partial "
                        "listing" % MAX_WALK
                    )
                    return sorted(collected)
        return sorted(collected)

    def files_matching(
        self, extensions: Sequence[str], limit: Optional[int] = None
    ) -> List[str]:
        """Files with any of the given extensions, e.g. ``(".ts", ".tsx")``."""
        out = [
            path
            for path in self.files()
            if any(path.endswith(ext) for ext in extensions)
        ]
        return out[:limit] if limit else out

    def sample_text(
        self, paths: Iterable[str], limit: int = 200
    ) -> List[Tuple[str, str]]:
        """Read up to ``limit`` files, skipping any that will not decode."""
        out: List[Tuple[str, str]] = []
        for path in paths:
            if len(out) >= limit:
                break
            text = self.read_sample(path)
            if text:
                out.append((path, text))
        return out

    # -- git -------------------------------------------------------------

    @property
    def is_git(self) -> bool:
        # `.git` is a file, not a directory, in a linked worktree — which is
        # exactly where coding agents run. Requiring a directory made every
        # worktree look like it had no history.
        return self._is_git

    def git(self, *args: str, timeout: int = 20) -> Optional[str]:
        """Run a read-only git command, returning ``None`` on any failure.

        Failures are common and benign — no git, a shallow clone, an empty
        history — so they degrade the analysis rather than aborting it.
        """
        if not self.is_git:
            return None
        if self._git_available is False:
            return None
        try:
            result = subprocess.run(
                ("git", "-C", self.root, *args),
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            if self._git_available is None:
                self.note(
                    "git could not be run, so rules from history (commit "
                    "conventions, branch names, often-changed files) were skipped"
                )
            self._git_available = False
            return None
        self._git_available = True
        if result.returncode != 0:
            return None
        return result.stdout

    def commit_subjects(self, limit: int = 400) -> List[str]:
        """Recent commit subject lines, newest first, merges excluded.

        Merge commits are excluded because their subjects are generated by the
        forge, not written by a human, and including them would make every
        repository look like it uses "Merge pull request #N" as a convention.
        """
        output = self.git("log", "--no-merges", "--pretty=format:%s", "-n", str(limit))
        if not output:
            return []
        return [line.strip() for line in output.splitlines() if line.strip()]

    def commit_log(self, limit: int = 400) -> List[Tuple[str, str]]:
        """(author name, subject) of recent commits, newest first, merges
        excluded (see :meth:`commit_subjects`)."""
        output = self.git(
            "log", "--no-merges", "--pretty=format:%an%x1f%s", "-n", str(limit)
        )
        if not output:
            return []
        out: List[Tuple[str, str]] = []
        for line in output.splitlines():
            author, _, subject = line.partition("\x1f")
            if subject.strip():
                out.append((author.strip(), subject.strip()))
        return out

    def branch_names(self, limit: int = 200) -> List[str]:
        output = self.git(
            "for-each-ref",
            "--format=%(refname:short)",
            "--count",
            str(limit),
            "refs/remotes",
            "refs/heads",
        )
        if not output:
            return []
        names = []
        for line in output.splitlines():
            name = line.strip()
            if not name:
                continue
            if name.startswith("origin/"):
                name = name[len("origin/") :]
            if name in ("HEAD", "main", "master", "develop", "trunk"):
                continue
            names.append(name)
        return names

    def recent_commit_count(self, limit: int = 300) -> int:
        """How many non-merge commits the history window actually holds.

        A young repository has fewer than ``limit``, and saying "changed in 43
        of the last 300 commits" about a 179-commit history is a small lie
        that teaches readers to discount the numbers.
        """
        return self._churn(limit)[1]

    def changed_file_counts(self, limit: int = 300) -> Dict[str, int]:
        """How often each path has changed recently — a proxy for hot spots."""
        return self._churn(limit)[0]

    def _churn(self, limit: int) -> Tuple[Dict[str, int], int]:
        """(changes per path, commits counted) over the last ``limit`` commits.

        In a shallow clone the oldest commit fetched has no parent here, so
        git lists every file in the tree as changed by it: cobra cloned with
        `--depth 200` had `command.go` "changed in 44 of the last 204
        commits" where the full history says 43. Those boundary commits are
        left out of both numbers.
        """
        if limit in self._churn_cache:
            return self._churn_cache[limit]
        # --relative: in a subdirectory, paths relative to it and only its
        # files, so they compare with what files() lists.
        output = self.git(
            "log",
            "--no-merges",
            "--name-only",
            "--relative",
            "--pretty=format:%x00%H",
            "-n",
            str(limit),
        )
        boundary = self._shallow_boundary()
        counts: Dict[str, int] = {}
        commits = 0
        skipping = False
        for line in (output or "").splitlines():
            if line.startswith("\0"):
                skipping = line[1:].strip() in boundary
                commits += not skipping
                continue
            path = line.strip()
            if skipping or not path or _is_generated(path):
                continue
            if any(part in EXCLUDED_DIRS for part in path.split("/")):
                continue
            counts[path] = counts.get(path, 0) + 1
        self._churn_cache[limit] = (counts, commits)
        return counts, commits

    def _shallow_boundary(self) -> frozenset:
        """Commits at the edge of a shallow clone, whose parents are missing."""
        if (self.git("rev-parse", "--is-shallow-repository") or "").strip() != "true":
            return frozenset()
        location = (self.git("rev-parse", "--git-path", "shallow") or "").strip()
        if not location:
            return frozenset()
        path = (
            location if os.path.isabs(location) else os.path.join(self.root, location)
        )
        try:
            with open(path, encoding="utf-8") as handle:
                return frozenset(line.strip() for line in handle if line.strip())
        except OSError:
            return frozenset()


#: Dot-directories worth descending into. Everything else starting with a dot
#: is tooling state, not source, and sampling it would describe the tools
#: rather than the project.
ALLOWED_DOT_DIRS = frozenset({".github", ".claude", ".config", ".changeset"})


def _environment_roots(paths: List[str]) -> Tuple[str, ...]:
    """Directories that are Python or conda environments, as "dir/" prefixes.

    `EXCLUDED_DIRS` knows `venv`, `.venv` and `env`; `python -m venv myenv`
    inside the repository, not yet in .gitignore, put `myenv/` in Layout.
    An environment is recognised by what it contains instead.
    """
    roots = set()
    for path in paths:
        if path.endswith("/pyvenv.cfg"):
            roots.add(path[: -len("pyvenv.cfg")])
        elif "/conda-meta/" in path:
            roots.add(path.split("/conda-meta/", 1)[0] + "/")
    return tuple(sorted(roots))


def _is_environment(directory: str) -> bool:
    return os.path.isfile(os.path.join(directory, "pyvenv.cfg")) or os.path.isdir(
        os.path.join(directory, "conda-meta")
    )


def _spread_sample(paths: List[str], limit: int) -> List[str]:
    """``limit`` paths taken in turn from each top-level directory, sorted.

    Deterministic, and fair to a directory that sorts last.
    """
    groups: Dict[str, List[str]] = {}
    for path in paths:
        top = path.split("/", 1)[0] if "/" in path else ""
        groups.setdefault(top, []).append(path)
    queues = [groups[name] for name in sorted(groups)]
    chosen: List[str] = []
    index = 0
    while len(chosen) < limit:
        added = False
        for queue in queues:
            if index < len(queue):
                chosen.append(queue[index])
                added = True
                if len(chosen) >= limit:
                    break
        if not added:
            break
        index += 1
    return sorted(chosen)


def _walk_into(name: str) -> bool:
    if name in EXCLUDED_DIRS:
        return False
    if name.startswith("."):
        return name in ALLOWED_DOT_DIRS
    return True


def _is_vendored(relative: str) -> bool:
    return any(part in EXCLUDED_DIRS for part in relative.split("/"))


def _sampleable(relative: str) -> bool:
    """Should this file count as evidence of the project's own conventions?"""
    if relative in INSTRUCTION_FILES:
        return False
    directories = relative.split("/")[:-1]
    if not all(_walk_into(name) for name in directories):
        return False
    return not _is_generated(relative)


def _is_generated(relative: str) -> bool:
    if _is_vendored(relative):
        return True
    return any(pattern.search(relative) for pattern in GENERATED_PATTERNS)


def _strip_jsonc(text: str) -> str:
    """Remove // and /* */ comments and trailing commas, respecting strings."""
    out: List[str] = []
    i = 0
    length = len(text)
    in_string = False
    while i < length:
        char = text[i]
        if in_string:
            out.append(char)
            if char == "\\" and i + 1 < length:
                out.append(text[i + 1])
                i += 2
                continue
            if char == '"':
                in_string = False
            i += 1
            continue
        if char == '"':
            in_string = True
            out.append(char)
            i += 1
            continue
        if char == "/" and i + 1 < length and text[i + 1] == "/":
            while i < length and text[i] != "\n":
                i += 1
            continue
        if char == "/" and i + 1 < length and text[i + 1] == "*":
            i += 2
            while i + 1 < length and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(char)
        i += 1
    joined = "".join(out)
    return re.sub(r",(\s*[}\]])", r"\1", joined)
