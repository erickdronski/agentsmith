"""Package manager, task commands, and the stack a repo actually runs on.

This is the highest-value section of a generated AGENTS.md, because it is the
part an agent gets wrong most expensively. Running ``npm install`` in a pnpm
workspace does not fail loudly — it silently produces a second lockfile and a
different dependency tree, and the damage surfaces later in someone else's
branch.
"""

from __future__ import annotations

import re
from typing import Dict, List

from ..evidence import Confidence, Evidence, Finding
from ..lockfiles import PYTHON_LOCKFILES, js_lockfiles
from ..repo import Repo

SECTION = "Commands"

#: Scripts worth surfacing, in the order an agent needs them.
INTERESTING_SCRIPTS = (
    "dev",
    "start",
    "build",
    "test",
    "lint",
    "typecheck",
    "type-check",
    "format",
    "check",
    "e2e",
    "migrate",
)


def detect(repo: Repo) -> List[Finding]:
    findings: List[Finding] = []
    findings.extend(_javascript(repo))
    findings.extend(_python(repo))
    findings.extend(_other_ecosystems(repo))
    return findings


def _javascript(repo: Repo) -> List[Finding]:
    package = repo.read_json("package.json")
    if package is None:
        return []

    findings: List[Finding] = []

    # A repository with lockfiles of two managers gets an explicit warning
    # rather than a silent pick; `bun.lock` beside `bun.lockb` is one manager.
    found = js_lockfiles(repo)
    managers = []
    for _name, owner in found:
        if owner not in managers:
            managers.append(owner)

    declared = None
    raw_pm = package.get("packageManager")
    if isinstance(raw_pm, str) and "@" in raw_pm:
        declared = raw_pm.split("@", 1)[0].strip()

    if len(managers) > 1:
        names = ", ".join(name for name, _ in found)
        findings.append(
            Finding(
                key="package-manager-conflict",
                section=SECTION,
                rule=(
                    "This repository contains more than one lockfile (%s). "
                    "Confirm which package manager is authoritative before "
                    "installing anything — using the wrong one produces a "
                    "divergent dependency tree that will not fail loudly." % names
                ),
                confidence=Confidence.CERTAIN,
                evidence=[
                    Evidence(
                        "lockfiles",
                        "Multiple lockfiles present",
                        samples=[n for n, _ in found],
                    )
                ],
            )
        )
    elif found:
        manager = managers[0]
        evidence = [
            Evidence(lockfile, "Lockfile present at repository root")
            for lockfile, _ in found
        ]
        rule = "Use `%s` for all dependency operations." % manager
        if declared and declared != manager:
            rule += (
                " Note that package.json declares `packageManager: %s`, which "
                "disagrees with the lockfile — resolve this before installing." % raw_pm
            )
            evidence.append(
                Evidence("package.json", "packageManager field says %r" % raw_pm)
            )
        elif declared:
            evidence.append(
                Evidence("package.json", "packageManager field says %r" % raw_pm)
            )
        findings.append(
            Finding(
                key="package-manager",
                section=SECTION,
                rule=rule,
                confidence=Confidence.CERTAIN,
                evidence=evidence,
            )
        )
    elif declared:
        findings.append(
            Finding(
                key="package-manager",
                section=SECTION,
                rule="Use `%s` for all dependency operations." % declared,
                confidence=Confidence.CERTAIN,
                evidence=[
                    Evidence("package.json", "packageManager field says %r" % raw_pm)
                ],
            )
        )

    manager = found[0][1] if found else (declared or "npm")
    runner = "%s run" % manager if manager != "bun" else "bun run"

    scripts = package.get("scripts")
    if isinstance(scripts, dict) and scripts:
        available = [
            name
            for name in INTERESTING_SCRIPTS
            if isinstance(scripts.get(name), str) and scripts[name].strip()
        ]
        if available:
            lines = [
                "`%s %s` — %s" % (runner, name, _describe_script(name, scripts[name]))
                for name in available
            ]
            findings.append(
                Finding(
                    key="scripts",
                    section=SECTION,
                    rule="Use the package scripts rather than invoking tools "
                    "directly:\n\n" + "\n".join("- " + line for line in lines),
                    confidence=Confidence.CERTAIN,
                    evidence=[
                        Evidence(
                            "package.json",
                            "scripts block defines %d command(s)" % len(scripts),
                            samples=available,
                        )
                    ],
                )
            )

    workspaces = package.get("workspaces")
    if workspaces:
        globs = (
            workspaces
            if isinstance(workspaces, list)
            else workspaces.get("packages", [])
            if isinstance(workspaces, dict)
            else []
        )
        findings.append(
            Finding(
                key="workspaces",
                section=SECTION,
                rule=(
                    "This is a monorepo. Install from the repository root, not "
                    "from inside a package — installing in a workspace member "
                    "bypasses hoisting and produces a dependency tree that "
                    "differs from CI."
                ),
                confidence=Confidence.CERTAIN,
                evidence=[
                    Evidence(
                        "package.json",
                        "workspaces declared",
                        samples=[str(g) for g in globs][:5],
                    )
                ],
            )
        )

    stack = _detect_stack(
        package, monorepo=bool(workspaces) or repo.exists("pnpm-workspace.yaml")
    )
    if stack:
        findings.append(
            Finding(
                key="stack",
                section="Stack",
                rule="Built with %s." % _join(stack),
                confidence=Confidence.CERTAIN,
                evidence=[Evidence("package.json", "dependencies", samples=stack)],
            )
        )

    return findings


def _describe_script(name: str, command: str) -> str:
    """A script body on one line: a newline in it used to end the Markdown
    list item and print the rest of the script as a paragraph."""
    text = " ".join(command.split())
    if len(text) > 90:
        text = text[:87] + "..."
    return text


#: package name -> how the stack sentence names it, and the command that
#: shows a build script runs it.
KNOWN_STACK = (
    ("next", "Next.js", r"\bnext\b"),
    ("react", "React", None),
    ("vue", "Vue", None),
    ("svelte", "Svelte", r"\bsvelte-kit\b"),
    ("@angular/core", "Angular", r"\bng\b"),
    ("express", "Express", None),
    ("fastify", "Fastify", None),
    ("nestjs", "NestJS", None),
    ("@nestjs/core", "NestJS", r"\bnest\b"),
    ("vite", "Vite", r"\bvite\b"),
    ("webpack", "webpack", r"\bwebpack\b"),
    ("tailwindcss", "Tailwind CSS", r"\btailwindcss\b"),
    ("prisma", "Prisma", r"\bprisma\b"),
    ("drizzle-orm", "Drizzle", None),
    ("@supabase/supabase-js", "Supabase", None),
    ("expo", "Expo", r"\bexpo\b"),
    ("react-native", "React Native", None),
    ("electron", "Electron", r"\belectron(?:-builder|-forge)?\b"),
    ("typescript", "TypeScript", r"\btsc\b"),
)


def _detect_stack(package: dict, monorepo: bool = False) -> List[str]:
    """What the project is built with, as far as package.json shows it.

    `dependencies` and `peerDependencies` are the stack. `devDependencies`
    are tooling: `ky`, an HTTP client, keeps `express` there for its test
    server and was described as "Built with Express", and zod and vuejs/core
    were "Built with Vite" because Vitest needs Vite. A development
    dependency counts only in an application (a private package that is not
    a monorepo root, where everything is bundled and sits in
    devDependencies), when the build script runs it, or for TypeScript, the
    language itself.
    """
    runtime: Dict[str, str] = {}
    for key in ("dependencies", "peerDependencies"):
        value = package.get(key)
        if isinstance(value, dict):
            runtime.update({str(k): str(v) for k, v in value.items()})
    development = package.get("devDependencies")
    development = development if isinstance(development, dict) else {}
    application = package.get("private") is True and not monorepo
    scripts = package.get("scripts")
    build = (
        " ".join(
            str(scripts[name])
            for name in ("build", "dev")
            if isinstance(scripts.get(name), str)
        )
        if isinstance(scripts, dict)
        else ""
    )

    labels: List[str] = []
    for name, label, runs in KNOWN_STACK:
        if label in labels:
            continue
        tooling = name in development and (
            application or label == "TypeScript" or (runs and re.search(runs, build))
        )
        if name in runtime or tooling:
            labels.append(label)
    return labels


def _python(repo: Repo) -> List[Finding]:
    findings: List[Finding] = []
    pyproject = repo.read("pyproject.toml")
    has_requirements = repo.exists("requirements.txt")

    if not pyproject and not has_requirements and not repo.exists("setup.py"):
        return findings

    found = [(name, tool) for name, tool in PYTHON_LOCKFILES if repo.exists(name)]
    if found:
        name, tool = found[0]
        findings.append(
            Finding(
                key="python-package-manager",
                section=SECTION,
                rule="Use `%s` for Python dependency operations." % tool,
                confidence=Confidence.CERTAIN,
                evidence=[Evidence(name, "Lockfile present")],
            )
        )
    elif has_requirements:
        findings.append(
            Finding(
                key="python-package-manager",
                section=SECTION,
                rule="Python dependencies are pinned in `requirements.txt`; "
                "install with `pip install -r requirements.txt`.",
                confidence=Confidence.CERTAIN,
                evidence=[Evidence("requirements.txt", "Present at root")],
            )
        )
    elif pyproject and "[project]" in pyproject:
        findings.append(
            Finding(
                key="python-package-manager",
                section=SECTION,
                rule="Python packaging is declared in `pyproject.toml` with no "
                "lockfile; dependencies resolve at install time.",
                confidence=Confidence.CERTAIN,
                evidence=[Evidence("pyproject.toml", "[project] table present")],
            )
        )

    if pyproject and "requires-python" in pyproject:
        for line in pyproject.splitlines():
            if line.strip().startswith("requires-python"):
                findings.append(
                    Finding(
                        key="python-version",
                        section="Stack",
                        rule="Python support is constrained: `%s`. Do not use "
                        "syntax newer than the floor." % line.strip(),
                        confidence=Confidence.CERTAIN,
                        evidence=[Evidence("pyproject.toml", line.strip())],
                    )
                )
                break

    return findings


def _other_ecosystems(repo: Repo) -> List[Finding]:
    """Other ecosystems, with the commands the repository shows it uses.

    "Standard commands" used to come from a fixed table: rack, which tests
    with Minitest through `rake`, was told `bundle exec rspec`; a pure Dart
    package was told `flutter test`; a Gradle build without a wrapper was
    told `./gradlew build`. Each command now comes from evidence, and where
    there is none the line states only the fact.
    """
    findings: List[Finding] = []
    for filename, language, commands in (
        ("Cargo.toml", "Rust", ["cargo build", "cargo test"]),
        ("go.mod", "Go", ["go build ./...", "go test ./..."]),
        ("Gemfile", "Ruby", _ruby_commands(repo)),
        ("pom.xml", "Java (Maven)", ["mvn verify"]),
        ("build.gradle", "Java/Kotlin (Gradle)", _gradle_commands(repo)),
        ("build.gradle.kts", "Kotlin (Gradle)", _gradle_commands(repo)),
        ("composer.json", "PHP", ["composer install"]),
        ("Package.swift", "Swift", ["swift build", "swift test"]),
        ("pubspec.yaml", *_dart(repo)),
    ):
        if not repo.exists(filename):
            continue
        rule = "%s project (`%s` present)." % (language, filename)
        if commands:
            rule += " Standard commands: %s." % " / ".join("`%s`" % c for c in commands)
        findings.append(
            Finding(
                key="ecosystem-%s" % filename,
                section="Stack",
                rule=rule,
                confidence=Confidence.CERTAIN,
                evidence=[Evidence(filename, "Present at repository root")],
            )
        )
    return findings


def _ruby_commands(repo: Repo) -> List[str]:
    """RSpec only with evidence of RSpec; otherwise rake, if there is a Rakefile."""
    manifests = [repo.read("Gemfile") or ""] + [
        repo.read(path) or ""
        for path in repo.all_files()
        if path.endswith(".gemspec") and "/" not in path
    ]
    rspec = repo.exists(".rspec") or any(
        re.search(r"""['"]rspec(?:-core)?['"]""", text) for text in manifests
    )
    if rspec:
        return ["bundle install", "bundle exec rspec"]
    if repo.exists("Rakefile"):
        return ["bundle install", "bundle exec rake"]
    return ["bundle install"]


def _gradle_commands(repo: Repo) -> List[str]:
    return ["./gradlew build"] if repo.exists("gradlew") else ["gradle build"]


def _dart(repo: Repo):
    """("Dart/Flutter", [flutter test]) for a Flutter app, else plain Dart."""
    pubspec = repo.read("pubspec.yaml") or ""
    if re.search(r"^\s*(?:sdk:\s*flutter|flutter:)", pubspec, re.MULTILINE):
        return "Dart/Flutter", ["flutter test"]
    return "Dart", ["dart test"]


def _join(items: List[str]) -> str:
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + " and " + items[-1]
