"""Tests for drift detection.

Precision matters more than recall here. A checker that reports a false
contradiction gets removed from CI within a week, taking the true findings with
it — so roughly half of these tests assert that something is *not* reported.
"""

import os
import unittest

from agentsmith.detectors import run_all
from agentsmith.drift import AGENT_FILES, check, find_agent_file

from .fixtures import TS_SOURCE, FixtureRepo


def run_check(fixture, agent_file=None):
    repo = fixture.repo()
    return check(repo, run_all(repo), agent_file=agent_file)


def kinds(result, kind):
    return [d for d in result["drift"] if d["kind"] == kind]


class TestFileDiscovery(unittest.TestCase):
    def test_finds_agents_md_first(self):
        with FixtureRepo() as fixture:
            fixture.write("AGENTS.md", "# a")
            fixture.write("CLAUDE.md", "# c")
            self.assertEqual(find_agent_file(fixture.repo()), "AGENTS.md")

    def test_falls_back_to_claude_md(self):
        with FixtureRepo() as fixture:
            fixture.write("CLAUDE.md", "# c")
            self.assertEqual(find_agent_file(fixture.repo()), "CLAUDE.md")

    def test_reports_when_there_is_nothing_to_check(self):
        with FixtureRepo() as fixture:
            fixture.write("README.md", "# r")
            result = run_check(fixture)
            self.assertFalse(result["checked"])
            self.assertIn("No instruction file", result["message"])

    def test_nothing_to_check_names_every_file_it_looked_for(self):
        """It named three of the seven, so a lone GEMINI.md that `--check`
        did find looked like a file it would never read."""
        with FixtureRepo() as fixture:
            message = run_check(fixture)["message"]
            for name in AGENT_FILES:
                self.assertIn(name, message)
            self.assertIsNone(run_check(fixture)["file"])


class TestPackageManagerContradictions(unittest.TestCase):
    def test_npm_instructions_against_a_pnpm_lockfile(self):
        with FixtureRepo() as fixture:
            fixture.write_json("package.json", {"name": "x"})
            fixture.write("pnpm-lock.yaml", "")
            fixture.write("AGENTS.md", "Run `npm install` to set up.")
            result = run_check(fixture)
            contradictions = kinds(result, "contradiction")
            self.assertEqual(len(contradictions), 1)
            self.assertEqual(contradictions[0]["severity"], "error")
            self.assertIn("pnpm", contradictions[0]["suggestion"])

    def test_matching_instructions_produce_no_contradiction(self):
        with FixtureRepo() as fixture:
            fixture.write_json("package.json", {"name": "x"})
            fixture.write("pnpm-lock.yaml", "")
            fixture.write("AGENTS.md", "Run `pnpm install` to set up.")
            self.assertEqual(kinds(run_check(fixture), "contradiction"), [])

    def test_bare_word_yarn_is_not_enough_to_flag(self):
        """ "yarn" appears in prose constantly. Require a real subcommand."""
        with FixtureRepo() as fixture:
            fixture.write_json("package.json", {"name": "x"})
            fixture.write("pnpm-lock.yaml", "")
            fixture.write(
                "AGENTS.md", "We migrated off yarn last year. Use `pnpm install`."
            )
            self.assertEqual(kinds(run_check(fixture), "contradiction"), [])

    def test_no_lockfile_means_no_opinion(self):
        with FixtureRepo() as fixture:
            fixture.write_json("package.json", {"name": "x"})
            fixture.write("AGENTS.md", "Run `npm install`.")
            self.assertEqual(kinds(run_check(fixture), "contradiction"), [])


class TestCorrectSentencesAreNotContradictions(unittest.TestCase):
    """Each AGENTS.md here is right for its repository, and each made
    `--check` exit 1 with a contradiction, the one class that fails CI."""

    def contradictions(self, lockfile, text, package=None):
        with FixtureRepo() as fixture:
            fixture.write_json("package.json", package or {"name": "x"})
            fixture.write(lockfile, "")
            fixture.write("AGENTS.md", text)
            return kinds(run_check(fixture), "contradiction")

    def assert_clean(self, lockfile, text, package=None):
        found = self.contradictions(lockfile, text, package)
        self.assertEqual(found, [], text)

    def test_a_command_the_reader_is_told_not_to_run(self):
        self.assert_clean(
            "pnpm-lock.yaml",
            "Use pnpm. Never run `npm install` here; it creates a second lockfile.",
        )
        self.assert_clean("pnpm-lock.yaml", "Use `pnpm install`, not `npm install`.")
        self.assert_clean(
            "pnpm-lock.yaml",
            "Do not run\n`npm install`, which writes package-lock.json.",
        )

    def test_installing_the_package_manager_itself(self):
        self.assert_clean(
            "pnpm-lock.yaml", "Install pnpm first: `npm install -g pnpm`."
        )
        self.assert_clean("pnpm-lock.yaml", "`npm i -g npm@^11.5.2 && pnpm run build`")
        self.assert_clean(
            "bun.lock", "Get Bun with `npm install bun`, then `bun install`."
        )

    def test_history_of_a_migration(self):
        self.assert_clean(
            "pnpm-lock.yaml",
            "We migrated from npm to pnpm in 2024; old docs that say npm install "
            "are wrong.",
        )
        self.assert_clean("pnpm-lock.yaml", "We used to run `npm install`.")

    def test_a_question_and_its_answer(self):
        self.assert_clean(
            "yarn.lock",
            "Publishing uses `npm run build` under the hood? No: run `yarn build`.",
        )

    def test_instructions_for_people_who_install_the_package(self):
        self.assert_clean(
            "yarn.lock", "Users install the package with `npm install x`."
        )
        self.assert_clean(
            "package-lock.json",
            "End users can add this library with `pnpm add x`, `yarn add x` or "
            "`bun add x`. Contributors: `npm ci`.",
        )

    def test_a_fenced_counter_example(self):
        self.assert_clean(
            "pnpm-lock.yaml",
            "Use `pnpm run build`.\n\n```bash\n# wrong, do not do this:\n"
            "npm install\n```\n",
        )
        self.assert_clean(
            "pnpm-lock.yaml",
            "Do not do this:\n\n```bash\nnpm install\n```\n",
        )
        self.assert_clean(
            "pnpm-lock.yaml", "```bash\npnpm install  # not npm install\n```\n"
        )

    def test_plain_instructions_are_still_contradictions(self):
        for text in (
            "Run `npm install` before anything else.",
            "Don't forget to run `npm install`.",
            "Set up:\n\n```bash\nnpm install\nnpm run build\n```\n",
            "- `npm ci`\n- Never commit secrets.",
            "Run `npm install x` to add a dependency.",
        ):
            self.assertEqual(len(self.contradictions("pnpm-lock.yaml", text)), 1, text)

    def test_each_wrong_manager_is_reported_once(self):
        found = self.contradictions(
            "package-lock.json", "Run `pnpm install`, then `yarn run build`."
        )
        self.assertEqual(len(found), 2)


class TestLockfiles(unittest.TestCase):
    """The generator, the drift check and "Do not edit" read one table."""

    def test_every_javascript_lockfile_is_known_everywhere(self):
        from agentsmith.detectors import layout, packaging
        from agentsmith.lockfiles import ALL_LOCKFILES, JS_LOCKFILES

        self.assertIs(layout.LOCKFILES, ALL_LOCKFILES)
        for lockfile, manager in JS_LOCKFILES:
            other = "pnpm" if manager != "pnpm" else "npm"
            with FixtureRepo() as fixture:
                fixture.write_json("package.json", {"name": "x"})
                fixture.write(lockfile, "")
                fixture.write("AGENTS.md", "Run `%s install` first." % other)
                rule = {f.key: f for f in packaging.detect(fixture.repo())}
                self.assertIn("`%s`" % manager, rule["package-manager"].rule)
                found = kinds(run_check(fixture), "contradiction")
                self.assertEqual(len(found), 1, lockfile)
                self.assertIn(lockfile, found[0]["message"])
                boundaries = {f.key: f for f in layout.detect(fixture.repo())}
                self.assertIn(lockfile, boundaries["boundaries"].rule)

    def test_bun_text_lockfile_is_checked(self):
        """`bun.lock` is Bun's default since 1.2; the check said "No drift"."""
        with FixtureRepo() as fixture:
            fixture.write_json("package.json", {"name": "x"})
            fixture.write("bun.lock", "{}")
            fixture.write("AGENTS.md", "Run `npm install` then `npm run build`.")
            found = kinds(run_check(fixture), "contradiction")
            self.assertEqual(len(found), 1)
            self.assertIn("bun.lock", found[0]["message"])

    def test_both_bun_lockfiles_are_one_manager(self):
        from agentsmith.detectors import packaging

        with FixtureRepo() as fixture:
            fixture.write_json("package.json", {"name": "x"})
            fixture.write("bun.lock", "{}")
            fixture.write("bun.lockb", "")
            found = {f.key: f for f in packaging.detect(fixture.repo())}
            self.assertNotIn("package-manager-conflict", found)
            self.assertIn("`bun`", found["package-manager"].rule)

    def test_two_managers_without_a_declaration_are_not_checked(self):
        with FixtureRepo() as fixture:
            fixture.write_json("package.json", {"name": "x"})
            fixture.write("package-lock.json", "{}")
            fixture.write("pnpm-lock.yaml", "")
            fixture.write("AGENTS.md", "Use `pnpm install`.")
            result = run_check(fixture)
            self.assertEqual(kinds(result, "contradiction"), [])
            self.assertTrue(any("for pnpm and npm" in n for n in result["notes"]))

    def test_two_managers_with_a_declaration_follow_it(self):
        with FixtureRepo() as fixture:
            fixture.write_json(
                "package.json", {"name": "x", "packageManager": "pnpm@9.0.0"}
            )
            fixture.write("package-lock.json", "{}")
            fixture.write("pnpm-lock.yaml", "")
            fixture.write("AGENTS.md", "Use `npm install`.")
            found = kinds(run_check(fixture), "contradiction")
            self.assertEqual(len(found), 1)
            self.assertIn("pnpm-lock.yaml", found[0]["message"])


class TestStaleScripts(unittest.TestCase):
    def test_optional_and_workspace_invocations_do_not_require_root_scripts(self):
        with FixtureRepo() as fixture:
            fixture.write_json("package.json", {"scripts": {"test": "echo ok"}})
            fixture.write_json(
                "packages/web/package.json", {"scripts": {"build": "tsc"}}
            )
            fixture.write(
                "AGENTS.md",
                "\n".join(
                    "`%s`" % command
                    for command in (
                        "npm run --if-present lint",
                        "npm run lint --if-present",
                        "npm run --workspace web build",
                        "npm run build -w web",
                        "npm run build --workspace=web",
                        "npm run build --workspaces --if-present",
                        "npm run build --prefix packages/web",
                    )
                ),
            )
            self.assertEqual(kinds(run_check(fixture), "contradiction"), [])

    def test_script_arguments_and_adjacent_commands_do_not_make_a_script_optional(self):
        with FixtureRepo() as fixture:
            fixture.write_json("package.json", {"scripts": {"test": "echo ok"}})
            fixture.write(
                "AGENTS.md",
                "`npm run missing-args -- --if-present`\n"
                "`npm run missing-chain && npm run optional --if-present`\n"
                "`npm run missing-inline` and `npm run test -w web`\n"
                "`npm run missing-required --if-present=false`\n"
                "`pnpm run missing-pnpm --if-present`",
            )
            errors = [
                item["message"] for item in kinds(run_check(fixture), "contradiction")
            ]
            names = {
                "missing-args",
                "missing-chain",
                "missing-inline",
                "missing-required",
                "missing-pnpm",
            }
            self.assertEqual(len(errors), len(names), errors)
            for name in names:
                self.assertTrue(any("`%s`" % name in message for message in errors))

    def test_missing_script_is_an_error(self):
        with FixtureRepo() as fixture:
            fixture.write_json(
                "package.json", {"name": "x", "scripts": {"test": "vitest"}}
            )
            fixture.write("AGENTS.md", "Run `npm run verify` before pushing.")
            errors = [
                d
                for d in run_check(fixture)["drift"]
                if d["kind"] == "contradiction" and d["severity"] == "error"
            ]
            self.assertTrue(errors)
            self.assertIn("verify", errors[0]["message"])

    def test_existing_script_is_fine(self):
        with FixtureRepo() as fixture:
            fixture.write_json(
                "package.json", {"name": "x", "scripts": {"test": "vitest"}}
            )
            fixture.write("AGENTS.md", "Run `npm run test`.")
            self.assertFalse(
                [
                    d
                    for d in run_check(fixture)["drift"]
                    if "no such script" in d["message"]
                ]
            )

    def test_script_is_checked_in_each_referenced_package(self):
        with FixtureRepo() as fixture:
            fixture.write_json("package.json", {"scripts": {"rootonly": "echo root"}})
            fixture.write_json(
                "packages/web/package.json", {"scripts": {"build": "tsc"}}
            )
            fixture.write_json(
                "packages/api/package.json", {"scripts": {"test": "vitest"}}
            )
            fixture.write(
                "AGENTS.md",
                (
                    "`npm run build` (in `packages/web/`), then `npm run build`.\n"
                    "`npm run build && npm run rootonly` (in `packages/api/`).\n"
                ),
            )
            errors = [
                item["message"] for item in kinds(run_check(fixture), "contradiction")
            ]
            self.assertEqual(len(errors), 3, errors)
            self.assertTrue(
                any("build" in m and "but package.json" in m for m in errors)
            )
            for name in ("build", "rootonly"):
                self.assertTrue(
                    any(name in m and "packages/api/package.json" in m for m in errors)
                )

    def test_subdirectory_of_workspace_uses_its_nearest_manifest(self):
        with FixtureRepo() as fixture:
            fixture.write_json("package.json", {"scripts": {"test": "echo root"}})
            fixture.write_json(
                "apps/.frontend/package.json", {"scripts": {"build": "vite build"}}
            )
            fixture.write("apps/.frontend/src/index.ts", "export {};")
            fixture.write(
                "AGENTS.md", "`npm run build -- --mode=dev` (in `apps/.frontend/src/`)"
            )
            self.assertEqual(kinds(run_check(fixture), "contradiction"), [])

    def test_manifest_without_scripts_still_owns_its_workspace(self):
        with FixtureRepo() as fixture:
            fixture.write_json("package.json", {"scripts": {"build": "tsc"}})
            fixture.write_json("packages/web/package.json", {"name": "web"})
            fixture.write("AGENTS.md", "`npm run build` (in `packages/web/`)")
            errors = kinds(run_check(fixture), "contradiction")
            self.assertEqual(len(errors), 1, errors)
            self.assertIn("packages/web/package.json", errors[0]["message"])
            self.assertIn("(none)", errors[0]["suggestion"])


class TestScriptsThatAreNotMissing(unittest.TestCase):
    """Three correct sentences each failed CI with "defines no such script"."""

    def contradictions(self, text):
        with FixtureRepo() as fixture:
            fixture.write_json(
                "package.json",
                {
                    "name": "x",
                    "scripts": {"build": "tsc"},
                    "devDependencies": {"eslint": "9", "typescript": "5"},
                },
            )
            fixture.write_json("web/package.json", {"scripts": {"dev": "vite"}})
            fixture.write("src/index.ts", TS_SOURCE)
            fixture.write("AGENTS.md", text)
            return kinds(run_check(fixture), "contradiction")

    def test_a_script_run_after_cd_belongs_to_that_directory(self):
        for text in (
            "Frontend lives in `web/`. To work on it: `cd web && npm run dev`.",
            "Run `(cd web && npm run dev)` in a second terminal.",
            "```bash\ncd web && npm run dev && npm run dev\n```\n",
        ):
            self.assertEqual(self.contradictions(text), [], text)
        found = self.contradictions("`cd web && npm run lint`")
        self.assertEqual(len(found), 1)
        self.assertIn("web/package.json", found[0]["message"])

    def test_bun_runs_files(self):
        self.assertEqual(
            self.contradictions("Run the entry point with `bun run src/index.ts`."), []
        )
        self.assertEqual(self.contradictions("Try `bun run scripts/seed.mjs`."), [])

    def test_yarn_and_pnpm_run_dependency_binaries(self):
        for text in (
            "Lint with `yarn run eslint .`.",
            "Type-check with `pnpm run tsc --noEmit`.",
        ):
            self.assertEqual(self.contradictions(text), [], text)

    def test_npm_run_does_not_run_binaries(self):
        found = self.contradictions("Lint with `npm run eslint`.")
        self.assertEqual(len(found), 1)

    def test_a_missing_script_is_still_a_contradiction(self):
        found = self.contradictions("Run `npm run verify` before pushing.")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["severity"], "error")
        self.assertIn("`verify`", found[0]["message"])


class TestStalePaths(unittest.TestCase):
    def test_missing_repo_rooted_path_is_reported(self):
        with FixtureRepo() as fixture:
            fixture.write("src/index.ts", TS_SOURCE)
            fixture.write("AGENTS.md", "Entry point is `src/main.ts`.")
            stale = [
                d for d in run_check(fixture)["drift"] if "src/main.ts" in d["message"]
            ]
            self.assertTrue(stale)

    def test_existing_path_is_not_reported(self):
        with FixtureRepo() as fixture:
            fixture.write("src/index.ts", TS_SOURCE)
            fixture.write("AGENTS.md", "Entry point is `src/index.ts`.")
            self.assertFalse(
                [d for d in run_check(fixture)["drift"] if d["kind"] == "stale"]
            )

    def test_sibling_repository_references_are_not_stale(self):
        """The false positive that would get this tool uninstalled.

        Instruction files legitimately point at sibling repos and deploy
        targets. Those are not paths in this repository and must not be
        reported as missing.
        """
        with FixtureRepo() as fixture:
            fixture.write("src/index.ts", TS_SOURCE)
            fixture.write(
                "AGENTS.md",
                "The landing site lives in `other-repo/` and shares `../shared/lib.ts`.",
            )
            self.assertFalse(
                [d for d in run_check(fixture)["drift"] if d["kind"] == "stale"]
            )

    def test_prose_in_backticks_is_not_treated_as_a_path(self):
        with FixtureRepo() as fixture:
            fixture.write("src/index.ts", TS_SOURCE)
            fixture.write(
                "AGENTS.md",
                "Use `Node.js` and `TypeScript`. Prefer `async/await` over "
                "`.then()`. Call `useState` not `this.state`.",
            )
            self.assertFalse(
                [d for d in run_check(fixture)["drift"] if d["kind"] == "stale"]
            )


class TestStaleReferenceResolution(unittest.TestCase):
    """Two false positives from real repositories, pinned here.

    "then a plain `install.sh`" named a file in `automation/`, and
    `data/properties/<slug>/facts.toml` named a ledger that exists once per
    property. Both were reported as missing.
    """

    def stale(self, fixture):
        return [
            d["message"] for d in run_check(fixture)["drift"] if d["kind"] == "stale"
        ]

    def test_bare_filename_found_in_a_subdirectory(self):
        with FixtureRepo() as fixture:
            fixture.write("automation/install.sh", "#!/bin/sh\n")
            fixture.write("AGENTS.md", "Deploy, then run a plain `install.sh`.")
            self.assertEqual(self.stale(fixture), [])

    def test_bare_filename_found_in_a_tracked_tooling_directory(self):
        with FixtureRepo(git=True) as fixture:
            fixture.write(".cursor/install.sh", "#!/bin/sh\n")
            fixture.write("AGENTS.md", "Run `install.sh` once.")
            self.assertEqual(self.stale(fixture), [])

    def test_bare_filename_missing_everywhere_is_still_reported(self):
        with FixtureRepo() as fixture:
            fixture.write("automation/setup.sh", "#!/bin/sh\n")
            fixture.write("AGENTS.md", "Run `install.sh` once.")
            self.assertTrue(any("install.sh" in m for m in self.stale(fixture)))

    def test_bare_filename_only_in_vendored_code_is_reported(self):
        """A dependency's file is not the project's file."""
        with FixtureRepo() as fixture:
            fixture.write("node_modules/pkg/install.sh", "#!/bin/sh\n")
            fixture.write("src/index.ts", TS_SOURCE)
            fixture.write("AGENTS.md", "Run `install.sh` once.")
            self.assertTrue(any("install.sh" in m for m in self.stale(fixture)))

    def test_bare_filename_only_in_ignored_files_is_reported(self):
        with FixtureRepo(git=True) as fixture:
            fixture.write(".gitignore", "build-output/\n")
            fixture.write("build-output/install.sh", "#!/bin/sh\n")
            fixture.write("AGENTS.md", "Run `install.sh` once.")
            self.assertTrue(any("install.sh" in m for m in self.stale(fixture)))

    def test_angle_bracket_placeholder_matches_as_a_glob(self):
        with FixtureRepo() as fixture:
            fixture.write("data/properties/hotel-a/facts.toml", "")
            fixture.write("data/properties/hotel-b/facts.toml", "")
            fixture.write(
                "AGENTS.md",
                "Claims live in `data/properties/<slug>/facts.toml`; every claim "
                "needs a `facts.toml` entry.",
            )
            self.assertEqual(self.stale(fixture), [])

    def test_other_placeholder_spellings(self):
        with FixtureRepo() as fixture:
            fixture.write("docs/adr/0001-record-decisions.md", "")
            fixture.write("src/features/search/index.ts", TS_SOURCE)
            fixture.write("supabase/migrations/0007_add_users.sql", "")
            fixture.write(
                "AGENTS.md",
                "Write ADRs as `docs/adr/NNNN-title.md`. Features export from "
                "`src/features/{feature}/index.ts`, so `src/**/index.ts` is the "
                "entry pattern; see `src/.../index.ts`. Migrations are "
                "`supabase/migrations/*.sql`.",
            )
            self.assertEqual(self.stale(fixture), [])

    def test_placeholder_path_matching_nothing_is_reported(self):
        with FixtureRepo() as fixture:
            fixture.write("data/ledger/hotel-a.toml", "")
            fixture.write(
                "AGENTS.md", "Claims live in `data/properties/<slug>/facts.toml`."
            )
            self.assertEqual(self.stale(fixture), [])  # `data/properties` is gone too
            fixture.write("data/properties/README.md", "")
            self.assertTrue(
                any(
                    "data/properties/<slug>/facts.toml" in m
                    for m in self.stale(fixture)
                )
            )

    def test_placeholder_rooted_nowhere_is_not_reported(self):
        """`<your-repo>/x` and a gitignored `dist/*` are not checkable here."""
        with FixtureRepo(git=True) as fixture:
            fixture.write(".gitignore", "dist/\n")
            fixture.write("dist/bundle.js", "")
            fixture.write("src/index.ts", TS_SOURCE)
            fixture.write(
                "AGENTS.md", "Clone into `<your-repo>/agents/`. Ignore `dist/*`."
            )
            self.assertEqual(self.stale(fixture), [])

    def test_bare_glob_is_a_naming_convention_not_a_reference(self):
        with FixtureRepo() as fixture:
            fixture.write("src/index.ts", TS_SOURCE)
            fixture.write("AGENTS.md", "Name tests `*.test.ts`.")
            self.assertEqual(self.stale(fixture), [])

    def test_literal_bracket_route_is_checked_literally(self):
        """Next.js and expo-router use real `[id]` names. They must not be
        read as wildcards first, or a renamed route would be hidden."""
        with FixtureRepo() as fixture:
            fixture.write("src/app/product/[id].tsx", TS_SOURCE)
            fixture.write(
                "AGENTS.md", "The product screen is `src/app/product/[id].tsx`."
            )
            self.assertEqual(self.stale(fixture), [])

    def test_missing_bracket_route_is_reported(self):
        with FixtureRepo() as fixture:
            fixture.write("src/app/index.tsx", TS_SOURCE)
            fixture.write(
                "AGENTS.md", "The product screen is `src/app/product/[id].tsx`."
            )
            self.assertTrue(any("[id].tsx" in m for m in self.stale(fixture)))

    def test_bracket_used_as_a_template_falls_back_to_a_glob(self):
        with FixtureRepo() as fixture:
            fixture.write("docs/topics/billing.md", "")
            fixture.write("AGENTS.md", "One page per topic: `docs/topics/[topic].md`.")
            self.assertEqual(self.stale(fixture), [])

    def test_genuinely_missing_literal_path_is_still_reported(self):
        with FixtureRepo() as fixture:
            fixture.write("scripts/deploy.sh", "")
            fixture.write("AGENTS.md", "Run `scripts/release.sh`.")
            self.assertTrue(any("scripts/release.sh" in m for m in self.stale(fixture)))


class TestGeneratedOutputChecksClean(unittest.TestCase):
    """A file this tool generates must pass this tool's own check.

    It did not: "Test files are named `test_name.py`" was reported as a
    reference to a missing file, in every pytest repository, on a file
    generated seconds earlier.
    """

    def test_freshly_generated_file_has_no_drift(self):
        from agentsmith.render import render_markdown

        with FixtureRepo(git=True) as fixture:
            fixture.write_many(
                ["tests/test_%s.py" % n for n in "abcdefgh"], "import unittest\n"
            )
            fixture.write("pyproject.toml", "[tool.ruff]\nline-length = 100\n")
            for i in range(12):
                fixture.commit("Add feature %d" % i, touch="src/feature_%d.py" % i)
            repo = fixture.repo()
            findings = run_all(repo)
            generated = render_markdown(findings, "repo")
            self.assertIn("Test files are named", generated)
            fixture.write("AGENTS.md", generated)
            result = check(fixture.repo(), findings)
            self.assertEqual(result["drift"], [], result["drift"])


class TestImportsAndFrontmatter(unittest.TestCase):
    def test_claude_md_that_only_imports_is_checked_through_the_import(self):
        with FixtureRepo() as fixture:
            fixture.write_json("package.json", {"name": "x"})
            fixture.write("pnpm-lock.yaml", "")
            fixture.write("AGENTS.md", "Run `npm install`. See `src/missing.ts`.")
            fixture.write("src/index.ts", TS_SOURCE)
            fixture.write("CLAUDE.md", "@AGENTS.md\n")
            result = run_check(fixture, agent_file="CLAUDE.md")
            self.assertEqual(result["imports"], ["AGENTS.md"])
            self.assertEqual(result["errors"], 1)
            self.assertTrue(
                any(
                    "AGENTS.md references `src/missing.ts`" in d["message"]
                    for d in result["drift"]
                )
            )

    def test_import_satisfies_documentation_checks(self):
        """CLAUDE.md alone says nothing about tests; what Claude reads does."""
        with FixtureRepo() as fixture:
            fixture.write("supabase/migrations/001.sql", "select 1;")
            fixture.write("AGENTS.md", "Never edit applied migrations.")
            fixture.write("CLAUDE.md", "# CLAUDE.md\n\nSee:\n\n@AGENTS.md\n")
            result = run_check(fixture, agent_file="CLAUDE.md")
            self.assertEqual(kinds(result, "undocumented"), [])

    def test_import_of_a_missing_file_is_reported(self):
        with FixtureRepo() as fixture:
            fixture.write("CLAUDE.md", "@docs/conventions.md\n")
            result = run_check(fixture, agent_file="CLAUDE.md")
            self.assertTrue(
                any(
                    "imports `@docs/conventions.md`" in d["message"]
                    for d in result["drift"]
                )
            )

    def test_package_scopes_and_mentions_are_not_imports(self):
        with FixtureRepo() as fixture:
            fixture.write(
                "CLAUDE.md",
                "Ping @alice. We use @types/node and email ops@example.com.\n",
            )
            result = run_check(fixture, agent_file="CLAUDE.md")
            self.assertEqual(result["imports"], [])
            self.assertEqual(kinds(result, "stale"), [])

    def test_mdc_frontmatter_is_ignored(self):
        with FixtureRepo() as fixture:
            fixture.write("src/index.ts", TS_SOURCE)
            fixture.write(
                ".cursor/rules/x.mdc",
                "---\ndescription: Rules for `src/legacy.ts`\nglobs: src/**/*.ts\n"
                "alwaysApply: true\n---\n\nEntry point is `src/index.ts`.\n",
            )
            result = run_check(fixture, agent_file=".cursor/rules/x.mdc")
            self.assertTrue(result["checked"])
            self.assertEqual(kinds(result, "stale"), [])

    def test_mdc_frontmatter_saved_with_crlf_and_bom_is_ignored(self):
        # Written as bytes so the line endings are CRLF on every platform;
        # this is how a rule file saved by a Windows editor arrives.
        with FixtureRepo() as fixture:
            fixture.write("src/index.ts", TS_SOURCE)
            content = (
                "\ufeff---\r\ndescription: Rules for `src/legacy.ts`\r\n"
                "alwaysApply: true\r\n---\r\n\r\nEntry point is `src/index.ts`.\r\n"
            )
            path = os.path.join(fixture.root, ".cursor", "rules", "x.mdc")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as handle:
                handle.write(content.encode("utf-8"))
            result = run_check(fixture, agent_file=".cursor/rules/x.mdc")
            self.assertTrue(result["checked"])
            self.assertEqual(kinds(result, "stale"), [])

    def test_discovery_never_picks_a_directory(self):
        with FixtureRepo() as fixture:
            fixture.write(".cursor/rules/team.mdc", "---\nalwaysApply: true\n---\n")
            self.assertIsNone(find_agent_file(fixture.repo()))
            fixture.write(".cursor/rules/agentsmith.mdc", "rules")
            self.assertEqual(
                find_agent_file(fixture.repo()), ".cursor/rules/agentsmith.mdc"
            )


class TestNothingIsSilentlyLeftUnchecked(unittest.TestCase):
    """`--check` read the first 120,000 bytes of an instruction file, stopped
    following imports at depth five, and reported at most 20 stale
    references, each without a word."""

    def test_a_contradiction_at_the_end_of_a_long_file_is_found(self):
        with FixtureRepo() as fixture:
            fixture.write_json("package.json", {"name": "x"})
            fixture.write("pnpm-lock.yaml", "")
            filler = "Notes about the architecture that go on for a while.\n" * 2500
            fixture.write("AGENTS.md", filler + "Run `npm install` first.\n")
            self.assertGreater(len(filler), 120_000)
            self.assertEqual(len(kinds(run_check(fixture), "contradiction")), 1)

    def test_imports_beyond_the_depth_agents_follow_are_reported(self):
        with FixtureRepo() as fixture:
            fixture.write("CLAUDE.md", "@d1.md\n")
            for depth in range(1, 7):
                fixture.write("d%d.md" % depth, "@d%d.md\n" % (depth + 1))
            result = run_check(fixture, agent_file="CLAUDE.md")
            self.assertEqual(result["imports"], ["d%d.md" % i for i in range(1, 6)])
            deep = [d for d in result["drift"] if "imports deep" in d["message"]]
            self.assertEqual(len(deep), 1)
            self.assertIn("d5.md imports `@d6.md`", deep[0]["message"])
            self.assertEqual(deep[0]["severity"], "warning")

    def test_every_stale_reference_is_reported(self):
        with FixtureRepo() as fixture:
            fixture.write("src/index.ts", TS_SOURCE)
            fixture.write(
                "AGENTS.md", "\n".join("See `src/gone%d.ts`." % i for i in range(30))
            )
            result = run_check(fixture)
            self.assertEqual(result["warnings"], 30)

    def test_an_instruction_file_too_large_to_read_is_an_error(self):
        from agentsmith.repo import MAX_DOCUMENT_BYTES

        with FixtureRepo() as fixture:
            fixture.write("AGENTS.md", "x" * (MAX_DOCUMENT_BYTES + 1))
            result = run_check(fixture)
            self.assertFalse(result["checked"])
            self.assertEqual(result["file"], "AGENTS.md")
            self.assertIn("larger than 5 MB", result["message"])


class TestUndocumented(unittest.TestCase):
    def test_missing_topic_is_informational_only(self):
        with FixtureRepo() as fixture:
            fixture.write("supabase/migrations/001.sql", "select 1;")
            fixture.write("AGENTS.md", "Be careful.")
            infos = kinds(run_check(fixture), "undocumented")
            self.assertTrue(infos)
            self.assertTrue(all(d["severity"] == "info" for d in infos))

    def test_documented_topic_is_not_reported(self):
        with FixtureRepo() as fixture:
            fixture.write("supabase/migrations/001.sql", "select 1;")
            fixture.write(
                "AGENTS.md",
                "Never edit applied migrations — they are generated and immutable.",
            )
            messages = " ".join(
                d["message"] for d in kinds(run_check(fixture), "undocumented")
            )
            self.assertNotIn("hand-edited", messages)

    def test_mention_inside_a_code_fence_does_not_count_as_documentation(self):
        with FixtureRepo() as fixture:
            fixture.write("supabase/migrations/001.sql", "select 1;")
            fixture.write(
                "AGENTS.md",
                "Setup:\n\n```bash\ncd migrations && ls generated\n```\n",
            )
            infos = kinds(run_check(fixture), "undocumented")
            self.assertTrue(
                any("hand-edited" in d["message"] for d in infos),
                "a mention inside a fence should not count as prose",
            )


class TestUndocumentedMeansNotMentioned(unittest.TestCase):
    """ "Be specific in pull requests." documented CI, because "ci" is in
    "specific"; kit's checklist of the exact CI commands did not."""

    CI = (
        "on: pull_request\njobs:\n  t:\n    steps:\n"
        "      - run: pnpm run lint\n      - run: pnpm run check\n"
    )

    def infos(self, text):
        with FixtureRepo() as fixture:
            fixture.write_json(
                "package.json", {"scripts": {"lint": "eslint .", "check": "tsc"}}
            )
            fixture.write("pnpm-lock.yaml", "")
            fixture.write(".github/workflows/ci.yml", self.CI)
            fixture.write("AGENTS.md", text)
            return [d["message"] for d in kinds(run_check(fixture), "undocumented")]

    def test_a_word_containing_ci_is_not_a_mention_of_ci(self):
        found = self.infos("# Notes\n\nBe specific in pull requests.\n")
        self.assertTrue(any("what CI runs" in m for m in found), found)

    def test_listing_the_ci_commands_documents_ci(self):
        found = self.infos(
            "## Pre-submission checklist\n\nAll of these must pass:\n\n"
            "```bash\npnpm run lint\npnpm run check\n```\n"
        )
        self.assertFalse(any("what CI runs" in m for m in found), found)


class TestPathsThatAreRightlyAbsent(unittest.TestCase):
    """A path a sentence calls ignored, generated, to be created or deleted
    is correctly absent from a checkout, and was reported as stale."""

    def stale(self, text, gitignore=""):
        with FixtureRepo(git=True) as fixture:
            fixture.write("src/index.ts", TS_SOURCE)
            fixture.write("config.example.json", "{}")
            if gitignore:
                fixture.write(".gitignore", gitignore)
            fixture.write("AGENTS.md", text)
            return [d["message"] for d in kinds(run_check(fixture), "stale")]

    def test_correct_sentences_about_absent_paths(self):
        for text, gitignore in (
            ("Write-ups live in the gitignored `.triage/` tree.", ".triage/\n"),
            ("Scratch notes go in `notes/scratch.md`.", "notes/\n"),
            ("Build output lands in `.next/`; never commit it.", ""),
            ("Use the virtualenv in `.venv/`.", ""),
            ("Copy `config.example.json` to `config.json` first.", ""),
            ("`src/legacy.ts` was deleted; do not recreate it.", ""),
            ("Add new pages as `src/pages/about.tsx`.", ""),
            ("Types are generated into `src/types.gen.ts`.", ""),
        ):
            self.assertEqual(self.stale(text, gitignore), [], text)

    def test_a_renamed_file_still_warns(self):
        found = self.stale("The entry point is `src/main.ts`.")
        self.assertEqual(len(found), 1)


class TestSeverityAccounting(unittest.TestCase):
    def test_counts_are_reported_per_severity(self):
        with FixtureRepo() as fixture:
            fixture.write_json(
                "package.json", {"name": "x", "scripts": {"test": "vitest"}}
            )
            fixture.write("pnpm-lock.yaml", "")
            fixture.write("src/index.ts", TS_SOURCE)
            fixture.write(
                "AGENTS.md",
                "Run `npm install`, then `npm run verify`. See `src/main.ts`.",
            )
            result = run_check(fixture)
            self.assertGreaterEqual(result["errors"], 2)
            self.assertGreaterEqual(result["warnings"], 1)

    def test_clean_file_reports_no_drift(self):
        with FixtureRepo() as fixture:
            fixture.write_json(
                "package.json", {"name": "x", "scripts": {"test": "vitest"}}
            )
            fixture.write("pnpm-lock.yaml", "")
            fixture.write(
                "AGENTS.md",
                "Install with `pnpm install`. Run tests with `pnpm run test`. "
                "CI runs the same. Never hand-edit generated files.",
            )
            result = run_check(fixture)
            self.assertEqual(result["errors"], 0)


if __name__ == "__main__":
    unittest.main()
