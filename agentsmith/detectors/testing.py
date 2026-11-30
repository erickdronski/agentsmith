"""Where tests live, what they are called, and which framework runs them.

Agents get test conventions wrong constantly, and the failure is quiet: a test
written in the wrong place with the wrong naming still passes locally and simply
never runs in CI. Determining the convention from the existing corpus rather
than from a config file catches the cases where the config permits several
layouts and the team has settled on one.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional

from ..evidence import MIN_SAMPLE, Confidence, Evidence, Finding, dominant
from ..repo import Repo

SECTION = "Tests"

FRAMEWORK_MARKERS = (
    ("vitest", ("vitest.config.ts", "vitest.config.js", "vitest.config.mts")),
    (
        "jest",
        ("jest.config.js", "jest.config.ts", "jest.config.mjs", "jest.config.json"),
    ),
    ("playwright", ("playwright.config.ts", "playwright.config.js")),
    ("cypress", ("cypress.config.ts", "cypress.config.js")),
    ("pytest", ("pytest.ini", "conftest.py")),
    ("mocha", (".mocharc.json", ".mocharc.yml")),
    ("karma", ("karma.conf.js",)),
)

#: A file named as a test, in any of the common conventions. Test files are
#: picked by name first: everything under a test directory includes its
#: fixtures, and kit's 159 tests were counted as 2,582 test files.
NAMED_TEST_RE = re.compile(
    r"[._-](test|spec)\.[A-Za-z]+$"  # x.test.ts, x.spec.js, x_test.go, x_spec.rb
    r"|(^|/)test_[^/]+\.py$"
    r"|(^|/)(test|spec)_[^/]+\.rb$"  # minitest test_x.rb, rack's spec_x.rb
    r"|(^|/)[A-Z][^/]*Tests?\.(java|kt|swift|cs|php|scala)$"
    r"|(^|/)[A-Z][^/]*Spec\.(scala|groovy|kt)$"
    r"|(^|/)tests/[^/]+\.rs$"  # Cargo runs each file in tests/ as a test
)

#: Directory names that hold tests.
TEST_DIRS = ("test", "tests", "spec", "specs", "__tests__")

#: A file under a test directory, named as a test or not.
TEST_DIR_RE = re.compile(r"(^|/)(tests?|__tests__|specs?)/", re.IGNORECASE)

#: A Rust source file with unit tests inside it.
RUST_INLINE_TEST_RE = re.compile(r"#\[cfg\(test\)\]|#\[(?:tokio::)?test\]")

SOURCE_EXTENSIONS = (
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".py",
    ".go",
    ".rb",
    ".rs",
    ".java",
    ".kt",
    ".swift",
    ".php",
)


def detect(repo: Repo) -> List[Finding]:
    findings: List[Finding] = []

    test_files = _test_files(repo)

    framework = _framework(repo, test_files)
    if framework:
        findings.append(framework)

    inline = _rust_inline_tests(repo)
    if inline:
        findings.append(inline)

    if len(test_files) < 3:
        # Absence is only evidence when the whole project was looked at: not
        # in a sample of a very large one, not in a subdirectory whose tests
        # live beside it (`agentsmith flask/src`), and not in a Rust crate
        # whose unit tests are `#[cfg(test)]` modules inside the source.
        if (
            _looks_like_code_repo(repo)
            and not repo.sampled
            and not repo.subdirectory
            and not _has_rust_inline_tests(repo)
        ):
            findings.append(
                Finding(
                    key="tests-absent",
                    section=SECTION,
                    rule=(
                        "No meaningful test suite was found. Before adding "
                        "tests, ask which convention the maintainers want — "
                        "there is no existing pattern to follow here."
                    ),
                    confidence=Confidence.CERTAIN,
                    evidence=[
                        Evidence(
                            "file scan",
                            "%d file(s) matched a test-file pattern" % len(test_files),
                        )
                    ],
                )
            )
        return findings

    location = _location(repo, test_files)
    if location:
        findings.append(location)

    naming = _naming(test_files)
    if naming:
        findings.append(naming)

    style = _assertion_style(repo, test_files)
    if style:
        findings.append(style)

    return findings


def _test_files(repo: Repo) -> List[str]:
    """The project's test files: those named as tests, when there are enough
    of them to be the convention; otherwise every source file under a test
    directory too, for suites (mocha's `test/*.js`) whose files are not
    named as tests."""
    named = [p for p in repo.files() if NAMED_TEST_RE.search(p)]
    if len(named) >= MIN_SAMPLE:
        return named
    in_dirs = [
        p
        for p in repo.files()
        if TEST_DIR_RE.search(p) and p.endswith(SOURCE_EXTENSIONS)
    ]
    return sorted(set(named) | set(in_dirs))


def _rust_sources(repo: Repo) -> List[str]:
    if not repo.exists("Cargo.toml"):
        return []
    return [
        p
        for p in repo.files_matching((".rs",))
        if not TEST_DIR_RE.search(p) and "/benches/" not in "/" + p
    ]


def _has_rust_inline_tests(repo: Repo) -> bool:
    return any(
        RUST_INLINE_TEST_RE.search(text)
        for _, text in repo.sample_text(_rust_sources(repo), limit=200)
    )


def _rust_inline_tests(repo: Repo) -> Optional[Finding]:
    """Unit tests inside Rust source files, which a file-name scan cannot see.

    A crate whose tests are all `#[cfg(test)]` modules was told "No
    meaningful test suite was found".
    """
    sources = _rust_sources(repo)
    if not sources:
        return None
    samples = repo.sample_text(sources, limit=200)
    inline = [path for path, text in samples if RUST_INLINE_TEST_RE.search(text)]
    if len(inline) < MIN_SAMPLE:
        return None
    return Finding(
        key="test-rust-inline",
        section=SECTION,
        rule=(
            "Rust unit tests live inside the source files, in `#[cfg(test)]` "
            "modules beside the code they test."
        ),
        confidence=Confidence.STRONG,
        evidence=[
            Evidence(
                "Rust source files",
                "contain #[cfg(test)] or #[test]",
                observed=len(inline),
                total=len(samples),
                samples=inline[:5],
            )
        ],
    )


def _looks_like_code_repo(repo: Repo) -> bool:
    return len(repo.files_matching(SOURCE_EXTENSIONS, limit=15)) >= 10


def _framework(repo: Repo, test_files: List[str]) -> Optional[Finding]:
    found = []
    for name, markers in FRAMEWORK_MARKERS:
        for marker in markers:
            if repo.exists(marker):
                found.append((name, marker))
                break

    if not any(name == "pytest" for name, _ in found):
        pytest_config = _pytest_config(repo, test_files)
        if pytest_config:
            found.append(("pytest", pytest_config))

    package = repo.read_json("package.json") or {}
    dev_deps = {}
    for key in ("dependencies", "devDependencies"):
        value = package.get(key)
        if isinstance(value, dict):
            dev_deps.update(value)
    for name in ("vitest", "jest", "mocha", "@playwright/test", "cypress", "ava"):
        if name in dev_deps and not any(f[0] in name for f in found):
            found.append((name.lstrip("@").split("/")[0], "package.json"))

    if not found:
        return _framework_from_imports(repo, test_files)

    primary = found[0]
    extras = [name for name, _ in found[1:]]
    rule = "Tests run under `%s`." % primary[0]
    if extras:
        rule += (
            " Also present: %s — check which suite a given file belongs to "
            "before adding tests to it." % ", ".join(extras)
        )
    return Finding(
        key="test-framework",
        section=SECTION,
        rule=rule,
        confidence=Confidence.CERTAIN,
        evidence=[Evidence(marker, "Config for %s" % name) for name, marker in found],
    )


def _pytest_config(repo: Repo, test_files: List[str]) -> Optional[str]:
    """pytest configured inside a shared file, or a conftest.py beside tests."""
    for filename, section in (
        ("pyproject.toml", r"^\[tool\.pytest\b"),
        ("setup.cfg", r"^\[tool:pytest\]"),
        ("tox.ini", r"^\[pytest\]"),
    ):
        if re.search(section, repo.read(filename) or "", re.M):
            return filename
    return next((p for p in test_files if p.endswith("/conftest.py")), None)


#: Runners that leave no config file behind, recognised by what the test files
#: import instead.
IMPORT_MARKERS = (
    ("unittest", re.compile(r"^(import unittest|from unittest\b)", re.M)),
    ("pytest", re.compile(r"^(import pytest|from pytest\b)", re.M)),
    (
        "node:test",
        re.compile(r"""(from\s+|require\(\s*)['"]node:test['"]"""),
    ),
)

RUNNER_RULES = {
    "unittest": "Tests run under `unittest`.",
    "pytest": "Tests run under `pytest`.",
    "node:test": "Tests run under Node's built-in test runner (`node --test`).",
}


def _framework_from_imports(repo: Repo, test_files: List[str]) -> Optional[Finding]:
    """Infer the runner from imports, by majority, across every language.

    This used to look at Python test files alone and name a runner if any of
    them imported one — so a Node project with 191 `node:test` files and one
    Python helper test was described as running under `unittest`. Counting
    every test file, and requiring a real majority, is what stops one file
    from deciding the convention.
    """
    samples = repo.sample_text(test_files, limit=200)
    counts: Dict[str, int] = {}
    for _path, text in samples:
        for name, pattern in IMPORT_MARKERS:
            if pattern.search(text):
                counts[name] = counts.get(name, 0) + 1
                break
    result = dominant(counts)
    if not result:
        return None
    return Finding(
        key="test-framework",
        section=SECTION,
        rule=RUNNER_RULES[result["value"]],
        confidence=result["confidence"],
        evidence=[
            Evidence(
                "test file imports",
                "%s imported" % result["value"],
                observed=result["observed"],
                total=result["total"],
                unit="test files",
            )
        ],
        note=_runners_up_note(result),
    )


def _location(repo: Repo, test_files: List[str]) -> Optional[Finding]:
    """Co-located next to source, or gathered in a top-level directory?"""
    counts: Dict[str, int] = {}
    samples: Dict[str, List[str]] = {}

    for path in test_files:
        directories = path.split("/")[:-1]
        nested = [d for d in directories[1:] if d in TEST_DIRS]
        if "__tests__" in directories:
            key = "in `__tests__` directories beside the code under test"
        elif directories and directories[0] in TEST_DIRS:
            key = "in a top-level `%s/` directory" % directories[0]
        elif nested:
            # Any segment, not just the parent: typescript-sdk's
            # packages/client/test/client/auth.test.ts is in a test
            # directory, and was called co-located.
            key = "in nested `%s/` directories" % nested[0]
        else:
            key = "co-located beside the file under test"
        counts[key] = counts.get(key, 0) + 1
        samples.setdefault(key, []).append(path)

    result = dominant(counts)
    if not result:
        return None

    return Finding(
        key="test-location",
        section=SECTION,
        rule="Tests live %s." % result["value"],
        confidence=result["confidence"],
        evidence=[
            Evidence(
                "test file paths",
                "Tests placed %s" % result["value"],
                observed=result["observed"],
                total=result["total"],
                samples=samples[result["value"]],
                unit="test files",
            )
        ],
        note=_runners_up_note(result),
    )


def _naming(test_files: List[str]) -> Optional[Finding]:
    counts: Dict[str, int] = {}
    samples: Dict[str, List[str]] = {}

    # Written with `<name>` placeholders, not as `test_name.py`: the latter
    # reads as a real file, and `--check` rightly reported it as missing from
    # every repository whose AGENTS.md this tool had just generated.
    patterns = (
        (re.compile(r"\.test\.[a-z]+$"), "`<name>.test.<ext>`"),
        (re.compile(r"\.spec\.[a-z]+$"), "`<name>.spec.<ext>`"),
        (re.compile(r"(^|/)test_[^/]+\.py$"), "`test_<name>.py`"),
        (re.compile(r"_test\.(py|go|rb)$"), "`<name>_test.<ext>`"),
        (re.compile(r"(^|/)[^/]*[Ss]pec\.[a-z]+$"), "`<name>Spec.<ext>`"),
    )

    for path in test_files:
        for pattern, label in patterns:
            if pattern.search(path):
                counts[label] = counts.get(label, 0) + 1
                samples.setdefault(label, []).append(path)
                break

    result = dominant(counts)
    if not result:
        return None

    return Finding(
        key="test-naming",
        section=SECTION,
        rule="Test files are named %s." % result["value"],
        confidence=result["confidence"],
        evidence=[
            Evidence(
                "test file names",
                "Named %s" % result["value"],
                observed=result["observed"],
                total=result["total"],
                samples=samples[result["value"]],
                unit="test files",
            )
        ],
        note=_runners_up_note(result),
    )


def _assertion_style(repo: Repo, test_files: List[str]) -> Optional[Finding]:
    """describe/it versus test(), expect() versus assert."""
    samples = repo.sample_text(test_files, limit=120)
    if len(samples) < MIN_SAMPLE:
        return None

    describe = sum(1 for _, t in samples if re.search(r"\bdescribe\s*\(", t))
    bare_test = sum(
        1
        for _, t in samples
        if re.search(r"^\s*(test|it)\s*\(", t, re.M)
        and not re.search(r"\bdescribe\s*\(", t)
    )

    counts = {}
    if describe:
        counts["grouped in `describe()` blocks"] = describe
    if bare_test:
        counts["written as top-level `test()` or `it()` calls"] = bare_test

    result = dominant(counts)
    if not result:
        return None

    return Finding(
        key="test-structure",
        section=SECTION,
        rule="Tests are %s." % result["value"],
        confidence=result["confidence"],
        evidence=[
            Evidence(
                "test file contents",
                "Structure: %s" % result["value"],
                observed=result["observed"],
                total=result["total"],
                unit="test files",
                samples=[p for p, _ in samples[:5]],
            )
        ],
    )


def _runners_up_note(result: dict) -> Optional[str]:
    runners = [item for item in result.get("runners_up", []) if item[1] > 0]
    if not runners or result["confidence"] == Confidence.STRONG:
        return None
    return "Not universal — also seen: %s." % ", ".join(
        "%s (%d)" % (name, count) for name, count in runners
    )
