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
from ..repo import INSTRUCTION_FILES, Repo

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
    # Every project file is counted, as `git ls-files <dir> | wc -l` would,
    # not only the sampled ones: vite's `playground/` was "1905 files" where
    # git lists 1926. Agent instruction files stay out, so that a run of
    # `--target copilot` cannot change the next run's numbers.
    counts: Dict[str, int] = {}
    for path in repo.all_files():
        if "/" in path and path not in INSTRUCTION_FILES:
            top = path.split("/", 1)[0]
            counts[top] = counts.get(top, 0) + 1
    try:
        for name in sorted(os.listdir(repo.root)):
            if name.startswith(".") and name not in (".github",):
                continue
            if os.path.isdir(os.path.join(repo.root, name)) and counts.get(name):
                entries.append((name, counts[name]))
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
                rule=(
                    "Files at the repository root are named in %s." % result["value"]
                    if directory == "."
                    else "Files in `%s/` are named in %s."
                    % (directory.rstrip("/"), result["value"])
                ),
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


def _alias_key(key: str) -> bool:
    """Is a `compilerOptions.paths` key an alias (`@/*`, `~/*`, `#lib/*`,
    `src/*`) rather than a package name (`vue`, `@vue/*`)? A monorepo maps its
    own packages there, and those imports are package imports."""
    if key.startswith(("@/", "~", "#")):
        return True
    return not key.startswith("@") and "/" in key


def _import_style(repo: Repo) -> Optional[Finding]:
    """Whether cross-directory imports go through path aliases.

    "Use path aliases" is a convention, so it needs a majority of files that
    import across directories. A `paths` table in tsconfig.json used to be
    enough on its own: vuejs/core was told so with certainty while 0 of 150
    sampled files used an alias. The table alone now supports only the fact
    that it exists.
    """
    ts_files = [
        p
        for p in repo.files_matching((".ts", ".tsx", ".js", ".jsx"))
        if ".test." not in p and ".spec." not in p
    ]
    tsconfig = repo.read_json("tsconfig.json") or {}
    options = tsconfig.get("compilerOptions")
    paths = options.get("paths") if isinstance(options, dict) else None
    keys = sorted(str(k) for k in paths) if isinstance(paths, dict) else []
    prefixes = (
        "@/",
        "~/",
        "#",
        *(key.rstrip("*") for key in keys if _alias_key(key) and key.rstrip("*")),
    )

    samples = repo.sample_text(ts_files, limit=150) if len(ts_files) >= 8 else []
    counts: Dict[str, int] = {}
    relative_deep = 0
    for _, text in samples:
        imports = re.findall(r"""from\s+['"]([^'"]+)['"]""", text)
        deep = any(spec.startswith("../../") for spec in imports)
        relative_deep += deep
        if any(spec.startswith(prefixes) for spec in imports):
            counts["alias"] = counts.get("alias", 0) + 1
        elif deep:
            counts["relative"] = counts.get("relative", 0) + 1

    result = dominant(counts)
    if result and result["value"] == "alias":
        aliases = [key for key in keys if _alias_key(key)][:5]
        rule = (
            "Cross-directory imports use path aliases%s rather than deep relative paths."
            % (" (%s)" % ", ".join("`%s`" % a for a in aliases) if aliases else "")
        )
        if relative_deep:
            rule += (
                " %d of %d sampled files still use `../../` — prefer the alias "
                "in new code." % (relative_deep, len(samples))
            )
        return Finding(
            key="import-style",
            section=SECTION,
            rule=rule,
            confidence=result["confidence"],
            evidence=[
                Evidence(
                    "import statements",
                    "Files importing through an alias, of those importing across directories",
                    observed=result["observed"],
                    total=result["total"],
                )
            ],
        )
    if keys:
        return Finding(
            key="import-paths",
            section=SECTION,
            rule="`tsconfig.json` maps import paths in `compilerOptions.paths`: %s."
            % ", ".join("`%s`" % key for key in keys[:5]),
            confidence=Confidence.CERTAIN,
            evidence=[Evidence("tsconfig.json", "compilerOptions.paths", samples=keys)],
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
