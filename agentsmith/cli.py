"""Command line interface.

    agentsmith                      # analyze the current directory, print to stdout
    agentsmith --out AGENTS.md      # write the file
    agentsmith --target claude,cursor   # write each tool's file where it looks
    agentsmith --explain            # include the evidence for every rule
    agentsmith --check              # compare an existing file against reality
    agentsmith --format json        # machine-readable findings

Exit codes are chosen so this is useful in CI, and each means one thing:

``0``
    Success. With ``--check``: no contradictions (with ``--strict``, no drift
    of any kind), or no instruction file was found to check.
``1``
    ``--check`` found drift that fails the run. Nothing else exits 1, so a
    CI step can read 1 as "the instructions contradict the repository".
``2``
    Could not run: bad arguments, an unreadable path or instruction file,
    or a file that cannot be written or merged safely (nothing is written).
``3``
    Internal error: a bug in agentsmith, never a verdict about the
    repository. The message says where to report it.
``130``
    Interrupted (Ctrl-C). A file being written is left as it was.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import List, Optional, Sequence

from . import __version__
from .atomic import (
    commit,
    discard,
    make_directories,
    remove_directories,
    stage,
    write_atomic,
)
from .detectors import DETECTORS, run_all
from .drift import AGENT_FILES
from .drift import check as check_drift
from .evidence import Confidence, sort_findings
from .merge import MergeError, has_markers, merge, preview, split_managed
from .render import GENERATED_MARKER, render_json, render_markdown
from .repo import Repo, RepoError
from .targets import TARGETS, legacy_warning, parse_targets, plan

__all__ = ["main"]

#: Exit codes; see the module docstring.
EXIT_OK = 0
EXIT_DRIFT = 1
EXIT_USAGE = 2
EXIT_INTERNAL = 3
EXIT_INTERRUPTED = 130

ISSUES_URL = "https://github.com/erickdronski/agentsmith/issues"

#: Symbols in the `--check` report, and plain-ASCII stand-ins for a console
#: that cannot print them. A Windows console or a Windows runner's pipe uses
#: cp1252 unless Python's UTF-8 mode is on, and cp1252 has no ✗ or →.
SYMBOLS = {"error": "\u2717", "warning": "!", "info": "\u00b7", "arrow": "\u2192"}
ASCII_SYMBOLS = {"error": "x", "warning": "!", "info": "-", "arrow": "->"}

EXIT_STATUS_HELP = """exit status:
  0    success; with --check, no contradictions (with --strict, no drift at
       all), or no instruction file found
  1    --check found drift that fails the run
  2    could not run: bad arguments, an unreadable path or instruction file,
       or a file that cannot be written or merged safely (nothing is written)
  3    internal error, a bug in agentsmith; the message says where to report it
  130  interrupted"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agentsmith",
        description=(
            "Mine a repository's actual conventions into an AGENTS.md, with\n"
            "evidence for every rule. No LLM, no network, no config."
        ),
        epilog=(
            "Every rule in the output was derived from committed code,\n"
            "configuration, or git history. Run with --explain to see exactly\n"
            "what produced each one.\n\n" + EXIT_STATUS_HELP
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "path",
        nargs="?",
        default=".",
        help="repository to analyze (default: current directory)",
    )
    parser.add_argument(
        "--out",
        "-o",
        help="write to this one file instead of stdout, creating missing directories",
    )
    parser.add_argument(
        "--target",
        action="append",
        default=[],
        metavar="TOOL",
        help=(
            "write the rules where a coding agent reads them: %s (repeatable "
            "or comma-separated). Each file is merged — hand-written text "
            "outside the managed block is kept. Cannot be combined with --out"
            % ", ".join("%s (%s)" % (name, path) for name, path in TARGETS)
        ),
    )
    parser.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
        help="output format (default: markdown)",
    )
    parser.add_argument(
        "--merge",
        action="store_true",
        help=(
            "update only the managed block in --out, preserving every "
            "hand-written line outside it (creates the block on first run). "
            "--target always merges"
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "with --out or --target, describe what would change and print the "
            "resulting file(s) to stdout, without writing anything"
        ),
    )
    parser.add_argument(
        "--explain",
        action="store_true",
        help="include the evidence behind every rule, as collapsible detail",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help=(
            "compare an existing instruction file against the repository and "
            "report drift; exits non-zero on contradictions"
        ),
    )
    parser.add_argument(
        "--file",
        help=(
            "instruction file for --check, e.g. .cursor/rules/x.mdc (default: "
            "the first of %s that exists). @imports are followed"
            % ", ".join(AGENT_FILES)
        ),
    )
    parser.add_argument(
        "--min-confidence",
        choices=Confidence.ORDER,
        default=Confidence.WEAK,
        help=("drop rules weaker than this (default: weak, i.e. keep everything)"),
    )
    parser.add_argument(
        "--skip",
        action="append",
        default=[],
        metavar="DETECTOR",
        choices=[name for name, _ in DETECTORS],
        help="skip a detector; repeatable (%s)"
        % ", ".join(name for name, _ in DETECTORS),
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="in --check mode, also fail on stale references and undocumented conventions",
    )
    parser.add_argument(
        "--version",
        action="version",
        version="agentsmith %s" % __version__,
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Run the command and return its exit code (see the module docstring).

    This is the one place an unexpected exception becomes a message. Python's
    own traceback exits 1, which is also "drift found", so in CI a crash used
    to read as a contradiction.
    """
    _ensure_streams()
    code = EXIT_OK
    try:
        code = _main(argv)
        # Flushed here, inside the boundary: left to the interpreter's exit,
        # a closed pipe printed "Exception ignored ... BrokenPipeError" and
        # exited 120.
        sys.stdout.flush()
        return code
    except KeyboardInterrupt:
        _stderr("interrupted\n")
        return EXIT_INTERRUPTED
    except BrokenPipeError:
        # Whoever read stdout stopped reading (`agentsmith | head`). Nothing
        # went wrong here, and the verdict already computed stands.
        _silence_stdout()
        return code
    except Exception as exc:
        _stderr(
            "agentsmith: internal error: %s: %s\n"
            "This is a bug in agentsmith, not a finding about your repository. "
            "Please report it, with the command you ran, at %s\n"
            % (type(exc).__name__, exc, ISSUES_URL)
        )
        return EXIT_INTERNAL


def _ensure_streams() -> None:
    """Give a closed stdout or stderr (`agentsmith >&-`) somewhere to go.

    Python sets them to None, and the first write raised AttributeError. The
    output is lost either way; the exit code should still mean something.
    """
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    if not _can_print(SYMBOLS):
        # Anything else the console cannot show becomes "?", rather than a
        # UnicodeEncodeError that exits 1 with nothing on stdout.
        reconfigure = getattr(sys.stdout, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(errors="replace")
            except (ValueError, OSError):
                pass


def _can_print(symbols: dict) -> bool:
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        "".join(symbols.values()).encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return False
    return True


def _silence_stdout() -> None:
    """Point stdout at the null device, so the interpreter's final flush of
    what is still buffered does not fail on the closed pipe again."""
    try:
        sys.stdout.flush()
    except (OSError, ValueError):
        pass
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        os.close(devnull)
    except (OSError, ValueError, AttributeError):
        pass


def _stderr(text: str) -> None:
    try:
        sys.stderr.write(text)
        sys.stderr.flush()
    except (OSError, ValueError):
        pass


def _main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.out == "-":
        args.out = None  # the conventional name for stdout, not a file named "-"
    problem = _ignored_flag(args)
    if problem:
        return _usage_error(problem)

    targets: List[str] = []
    if args.target:
        try:
            targets = parse_targets(args.target)
        except ValueError as exc:
            return _usage_error(str(exc))
        if not targets:
            return _usage_error(
                "--target needs at least one of: %s" % ", ".join(n for n, _ in TARGETS)
            )
        if args.out:
            return _usage_error(
                "--out and --target cannot be combined. --target writes each "
                "tool's file at its conventional path inside the repository; "
                "--out writes one file you name."
            )
        if args.format == "json":
            return _usage_error(
                "--target writes Markdown instruction files and cannot be "
                "combined with --format json."
            )
        if args.check:
            return _usage_error(
                "--check reads one instruction file; choose it with --file "
                "rather than --target."
            )

    target = None
    if args.out and not args.check:
        # A shell expands an unquoted ~, but a ~ quoted in a Makefile or a CI
        # step reaches here as is; left alone it became a directory named ~.
        args.out = os.path.expanduser(args.out)
        if args.out.startswith("~"):
            return _usage_error(
                "cannot write --out %s: %s does not name a home directory here; "
                "spell the path out, or write ./%s for a directory with that name"
                % (args.out, args.out.replace("\\", "/").split("/")[0], args.out)
            )
        target = (
            args.out if os.path.isabs(args.out) else os.path.join(os.getcwd(), args.out)
        )
        # Checked before the analysis, and before --dry-run describes a write
        # that could never happen.
        problem = _out_problem(args.out, target)
        if not problem and not args.merge:
            problem = _replace_problem(args.out, target)
        if problem:
            return _usage_error(problem)

    try:
        repo = Repo(args.path)
    except RepoError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 2

    findings = sort_findings(run_all(repo, skip=args.skip))
    # --min-confidence applies to every output, JSON and --check included;
    # it used to be honoured by the Markdown renderer alone.
    findings = [
        f
        for f in findings
        if Confidence.rank(f.confidence) <= Confidence.rank(args.min_confidence)
    ]
    repo_name = os.path.basename(repo.root)

    if args.check:
        return _run_check(repo, findings, args)

    code = _generate(repo, findings, args, targets, target, repo_name)
    if code == EXIT_OK:
        # The limits this analysis ran under; beside an error they are noise.
        for note in repo.notes:
            _stderr("note: %s\n" % note)
    return code


def _generate(repo: Repo, findings, args, targets, target, repo_name) -> int:
    """Every mode that produces rules: stdout, --out, --merge and --target."""
    if targets:
        return _write_targets(repo, findings, args, targets)

    if target and args.merge:
        # The non-destructive path: only the managed block is rewritten, so
        # there is nothing to warn about.
        return _write_merged(repo, target, args, findings)

    if args.format == "json":
        output = render_json(findings, repo_name, __version__, repo.notes)
    else:
        output = render_markdown(
            findings,
            repo_name,
            explain=args.explain,
            min_confidence=args.min_confidence,
            title=os.path.basename(target) if target else "AGENTS.md",
            check_command=_check_command(repo, target),
        )

    if target:
        if args.dry_run:
            sys.stderr.write("%s: %s\n" % (args.out, _describe_overwrite(target)))
            sys.stdout.write(output.rstrip("\n") + "\n")
            return 0
        _warn_on_overwrite(target)
        problem = _write_out(args.out, target, output.rstrip("\n") + "\n")
        if problem:
            return _usage_error(problem)
        sys.stderr.write(
            "wrote %s — %d rule(s) from %d detector(s)\n"
            % (args.out, len(findings), len(DETECTORS) - len(set(args.skip)))
        )
    else:
        sys.stdout.write(output.rstrip("\n") + "\n")

    if not findings:
        sys.stderr.write(NO_FINDINGS_NOTE + "\n")
    return 0


NO_FINDINGS_NOTE = (
    "note: no conventions detected with confidence. Very small, very new, or "
    "genuinely inconsistent repositories are better served by a hand-written "
    "file."
)


def _has_block(path: str) -> bool:
    try:
        with open(path, encoding="utf-8", newline="") as handle:
            return has_markers(handle.read())
    except (OSError, UnicodeDecodeError):
        return False


def _ignored_flag(args) -> Optional[str]:
    """A flag that this combination would silently ignore, as an error.

    `agentsmith --merge` printed the file to stdout and wrote nothing; `--file`
    without `--check` checked nothing; `--format json --out x --merge` wrote
    Markdown into x. Each was accepted without a word.
    """
    writes = bool(args.out or args.target)
    if args.check:
        for flag, value in (
            ("--out", args.out),
            ("--merge", args.merge),
            ("--dry-run", args.dry_run),
            ("--explain", args.explain),
        ):
            if value:
                return (
                    "%s cannot be combined with --check, which reads a file and writes none"
                    % flag
                )
        return None
    if args.file or args.strict:
        return "%s only applies to --check" % ("--file" if args.file else "--strict")
    if args.merge and not args.out:
        return (
            "--merge needs --out FILE; to update the managed block of AGENTS.md "
            "in place, use --target agents"
        )
    if args.dry_run and not writes:
        return (
            "--dry-run needs --out or --target; without them nothing is written anyway"
        )
    if args.merge and args.format == "json":
        return "--merge writes Markdown and cannot be combined with --format json"
    return None


def _usage_error(message: str) -> int:
    sys.stderr.write("error: %s\n" % message)
    return 2


def _out_problem(shown: str, target: str) -> Optional[str]:
    """Why ``--out`` cannot be written, as one actionable line, or None.

    Missing directories are not a problem: they are created, as ``--target``
    creates `.cursor/rules/`. A traceback for a mistyped path reads as a bug
    in this tool, and in CI it buries the one line that says what to fix.
    """
    separators = tuple(sep for sep in (os.sep, os.altsep) if sep)
    if shown.endswith(separators) or os.path.isdir(target):
        return "--out %s is a directory; name the file to write, e.g. --out %s" % (
            shown,
            os.path.join(shown, "AGENTS.md"),
        )
    # The nearest ancestor that already exists decides whether the missing
    # directories below it can be created.
    ancestor = os.path.dirname(target)
    while not os.path.exists(ancestor):
        parent = os.path.dirname(ancestor)
        if parent == ancestor:
            break
        ancestor = parent
    if os.path.exists(ancestor) and not os.path.isdir(ancestor):
        return "cannot write --out %s: %s is a file, not a directory" % (
            shown,
            _display(ancestor),
        )
    if os.path.exists(target):
        writable = os.access(target, os.W_OK)
        blocker = target
    else:
        writable = os.access(ancestor, os.W_OK | os.X_OK)
        blocker = ancestor
    if not writable:
        return (
            "cannot write --out %s: %s is not writable; choose another location "
            "or fix its permissions" % (shown, _display(blocker))
        )
    return None


def _replace_problem(shown: str, target: str) -> Optional[str]:
    """Why plain ``--out`` must not replace this file, or None.

    After ``--target`` or ``--merge`` the file holds a managed block among the
    human's own text, and the generated marker sits inside that block. Plain
    ``--out`` used to see the marker, call the file "a previous agentsmith
    output", and replace all of it without a word, deleting the hand-written
    text the merge had preserved.
    """
    try:
        with open(target, encoding="utf-8", newline="") as handle:
            existing = handle.read()
    except (OSError, UnicodeDecodeError):
        return None
    try:
        before, managed, after = split_managed(existing)
    except MergeError as exc:
        return "cannot replace %s: %s Or delete the file first." % (shown, exc)
    if managed is not None and (before + after).strip():
        return (
            "%s has hand-written text outside the agentsmith block, and "
            "replacing the file would delete it. Use --merge to update only "
            "the block, or delete the file first" % shown
        )
    return None


def _write_out(shown: str, target: str, text: str) -> Optional[str]:
    """Write the ``--out`` file, creating missing directories; an error or None.

    The write is atomic (see :mod:`agentsmith.atomic`): if it fails, the file
    is exactly what it was before.
    """
    try:
        make_directories(os.path.dirname(target))
        write_atomic(target, text)
    except OSError as exc:
        # _out_problem catches the predictable cases; this is the rest (a
        # read-only filesystem, a race), reported the same way.
        return "could not write %s: %s" % (shown, exc.strerror or exc)
    return None


def _missing_directory(target: str) -> Optional[str]:
    """The directory ``--out`` would have to create, for ``--dry-run``."""
    parent = os.path.dirname(target)
    return None if os.path.isdir(parent) else _display(parent)


def _display(path: str) -> str:
    """A path relative to the working directory when it is inside it."""
    try:
        relative = os.path.relpath(path)
    except ValueError:  # another drive on Windows
        return path
    return path if relative.startswith("..") else relative


def _check_command(repo: Repo, target: Optional[str]) -> str:
    """The `--check` invocation that would actually read this file."""
    if not target:
        return "agentsmith --check"
    relative = os.path.relpath(target, repo.root).replace(os.sep, "/")
    if relative.startswith("..") or relative in AGENT_FILES[:1]:
        return "agentsmith --check"
    return "agentsmith --check --file %s" % relative


def _write_targets(repo: Repo, findings, args, targets: List[str]) -> int:
    """Write (or with --dry-run, show) every requested target, or none."""
    repo_name = os.path.basename(repo.root)

    def render(title: Optional[str], check_command: str) -> str:
        return render_markdown(
            findings,
            repo_name,
            explain=args.explain,
            min_confidence=args.min_confidence,
            title=title,
            check_command=check_command,
        )

    if not findings and not any(
        _has_block(os.path.join(repo.root, path))
        for name, path in TARGETS
        if name in targets
    ):
        # An empty directory used to get an AGENTS.md saying nothing could be
        # detected, without the note the other modes print. A file that
        # already has a block is still updated, so it stops claiming rules.
        _stderr(NO_FINDINGS_NOTE + " Nothing was written.\n")
        return 0

    plans = plan(repo.root, targets, render)
    failed = [item for item in plans if item.error]
    if failed:
        for item in failed:
            sys.stderr.write("error: %s: %s\n" % (item.path, item.error))
        sys.stderr.write("nothing was written.\n")
        return 2

    if args.dry_run:
        for item in plans:
            sys.stderr.write("%s: %s\n" % (item.path, item.summary))
            if item.content is not None:
                sys.stdout.write(
                    "==> %s <==\n%s\n" % (item.path, item.content.rstrip("\n"))
                )
            _plan_messages(item)
        return 0

    problem = _write_plans(repo, plans)
    if problem:
        return _usage_error(problem)
    for item in plans:
        if item.content is None:
            sys.stderr.write("%s: %s\n" % (item.path, item.summary))
        else:
            preserved = _preserved_lines(item.existing or "")
            sys.stderr.write(
                "%s %s%s\n"
                % (
                    "created" if item.existing is None else "merged into",
                    item.path,
                    "; %d existing line(s) preserved" % preserved if preserved else "",
                )
            )
        _plan_messages(item)
    return 0


def _plan_messages(item) -> None:
    if item.note:
        sys.stderr.write("note: %s\n" % item.note)
    if item.warning:
        sys.stderr.write("warning: %s\n" % item.warning)


def _write_plans(repo: Repo, plans) -> Optional[str]:
    """Write every planned target, or none of them; an error or None.

    Each file's new content is written beside it first. Only when all of
    them are on disk are they renamed into place, so a full disk or a
    permission problem on the third file leaves the first two untouched.
    """
    staged = []
    created: List[str] = []
    for item in plans:
        if item.content is None:
            continue
        full = os.path.join(repo.root, item.path)
        try:
            created += make_directories(os.path.dirname(os.path.realpath(full)))
            staged.append(stage(full, item.content))
        except OSError as exc:
            discard(staged)
            remove_directories(created)
            return "could not write %s: %s; nothing was written" % (
                item.path,
                exc.strerror or exc,
            )
    for index, entry in enumerate(staged):
        try:
            commit(entry)
        except OSError as exc:
            discard(staged[index:])
            done = [os.path.relpath(e.path, repo.root) for e in staged[:index]]
            return "could not write %s: %s%s" % (
                os.path.relpath(entry.path, repo.root),
                exc.strerror or exc,
                "; %s was already written" % ", ".join(done)
                if done
                else "; nothing was written",
            )
    return None


def _preserved_lines(existing: str) -> int:
    """Non-empty lines outside the managed block, i.e. the human's."""
    try:
        before, _managed, after = split_managed(existing)
    except MergeError:
        return 0
    return len([ln for ln in (before + after).splitlines() if ln.strip()])


def _write_merged(repo: Repo, target: str, args, findings) -> int:
    """Update only the managed block, preserving everything a human wrote."""
    existing = ""
    if os.path.exists(target):
        try:
            # newline="" keeps CRLF line endings, so the text outside the
            # block is written back exactly as it was read.
            with open(target, encoding="utf-8", newline="") as handle:
                existing = handle.read()
        except (OSError, UnicodeDecodeError) as exc:
            sys.stderr.write("error: could not read %s (%s)\n" % (target, exc))
            return 2

    try:
        before, _managed, after = split_managed(existing)
    except MergeError as exc:
        if args.dry_run:
            sys.stderr.write("%s: cannot merge: %s\n" % (args.out, exc))
            return 0
        sys.stderr.write("error: %s\n" % exc)
        return 2

    # The rules are a section of someone else's document when there is text
    # outside the block, and must not add a second title to it.
    title = None if (before + after).strip() else os.path.basename(target)
    output = render_markdown(
        findings,
        os.path.basename(repo.root),
        explain=args.explain,
        min_confidence=args.min_confidence,
        title=title,
        check_command=_check_command(repo, target),
    )
    merged = merge(existing, output)
    warning = legacy_warning(existing, args.out)

    if args.dry_run:
        summary = (
            preview(existing, output)
            if os.path.exists(target)
            else _describe_overwrite(target)
        )
        sys.stderr.write("%s: %s\n" % (args.out, summary))
        if warning:
            sys.stderr.write("warning: %s\n" % warning)
        sys.stdout.write(merged.rstrip("\n") + "\n")
        return 0

    if merged == existing:
        # As --target does: a file with nothing to change is not rewritten.
        sys.stderr.write("%s: already up to date\n" % args.out)
        if warning:
            sys.stderr.write("warning: %s\n" % warning)
        return 0

    problem = _write_out(args.out, target, merged)
    if problem:
        return _usage_error(problem)

    preserved = _preserved_lines(existing) if existing else 0
    sys.stderr.write(
        "merged into %s — %d rule(s) in the managed block%s\n"
        % (
            args.out,
            len(findings),
            "; %d existing line(s) preserved" % preserved if preserved else "",
        )
    )
    if warning:
        sys.stderr.write("warning: %s\n" % warning)
    return 0


def _describe_overwrite(target: str) -> str:
    if not os.path.exists(target):
        missing = _missing_directory(target)
        if missing:
            return "would create it, and the directory %s" % missing
        return "would create it"
    try:
        with open(target, encoding="utf-8") as handle:
            existing = handle.read(4000)
    except (OSError, UnicodeDecodeError):
        existing = ""
    if GENERATED_MARKER in existing:
        return "would replace it (a previous agentsmith output)"
    return (
        "would replace it — it was not generated by agentsmith, so its "
        "contents would be lost (use --merge to keep them)"
    )


def _warn_on_overwrite(target: str) -> None:
    """Never silently clobber a hand-written instruction file."""
    if not os.path.exists(target):
        return
    try:
        with open(target, "r", encoding="utf-8") as handle:
            existing = handle.read(4000)
    except (OSError, UnicodeDecodeError):
        return
    if GENERATED_MARKER in existing:
        return
    sys.stderr.write(
        "warning: %s exists and was not generated by agentsmith. Its contents "
        "are being replaced — recover them from git if that was not intended.\n"
        % os.path.basename(target)
    )


def _run_check(repo: Repo, findings, args) -> int:
    result = check_drift(repo, findings, agent_file=args.file)
    code = _check_exit_code(result, args.strict)
    try:
        if args.format == "json":
            sys.stdout.write(json.dumps(result, indent=2) + "\n")
        elif code == EXIT_USAGE:
            # The check did not run: an error, reported like every other one.
            # It used to go to stdout without a prefix.
            _stderr("error: %s\n" % result.get("message"))
        else:
            sys.stdout.write(_format_check(result, args.strict) + "\n")
        sys.stdout.flush()
    except BrokenPipeError:
        # A reader that stopped early (`--check | head -1`) must not turn a
        # failing check into a passing one, or into a traceback.
        _silence_stdout()
    for note in result.get("notes") or []:
        _stderr("note: %s\n" % note)
    return code


def _check_exit_code(result: dict, strict: bool) -> int:
    if not result.get("checked"):
        # No instruction file is not drift. A file that is there to check but
        # cannot be read — a typo in --file, an AGENTS.md saved as UTF-16, an
        # import that will not decode — is an error: passing it would turn
        # the check into one that is green forever.
        return EXIT_USAGE if result.get("file") else EXIT_OK
    failing = result["errors"]
    if strict:
        failing += result["warnings"] + result["infos"]
    return EXIT_DRIFT if failing else EXIT_OK


def _format_check(result: dict, strict: bool = False) -> str:
    if not result.get("checked"):
        return str(result.get("message", "nothing to check"))

    lines: List[str] = []
    target = result["file"]
    if result.get("imports"):
        target = "%s (and %s, which it imports)" % (
            target,
            ", ".join(result["imports"]),
        )
    drift = result["drift"]

    if not drift:
        lines.append("%s matches the repository. No drift found." % target)
        return "\n".join(lines)

    symbols = SYMBOLS if _can_print(SYMBOLS) else ASCII_SYMBOLS
    lines.append("Checked %s against the repository.\n" % target)

    for item in drift:
        symbol = symbols.get(item["severity"], symbols["info"])
        lines.append("%s %s" % (symbol, item["message"]))
        if item.get("suggestion"):
            lines.append("    %s %s" % (symbols["arrow"], item["suggestion"]))
    lines.append("")

    lines.append(
        "%d contradiction(s), %d stale reference(s), %d undocumented "
        "convention(s)." % (result["errors"], result["warnings"], result["infos"])
    )
    # What to do next, and what decided the exit code.
    if strict:
        lines.append("\nWith --strict, every finding above fails the run.")
    elif result["errors"]:
        lines.append(
            "\nFix the contradictions above. Stale references and undocumented "
            "conventions fail the run only with --strict."
        )
    return "\n".join(lines)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
