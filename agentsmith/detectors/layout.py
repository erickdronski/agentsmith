"""Directory structure, file naming, import style, and boundaries.

Two things live here that matter disproportionately to an agent:

**File naming per directory.** Many codebases use different conventions in
different places — ``PascalCase`` for components, ``kebab-case`` for routes,
``snake_case`` for utilities — and a single repo-wide rule would be wrong
everywhere. So naming is detected per directory and reported only where a
directory has enough files to have a convention at all.

**Boundaries.** The paths an agent should not edit: generated output, vendored
code, migrations that have already run. Getting this wrong is among the more
expensive mistakes available, and it is almost never written down.
"""

from __future__ import annotations

import os
import re
from typing import Dict, List, Optional

from ..evidence import Confidence, Evidence, Finding, dominant
from ..lockfiles import ALL_LOCKFILES
from ..repo import Repo

SECTION = "Layout"
BOUNDARY_SECTION = "Do not edit"

CODE_EXTENSIONS = (
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".py",
    ".go",
    ".rb",
    ".rs",
    ".java",
    ".kt",
    ".swift",
    ".php",
    ".mjs",
    ".cjs",
)

#: Directories whose contents are generated or immutable, most specific
#: first: the generic `migrations` entry used to come first, so the Prisma and
#: Supabase messages could never be printed.
BOUNDARY_MARKERS = (
    ("supabase/migrations", "Applied migrations are immutable — add a new migration"),
    (
        "prisma/migrations",
        "Applied migrations are immutable — change the schema and generate a new migration",
    ),
    (
        "db/migrate",
        "Applied migrations are immutable — add a new one instead of editing an existing file",
    ),
    (
        "migrations",
        "Applied migrations are immutable — add a new one instead of editing an existing file",
    ),
    ("__generated__", "Generated output — change the generator or the schema instead"),
    ("generated", "Generated output — change the source of generation instead"),
)

#: A directory named for migrations holds migrations only when its files look
#: like them: numbered or timestamped names, or SQL. typescript-sdk's codemod
#: keeps its source in `src/migrations/v1-to-v2/`, and `docs/migrations/v1.md`
#: is a migration guide; both were declared immutable.
MIGRATION_FILE_RE = re.compile(r"(^|/)\d{3,}[^/]*$|\.sql$")

#: Committed directories that sampling leaves out, and what they are. A
#: `build/` directory is not here: as often as it holds output, it holds the
#: build's own hand-written scripts.
COMMITTED_OUTPUT = (
    (
        "vendor",
        "Vendored third-party code — update it from upstream rather than editing it",
    ),
    (
        "node_modules",
        "Installed dependencies committed to the repository — reinstall rather than edit",
    ),
    ("Pods", "CocoaPods dependencies — edit the Podfile"),
    ("dist", "Build output — rebuild it rather than editing it"),
    (".next", "Framework build output"),
)

#: A committed `dist/` is build output when it holds what builds produce.
BUILD_OUTPUT_RE = re.compile(r"\.(?:[cm]?js|css|map)$|\.d\.ts$")

LOCKFILES = ALL_LOCKFILES


def detect(repo: Repo) -> List[Finding]:
    findings: List[Finding] = []

    top = _top_level(repo)
    if top:
        findings.append(top)

    findings.extend(_naming_by_directory(repo))

    imports = _import_style(repo)
    if imports:
        findings.append(imports)

    boundaries = _boundaries(repo)
    if boundaries:
        findings.append(boundaries)

    return findings


def _top_level(repo: Repo) -> Optional[Finding]:
    entries = []
    try:
        for name in sorted(os.listdir(repo.root)):
            if name.startswith(".") and name not in (".github",):
                continue
            full = os.path.join(repo.root, name)
            if os.path.isdir(full):
                count = sum(1 for p in repo.files() if p.startswith(name + "/"))
                if count:
                    entries.append((name, count))
    except OSError:
        return None

    if len(entries) < 2:
        return None

    entries.sort(key=lambda item: -item[1])
    listed = "\n".join(
        "- `%s/` — %d file%s" % (name, count, "" if count == 1 else "s")
        for name, count in entries[:12]
    )
    return Finding(
        key="top-level-layout",
        section=SECTION,
        rule="Top-level structure:\n\n" + listed,
        confidence=Confidence.CERTAIN,
        evidence=[
            Evidence(
                "directory listing",
                "%d top-level source directories" % len(entries),
                samples=[name for name, _ in entries[:5]],
            )
        ],
    )


def _classify_name(stem: str) -> Optional[str]:
    if re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)+", stem):
        return "kebab-case"
    if re.fullmatch(r"[a-z0-9]+(_[a-z0-9]+)+", stem):
        return "snake_case"
    if re.fullmatch(r"[A-Z][a-zA-Z0-9]*", stem) and re.search(r"[a-z]", stem):
        return "PascalCase"
    if re.fullmatch(r"[a-z][a-zA-Z0-9]*", stem) and re.search(r"[A-Z]", stem):
        return "camelCase"
    if re.fullmatch(r"[a-z0-9]+", stem):
        return None  # Single lowercase word is consistent with several styles.
    return None


def _naming_by_directory(repo: Repo) -> List[Finding]:
    """Detect naming per directory, since conventions vary within a repo."""
    by_dir: Dict[str, Dict[str, int]] = {}
    samples: Dict[str, List[str]] = {}

    for path in repo.files():
        if not path.endswith(CODE_EXTENSIONS):
            continue
        directory = os.path.dirname(path) or "."
        stem = os.path.basename(path)
        for ext in CODE_EXTENSIONS:
            if stem.endswith(ext):
                stem = stem[: -len(ext)]
                break
        stem = re.sub(r"\.(test|spec|d|config|stories)$", "", stem)
        style = _classify_name(stem)
        if not style:
            continue
        by_dir.setdefault(directory, {})
        by_dir[directory][style] = by_dir[directory].get(style, 0) + 1
        samples.setdefault(directory, []).append(path)

    # Roll directories up to their first two path segments so a component tree
    # with 40 leaf directories reports once, not forty times.
    rolled: Dict[str, Dict[str, int]] = {}
    rolled_samples: Dict[str, List[str]] = {}
    for directory, counts in by_dir.items():
        parts = directory.split("/")
        key = "/".join(parts[:2]) if len(parts) > 1 else directory
        target = rolled.setdefault(key, {})
        for style, count in counts.items():
            target[style] = target.get(style, 0) + count
        rolled_samples.setdefault(key, []).extend(samples[directory][:3])

    findings: List[Finding] = []
    for directory in sorted(rolled):
        result = dominant(rolled[directory])
        if not result or result["confidence"] == Confidence.WEAK:
            continue
        findings.append(
            Finding(
                key="naming-%s" % directory.replace("/", "-"),
                section=SECTION,
                rule="Files in `%s/` are named in %s."
                % (directory.rstrip("/"), result["value"]),
                confidence=result["confidence"],
                evidence=[
                    Evidence(
                        "file names under %s/" % directory,
                        "%s naming" % result["value"],
                        observed=result["observed"],
                        total=result["total"],
                        samples=rolled_samples[directory][:4],
                    )
                ],
            )
        )

    # Too many naming rules is noise. Keep the best-evidenced ones.
    findings.sort(key=lambda f: -(f.evidence[0].observed or 0))
    return findings[:6]


def _import_style(repo: Repo) -> Optional[Finding]:
    ts_files = [
        p
        for p in repo.files_matching((".ts", ".tsx", ".js", ".jsx"))
        if ".test." not in p and ".spec." not in p
    ]
    if len(ts_files) < 8:
        return None

    samples = repo.sample_text(ts_files, limit=150)
    if len(samples) < 8:
        return None

    aliased = 0
    relative_deep = 0
    for _, text in samples:
        imports = re.findall(r"""from\s+['"]([^'"]+)['"]""", text)
        if any(spec.startswith(("@/", "~/", "#")) for spec in imports):
            aliased += 1
        if any(spec.startswith("../../") for spec in imports):
            relative_deep += 1

    total = len(samples)
    tsconfig = repo.read_json("tsconfig.json") or {}
    paths = (
        tsconfig.get("compilerOptions", {}).get("paths")
        if isinstance(tsconfig.get("compilerOptions"), dict)
        else None
    )

    if aliased / total >= 0.4 or paths:
        alias_names = sorted(paths.keys())[:5] if isinstance(paths, dict) else []
        rule = (
            "Cross-directory imports use path aliases%s rather than deep "
            "relative paths."
            % (
                " (%s)" % ", ".join("`%s`" % a for a in alias_names)
                if alias_names
                else ""
            )
        )
        if relative_deep:
            rule += (
                " %d of %d sampled files still use `../../` — prefer the alias "
                "in new code." % (relative_deep, total)
            )
        return Finding(
            key="import-style",
            section=SECTION,
            rule=rule,
            confidence=(
                Confidence.CERTAIN
                if paths
                else Confidence.STRONG
                if aliased / total >= 0.7
                else Confidence.LIKELY
            ),
            evidence=[
                Evidence(
                    "tsconfig.json / import statements",
                    "Alias imports present",
                    observed=aliased,
                    total=total,
                )
            ],
        )
    return None


def _linguist_generated(text: str) -> List[str]:
    """Patterns `.gitattributes` marks as generated.

    Only `linguist-generated` or `linguist-generated=true` counts. A comment,
    `=false`, `-linguist-generated` and `!linguist-generated` all say the
    opposite or nothing, and each used to be listed as generated.
    """
    patterns: List[str] = []
    for line in text.splitlines():
        tokens = line.split()
        if not tokens or tokens[0].startswith("#"):
            continue
        if any(
            token == "linguist-generated" or token.lower() == "linguist-generated=true"
            for token in tokens[1:]
        ):
            patterns.append(tokens[0])
    return patterns


def _boundaries(repo: Repo) -> Optional[Finding]:
    lines: List[str] = []
    samples: List[str] = []

    candidates: Dict[str, List[str]] = {}
    reasons: Dict[str, str] = {}
    for path in repo.files():
        parts = path.split("/")
        for marker, reason in BOUNDARY_MARKERS:
            marker_parts = marker.split("/")
            span = len(marker_parts)
            found = next(
                (
                    i
                    for i in range(len(parts) - span)
                    if parts[i : i + span] == marker_parts
                ),
                None,
            )
            if found is None:
                continue
            directory = "/".join(parts[: found + span])
            candidates.setdefault(directory, []).append(path)
            reasons.setdefault(directory, reason)
            break
    for directory in sorted(candidates):
        reason = reasons[directory]
        if "migrat" in reason and not any(
            MIGRATION_FILE_RE.search(path) for path in candidates[directory]
        ):
            continue
        lines.append("- `%s/` — %s" % (directory, reason))
        samples.append(directory)

    committed: Dict[str, List[str]] = {}
    for path in repo.excluded_files():
        parts = path.split("/")
        for marker, reason in COMMITTED_OUTPUT:
            if marker in parts[:-1]:
                directory = "/".join(parts[: parts.index(marker) + 1])
                committed.setdefault(directory, []).append(path)
                reasons[directory] = reason
                break
    for directory in sorted(committed):
        if directory.rsplit("/", 1)[-1] == "dist" and not any(
            BUILD_OUTPUT_RE.search(path) for path in committed[directory]
        ):
            continue
        lines.append("- `%s/` — %s" % (directory, reasons[directory]))
        samples.append(directory)

    present_locks = [name for name in LOCKFILES if repo.exists(name)]
    if present_locks:
        lines.append(
            "- %s — regenerate through the package manager, never hand-edit"
            % ", ".join("`%s`" % name for name in present_locks)
        )
        samples.extend(present_locks)

    for pattern in _linguist_generated(repo.read(".gitattributes") or ""):
        if pattern in present_locks:
            continue  # already listed as a lockfile
        lines.append("- `%s` — marked linguist-generated" % pattern)
        samples.append(pattern)

    if not lines:
        return None

    return Finding(
        key="boundaries",
        section=BOUNDARY_SECTION,
        rule="Do not hand-edit these:\n\n" + "\n".join(sorted(set(lines))),
        confidence=Confidence.CERTAIN,
        evidence=[
            Evidence(
                "directory scan and .gitattributes",
                "Generated, vendored, or immutable paths",
                samples=samples[:5],
            )
        ],
    )
