"""What the git history reveals about how this team actually works.

Commit conventions are the clearest signal in any repository, because unlike a
config file, a commit message cannot be aspirational — it either got written
that way 300 times or it did not.

This detector also surfaces two things people rarely write down and always
expect: which paths are hot enough to touch carefully, and whether the project
squashes, merges, or rebases.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional

from ..evidence import Confidence, Evidence, Finding, dominant
from ..repo import INSTRUCTION_FILES, Repo

SECTION = "Git and history"

CONVENTIONAL_RE = re.compile(
    r"^(?P<type>build|chore|ci|docs|feat|fix|perf|refactor|revert|style|test)"
    r"(?P<scope>\([^)]{1,40}\))?(?P<breaking>!)?: .+"
)

TICKET_RE = re.compile(r"^\[?([A-Z][A-Z0-9]{1,9}-\d+)\]?[:\s]")

#: Authors whose commits are written by a program. Dependabot's "Bump x"
#: subjects were 34 of the 62 that made flask "imperative".
BOT_RE = re.compile(
    r"\[bot\]|^(dependabot|renovate|github-actions|pre-commit-ci|greenkeeper|"
    r"snyk-bot|allcontributors|semantic-release-bot|mergify|copilot-swe-agent)\b",
    re.IGNORECASE,
)

#: Verbs a commit subject starts with, in the base form. A subject is
#: imperative when its first word is one of these, past tense when it is
#: one plus -ed (or an irregular past form), and third person when it is
#: one plus -s or -es. Anything else is unclassified and still counts in the
#: total, so a history mostly of other first words produces no rule.
VERBS = frozenset(
    [
        "accept",
        "add",
        "adjust",
        "align",
        "allow",
        "apply",
        "avoid",
        "bump",
        "build",
        "bundle",
        "cache",
        "catch",
        "change",
        "check",
        "clarify",
        "clean",
        "clean-up",
        "clear",
        "close",
        "collapse",
        "combine",
        "compute",
        "configure",
        "convert",
        "copy",
        "correct",
        "count",
        "create",
        "declare",
        "default",
        "define",
        "delete",
        "deprecate",
        "derive",
        "describe",
        "detect",
        "disable",
        "document",
        "drop",
        "emit",
        "enable",
        "enforce",
        "ensure",
        "escape",
        "exclude",
        "exit",
        "expand",
        "explain",
        "export",
        "expose",
        "extend",
        "extract",
        "fail",
        "fetch",
        "fill",
        "filter",
        "find",
        "finish",
        "fix",
        "flag",
        "follow",
        "format",
        "generate",
        "give",
        "guard",
        "handle",
        "hide",
        "hold",
        "ignore",
        "implement",
        "import",
        "improve",
        "include",
        "increase",
        "inline",
        "install",
        "introduce",
        "keep",
        "label",
        "leave",
        "let",
        "limit",
        "link",
        "lint",
        "list",
        "load",
        "lock",
        "log",
        "lower",
        "make",
        "mark",
        "match",
        "measure",
        "merge",
        "migrate",
        "mention",
        "move",
        "name",
        "normalize",
        "note",
        "omit",
        "open",
        "optimize",
        "order",
        "pass",
        "pick",
        "pin",
        "point",
        "polish",
        "port",
        "prefer",
        "prepare",
        "preserve",
        "prevent",
        "print",
        "protect",
        "prune",
        "publish",
        "quote",
        "raise",
        "read",
        "rebase",
        "record",
        "reduce",
        "refactor",
        "refuse",
        "regenerate",
        "reject",
        "release",
        "reload",
        "remove",
        "rename",
        "reorder",
        "replace",
        "report",
        "require",
        "reset",
        "resolve",
        "restore",
        "restrict",
        "retry",
        "return",
        "reuse",
        "revert",
        "rewrite",
        "run",
        "sample",
        "save",
        "say",
        "scope",
        "separate",
        "serve",
        "set",
        "ship",
        "show",
        "simplify",
        "skip",
        "sort",
        "speed",
        "split",
        "start",
        "stop",
        "store",
        "strip",
        "support",
        "switch",
        "sync",
        "tag",
        "teach",
        "test",
        "tidy",
        "tighten",
        "track",
        "treat",
        "trim",
        "tweak",
        "unify",
        "unpin",
        "update",
        "upgrade",
        "use",
        "validate",
        "verify",
        "warn",
        "wrap",
        "write",
        "date",
        "bring",
        "cover",
        "harden",
        "refresh",
        "rework",
        "reword",
        "wire",
    ]
)

IRREGULAR_PAST = {
    "made": "make",
    "wrote": "write",
    "built": "build",
    "ran": "run",
    "kept": "keep",
    "gave": "give",
    "held": "hold",
    "left": "leave",
    "found": "find",
    "brought": "bring",
    "taught": "teach",
    "rewrote": "rewrite",
}


def detect(repo: Repo) -> List[Finding]:
    if not repo.is_git:
        return []

    subjects = [
        subject
        for author, subject in repo.commit_log(limit=400)
        if not BOT_RE.search(author)
    ]
    findings: List[Finding] = []

    if len(subjects) < 10:
        return findings

    convention = _commit_convention(subjects)
    if convention:
        findings.append(convention)

    casing = _subject_style(subjects)
    if casing:
        findings.append(casing)

    branches = _branch_convention(repo)
    if branches:
        findings.append(branches)

    hot = _hot_paths(repo)
    if hot:
        findings.append(hot)

    return findings


def _commit_convention(subjects: List[str]) -> Optional[Finding]:
    conventional = [s for s in subjects if CONVENTIONAL_RE.match(s)]
    ticketed = [s for s in subjects if TICKET_RE.match(s)]

    total = len(subjects)
    share_conventional = len(conventional) / total
    share_ticketed = len(ticketed) / total

    if share_conventional >= 0.6:
        types: Dict[str, int] = {}
        scopes: Dict[str, int] = {}
        for subject in conventional:
            match = CONVENTIONAL_RE.match(subject)
            types[match.group("type")] = types.get(match.group("type"), 0) + 1
            scope = match.group("scope")
            if scope:
                clean = scope.strip("()")
                scopes[clean] = scopes.get(clean, 0) + 1

        rule = (
            "Commits follow Conventional Commits (`type: subject`). Types in "
            "use: %s."
            % ", ".join(
                "`%s`" % name
                for name, _ in sorted(types.items(), key=lambda i: -i[1])[:8]
            )
        )
        if scopes:
            top = sorted(scopes.items(), key=lambda i: -i[1])[:8]
            rule += " Scopes in use: %s." % ", ".join("`%s`" % s for s, _ in top)

        confidence = (
            Confidence.STRONG if share_conventional >= 0.85 else Confidence.LIKELY
        )
        return Finding(
            key="commit-convention",
            section=SECTION,
            rule=rule,
            confidence=confidence,
            evidence=[
                Evidence(
                    "git log",
                    "Subjects matching Conventional Commits",
                    observed=len(conventional),
                    total=total,
                    samples=conventional[:4],
                    unit="commits",
                )
            ],
            note=(
                None
                if share_conventional >= 0.85
                else "Not universal — %d of the last %d commits do not follow it."
                % (total - len(conventional), total)
            ),
        )

    if share_ticketed >= 0.6:
        prefixes = {}
        for subject in ticketed:
            key = TICKET_RE.match(subject).group(1).split("-")[0]
            prefixes[key] = prefixes.get(key, 0) + 1
        return Finding(
            key="commit-convention",
            section=SECTION,
            rule=(
                "Commit subjects begin with an issue key (%s). Include one."
                % ", ".join(
                    "`%s-123`" % p
                    for p, _ in sorted(prefixes.items(), key=lambda i: -i[1])[:3]
                )
            ),
            confidence=(
                Confidence.STRONG if share_ticketed >= 0.85 else Confidence.LIKELY
            ),
            evidence=[
                Evidence(
                    "git log",
                    "Subjects beginning with an issue key",
                    observed=len(ticketed),
                    total=total,
                    samples=ticketed[:4],
                    unit="commits",
                )
            ],
        )

    return None


MOODS = {
    "imperative": 'written in the imperative mood ("Add X", not "Added X")',
    "past": 'written in the past tense ("Added X")',
    "third": 'written in the third person ("Adds X")',
}


def _mood(subject: str) -> str:
    """ "imperative", "past", "third", or "other", from the first word."""
    words = re.findall(r"[A-Za-z][A-Za-z-]*", subject)
    if not words:
        return "other"
    word = words[0].lower()
    if word in VERBS:
        return "imperative"
    if word in IRREGULAR_PAST:
        return "past"
    if (
        word.endswith("ed")
        and (
            word[:-2] in VERBS
            or word[:-1] in VERBS
            or (word[:-3] in VERBS and word[-3] == word[-4])  # stopped
            or (word.endswith("ied") and word[:-3] + "y" in VERBS)  # clarified
        )
    ):
        return "past"
    if word.endswith("s") and (
        word[:-1] in VERBS
        or (word.endswith("es") and word[:-2] in VERBS)
        or (word.endswith("ies") and word[:-3] + "y" in VERBS)
    ):
        return "third"
    return "other"


def _subject_style(subjects: List[str]) -> Optional[Finding]:
    """The grammatical mood of commit subjects, over every human subject.

    Only subjects starting with one of a dozen capitalised verbs used to be
    counted, and the count was the denominator, so commerce, whose history
    is as much "Fixes"/"Adds" as "Fix"/"Add", was "imperative, strong, 64 of
    66". Every subject is classified now (case-insensitively, third person
    included), unclassified ones count in the total, and the samples are
    subjects of the winning mood.
    """
    plain = [s for s in subjects if not CONVENTIONAL_RE.match(s)]
    corpus = plain if len(plain) >= 15 else subjects
    if len(corpus) < 15:
        return None

    bodies = []
    for subject in corpus:
        match = CONVENTIONAL_RE.match(subject)
        bodies.append(subject.split(": ", 1)[1] if match else subject)

    moods = [_mood(body) for body in bodies]
    counts: Dict[str, int] = {}
    for mood in moods:
        counts[mood] = counts.get(mood, 0) + 1
    result = dominant(counts)
    if not result or result["value"] == "other":
        return None

    lengths = [len(b) for b in bodies]
    median = sorted(lengths)[len(lengths) // 2]

    return Finding(
        key="commit-subject-style",
        section=SECTION,
        rule="Commit subjects are %s. Median subject length is %d characters."
        % (MOODS[result["value"]], median),
        confidence=result["confidence"],
        evidence=[
            Evidence(
                "git log",
                "Mood of recent subjects (commits by bots left out)",
                observed=result["observed"],
                total=result["total"],
                samples=[b for b, m in zip(bodies, moods) if m == result["value"]][:4],
                unit="commits",
            )
        ],
    )


def _branch_convention(repo: Repo) -> Optional[Finding]:
    names = repo.branch_names()
    if len(names) < 5:
        return None

    counts: Dict[str, int] = {}
    samples: Dict[str, List[str]] = {}
    for name in names:
        if re.match(r"^(feat|feature|fix|bugfix|hotfix|chore|docs|release)/", name):
            key = "`type/description` (e.g. `feat/add-search`)"
        elif re.match(r"^[a-z0-9._-]+/[A-Z]+-\d+", name):
            key = "`owner/TICKET-123` "
        elif re.match(r"^[A-Z]+-\d+", name):
            key = "`TICKET-123-description`"
        elif "/" in name:
            key = "`namespace/description`"
        else:
            key = "a flat descriptive name with no prefix"
        counts[key] = counts.get(key, 0) + 1
        samples.setdefault(key, []).append(name)

    result = dominant(counts)
    if not result:
        return None

    return Finding(
        key="branch-naming",
        section=SECTION,
        rule="Branches are named %s." % result["value"].strip(),
        confidence=result["confidence"],
        evidence=[
            Evidence(
                "git refs",
                "Branch naming pattern",
                observed=result["observed"],
                total=result["total"],
                samples=samples[result["value"]],
                unit="branches",
            )
        ],
    )


def _hot_paths(repo: Repo) -> Optional[Finding]:
    """The files most likely to conflict with concurrent work.

    Two things kept this rule from being a fact. Every file in the top eight
    was listed once the first had four changes, so in a 14-commit history
    seven of eight entries were files changed once, an applied migration
    and AGENTS.md itself among them. And each line carried "changed in 15 of
    the last 15 commits", so the managed block changed on every commit and a
    scheduled merge was never idempotent. A file is now listed only when it
    changed at least three times and at least a fifth as often as the most
    changed one, never an agent instruction file, the rule needs two such
    files, and the counts are in the evidence (`--explain`), not the rule.
    """
    counts = repo.changed_file_counts(limit=300)
    if len(counts) < 20:
        return None

    # A file deleted last month can still top the churn list. Telling an agent
    # to re-read a file that no longer exists is an instruction it cannot
    # follow, so only paths that are still part of the project are ranked.
    present = set(repo.all_files()) - INSTRUCTION_FILES
    ranked = sorted(
        ((path, count) for path, count in counts.items() if path in present),
        key=lambda item: (-item[1], item[0]),
    )
    if not ranked or ranked[0][1] < 4:
        return None
    floor = max(3, ranked[0][1] / 5)
    kept = [(path, count) for path, count in ranked if count >= floor][:8]
    if len(kept) < 2:
        return None

    window = repo.recent_commit_count(limit=300) or 300
    listed = "\n".join("- `%s`" % path for path, _ in kept)
    return Finding(
        key="hot-paths",
        section=SECTION,
        rule=(
            "These files change most often, so they are the ones most likely "
            "to conflict with concurrent work. Re-read them before editing "
            "rather than working from memory:\n\n" + listed
        ),
        confidence=Confidence.STRONG,
        evidence=[
            Evidence(
                "git log --name-only",
                "Changes over the last %d commits: %s"
                % (window, ", ".join("%s %d" % (path, count) for path, count in kept)),
                samples=[path for path, _ in kept[:5]],
            )
        ],
    )
