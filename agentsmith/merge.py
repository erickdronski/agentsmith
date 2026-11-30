"""Merging generated rules into a file somebody already wrote.

The single thing that stopped this tool from being adoptable: a team with an
existing `AGENTS.md` full of hard-won architectural knowledge had two options,
overwrite it or don't use the tool. Both are bad, and the second is what
everyone picked.

The split is real and worth making explicit. Mechanical facts — which package
manager, where tests live, what CI runs, which paths are generated — go stale
constantly and are exactly what this tool derives. Architectural knowledge —
why the billing pipeline is eventually consistent, which abstraction is
load-bearing, what the last person to touch payments wishes they had known —
is the part no tool can see and the part worth protecting.

So the generated rules live inside a marked block, and everything outside it is
never touched:

    ## Architecture
    The billing pipeline is eventually consistent...   <- yours, forever

    <!-- agentsmith:begin -->
    ## Commands
    - Use `pnpm` for all dependency operations.        <- regenerated
    <!-- agentsmith:end -->

    ## Review notes
    Ping @alice on anything touching auth.             <- yours, forever

A file with no markers keeps all of its content and gains the block at the end.
Nothing is ever deleted from outside the markers, which is the property that
makes the tool safe to run on a schedule.
"""

from __future__ import annotations

import re
from typing import Iterator, List, Optional, Tuple

__all__ = [
    "BEGIN_MARKER",
    "END_MARKER",
    "MergeError",
    "has_markers",
    "line_ending",
    "merge",
    "split_managed",
]

BEGIN_MARKER = "<!-- agentsmith:begin -->"
END_MARKER = "<!-- agentsmith:end -->"

#: A marker counts only on a line of its own: what `merge` writes. The same
#: text quoted in a sentence ("everything between `<!-- agentsmith:begin -->`
#: and ...") or shown in a fenced example is the reader's prose, and reading
#: it as a block boundary deleted every hand-written line in between. Up to
#: three spaces of indentation are allowed, as in Markdown; four make an
#: indented code block, which is an example too.
_MARKER_LINE_RE = re.compile(
    r"^ {0,3}(<!-- agentsmith:(begin|end) -->)[ \t]*\r?$", re.MULTILINE
)

#: An opening or closing code fence (CommonMark): three or more backticks or
#: tildes, indented by at most three spaces.
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


class MergeError(ValueError):
    """Raised when an existing file cannot be merged into safely."""


def has_markers(text: str) -> bool:
    """Does the file contain a managed-block marker line (outside code)?"""
    begins, ends = _markers(text)
    return bool(begins or ends)


def split_managed(text: str) -> Tuple[str, Optional[str], str]:
    """Split into (before, managed_block_or_None, after).

    Raises rather than guessing when the markers are malformed. A half-open
    block usually means someone edited inside the managed region and clipped a
    marker, and silently picking an interpretation there risks eating their
    text — the exact failure this module exists to prevent.
    """
    begins, ends = _markers(text)

    if not begins and not ends:
        return text, None, ""
    if len(begins) != 1 or len(ends) != 1:
        raise MergeError(
            "expected exactly one agentsmith block, found %d begin and %d end "
            "marker(s). Fix the markers by hand — refusing to guess which text "
            "is managed, because guessing wrong would delete your writing."
            % (len(begins), len(ends))
        )

    start = begins[0][0]
    end = ends[0][1]
    if end < start:
        raise MergeError(
            "the agentsmith end marker appears before the begin marker. Fix "
            "the markers by hand."
        )
    return text[:start], text[start:end], text[end:]


def _markers(text: str) -> Tuple[List[Tuple[int, int]], List[Tuple[int, int]]]:
    """(start, end) of each begin and end marker that is a real block boundary."""
    fences = list(_fenced_ranges(text))
    begins: List[Tuple[int, int]] = []
    ends: List[Tuple[int, int]] = []
    for match in _MARKER_LINE_RE.finditer(text):
        if any(start <= match.start() < stop for start, stop in fences):
            continue
        span = (match.start(1), match.end(1))
        (begins if match.group(2) == "begin" else ends).append(span)
    return begins, ends


def _fenced_ranges(text: str) -> Iterator[Tuple[int, int]]:
    """Character ranges of fenced code blocks, an unclosed one running to the end.

    A fence closes on a line of the same character, at least as long, with
    nothing after it, and a backtick fence's opening line cannot contain
    another backtick (both as in CommonMark).
    """
    opened: Optional[Tuple[str, int, int]] = None  # (character, length, start)
    position = 0
    for line in re.findall(r"[^\n]*\n|[^\n]+$", text):
        match = _FENCE_RE.match(line.rstrip("\r\n"))
        if opened is None:
            if match and not (match.group(1)[0] == "`" and "`" in match.group(2)):
                opened = (match.group(1)[0], len(match.group(1)), position)
        elif (
            match
            and match.group(1)[0] == opened[0]
            and len(match.group(1)) >= opened[1]
            and not match.group(2).strip()
        ):
            yield opened[2], position + len(line)
            opened = None
        position += len(line)
    if opened is not None:
        yield opened[2], len(text)


def merge(existing: str, generated_body: str) -> str:
    """Return ``existing`` with the managed block replaced by ``generated_body``.

    ``generated_body`` is the rules markdown *without* markers; they are added
    here so callers cannot forget them.

    The block is written with the file's own line endings, and everything
    outside it is returned byte for byte: a file saved with CRLF used to come
    back with every hand-written line converted to LF, so `git diff` showed
    lines nobody had changed.
    """
    eol = line_ending(existing)
    # Blank lines inside the markers keep the first heading off the comment
    # line, which markdownlint reads as a heading with no space above it.
    block = "%s\n\n%s\n\n%s" % (BEGIN_MARKER, generated_body.strip(), END_MARKER)
    block = block.replace("\r\n", "\n").replace("\n", eol)

    before, managed, after = split_managed(existing)

    if managed is None:
        # First merge into a hand-written file: keep every word of it and
        # append the managed block. Appending rather than prepending matters —
        # the human's framing should still be the first thing a reader meets.
        if not existing.strip():
            return block + eol
        # Exactly one blank line between their text and the block; trailing
        # blank lines are the only thing normalized, never content.
        return existing.rstrip("\r\n") + eol + eol + block + eol

    return before + block + after


def line_ending(text: str) -> str:
    """The file's dominant line ending: ``"\\r\\n"`` or ``"\\n"``."""
    crlf = text.count("\r\n")
    return "\r\n" if crlf and crlf > text.count("\n") - crlf else "\n"


def preview(existing: str, generated_body: str) -> str:
    """Describe what a merge would change, for `--dry-run`."""
    try:
        before, managed, after = split_managed(existing)
    except MergeError as exc:
        return "cannot merge: %s" % exc

    outside = existing if managed is None else before + after
    preserved = len([ln for ln in outside.splitlines() if ln.strip()])
    if managed is None:
        return (
            "would append a managed block and preserve all %d existing "
            "non-empty line(s)" % preserved
        )
    if merge(existing, generated_body) == existing:
        return "already up to date"
    # The generated body has no markers, so they are not counted on either side.
    inner = managed[len(BEGIN_MARKER) : -len(END_MARKER)]
    old_lines = len([ln for ln in inner.splitlines() if ln.strip()])
    new_lines = len([ln for ln in generated_body.splitlines() if ln.strip()])
    return (
        "would replace the managed block (%d lines -> %d) and preserve %d "
        "hand-written line(s) outside it" % (old_lines, new_lines, preserved)
    )
