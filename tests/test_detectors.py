"""Tests for the detectors, against real repositories built on disk.

The recurring theme in these tests is **restraint**: a detector must find
nothing when there is nothing to find. Half of what follows asserts silence,
because the failure mode that would make this tool useless is not missing a
convention — it is confidently inventing one from four files.
"""

import os
import unittest

from agentsmith.detectors import (
    history,
    layout,
    packaging,
    run_all,
    style,
    testing,
    verification,
)
from agentsmith.drift import AGENT_FILES
from agentsmith.evidence import Confidence, dominant
from agentsmith.repo import INSTRUCTION_FILES, MAX_READ_BYTES, Repo
from agentsmith.targets import TARGETS

from .fixtures import PY_SOURCE, TS_SOURCE, TS_SOURCE_NO_SEMI, FixtureRepo, keys


class TestDominant(unittest.TestCase):
    """The gate that decides whether anything gets asserted at all."""

    def test_small_samples_produce_nothing(self):
        self.assertIsNone(dominant({"a": 3, "b": 1}))

    def test_split_populations_produce_nothing(self):
        """55/45 is not a convention. It is two conventions."""
        self.assertIsNone(dominant({"a": 55, "b": 45}))

    def test_clear_majority_is_reported(self):
        result = dominant({"a": 90, "b": 10})
        self.assertIsNotNone(result)
        self.assertEqual(result["value"], "a")
        self.assertEqual(result["confidence"], Confidence.STRONG)

    def test_moderate_majority_is_downgraded(self):
        result = dominant({"a": 75, "b": 25})
        self.assertEqual(result["confidence"], Confidence.LIKELY)

    def test_bare_majority_is_marked_weak(self):
        result = dominant({"a": 65, "b": 35})
        self.assertEqual(result["confidence"], Confidence.WEAK)

    def test_runners_up_are_retained(self):
        result = dominant({"a": 90, "b": 6, "c": 4})
        self.assertEqual(result["runners_up"][0][0], "b")


class TestPackaging(unittest.TestCase):
    def test_lockfile_determines_package_manager(self):
        with FixtureRepo() as fixture:
            fixture.write_json("package.json", {"name": "x"})
            fixture.write("pnpm-lock.yaml", "")
            found = keys(packaging.detect(fixture.repo()))
            self.assertIn("package-manager", found)
            self.assertIn("pnpm", found["package-manager"].rule)

    def test_two_lockfiles_is_reported_not_guessed(self):
        with FixtureRepo() as fixture:
            fixture.write_json("package.json", {"name": "x"})
            fixture.write("pnpm-lock.yaml", "")
            fixture.write("package-lock.json", "{}")
            found = keys(packaging.detect(fixture.repo()))
            self.assertIn("package-manager-conflict", found)
            self.assertNotIn("package-manager", found)

    def test_packagemanager_field_disagreeing_with_lockfile_is_flagged(self):
        with FixtureRepo() as fixture:
            fixture.write_json(
                "package.json", {"name": "x", "packageManager": "yarn@4.0.0"}
            )
            fixture.write("pnpm-lock.yaml", "")
            found = keys(packaging.detect(fixture.repo()))
            self.assertIn("disagrees", found["package-manager"].rule)

    def test_scripts_are_surfaced_with_the_right_runner(self):
        with FixtureRepo() as fixture:
            fixture.write_json(
                "package.json",
                {"name": "x", "scripts": {"test": "vitest", "build": "tsc"}},
            )
            fixture.write("pnpm-lock.yaml", "")
            found = keys(packaging.detect(fixture.repo()))
            self.assertIn("pnpm run test", found["scripts"].rule)

    def test_monorepo_warns_about_install_location(self):
        with FixtureRepo() as fixture:
            fixture.write_json(
                "package.json", {"name": "x", "workspaces": ["packages/*"]}
            )
            found = keys(packaging.detect(fixture.repo()))
            self.assertIn("workspaces", found)
            self.assertIn("root", found["workspaces"].rule)

    def test_non_javascript_repo_produces_nothing(self):
        with FixtureRepo() as fixture:
            fixture.write("README.md", "# hi")
            self.assertEqual(packaging.detect(fixture.repo()), [])

    def test_other_ecosystems_are_recognized(self):
        with FixtureRepo() as fixture:
            fixture.write("Cargo.toml", "[package]")
            found = keys(packaging.detect(fixture.repo()))
            self.assertIn("ecosystem-Cargo.toml", found)


class TestStackAndEcosystems(unittest.TestCase):
    def stack(self, package, workspace=False):
        with FixtureRepo() as fixture:
            fixture.write_json("package.json", package)
            if workspace:
                fixture.write("pnpm-workspace.yaml", "packages: ['packages/*']\n")
            found = keys(packaging.detect(fixture.repo())).get("stack")
            return found.rule if found else ""

    def test_development_dependencies_of_a_library_are_not_its_stack(self):
        """ky, an HTTP client, was "Built with Express and TypeScript"."""
        rule = self.stack(
            {
                "name": "ky",
                "exports": "./distribution/index.js",
                "devDependencies": {"express": "4", "typescript": "5", "vite": "6"},
                "scripts": {"build": "tsc"},
            }
        )
        self.assertEqual(rule, "Built with TypeScript.")

    def test_a_monorepo_root_is_not_an_application(self):
        rule = self.stack(
            {"private": True, "devDependencies": {"vite": "6", "typescript": "5"}},
            workspace=True,
        )
        self.assertEqual(rule, "Built with TypeScript.")

    def test_an_application_keeps_its_bundled_stack(self):
        rule = self.stack(
            {
                "private": True,
                "dependencies": {"react": "19"},
                "devDependencies": {"vite": "6", "tailwindcss": "4"},
            }
        )
        self.assertEqual(rule, "Built with React, Vite and Tailwind CSS.")

    def test_a_build_script_names_its_tool(self):
        rule = self.stack(
            {"devDependencies": {"vite": "6"}, "scripts": {"build": "vite build"}}
        )
        self.assertEqual(rule, "Built with Vite.")

    def ecosystem(self, files):
        with FixtureRepo() as fixture:
            for path, content in files.items():
                fixture.write(path, content)
            found = [
                f
                for f in packaging.detect(fixture.repo())
                if f.key.startswith("ecosystem-")
            ]
            return found[0].rule

    def test_ruby_commands_follow_the_test_tool(self):
        """rack tests with Minitest through rake and was told `bundle exec rspec`."""
        rule = self.ecosystem(
            {
                "Gemfile": "source 'https://rubygems.org'\ngemspec\n",
                "rack.gemspec": "s.add_development_dependency 'minitest'\n",
                "Rakefile": "task default: :test\n",
                "config/external.yaml": "- rspec\n",
            }
        )
        self.assertIn("`bundle exec rake`", rule)
        self.assertNotIn("rspec", rule)
        rule = self.ecosystem({"Gemfile": "gem 'rspec'\n"})
        self.assertIn("`bundle exec rspec`", rule)
        self.assertEqual(
            self.ecosystem({"Gemfile": "gem 'rails'\n"}),
            "Ruby project (`Gemfile` present). Standard commands: `bundle install`.",
        )

    def test_dart_and_gradle_commands_follow_the_project(self):
        self.assertIn("`dart test`", self.ecosystem({"pubspec.yaml": "name: x\n"}))
        self.assertIn(
            "`flutter test`",
            self.ecosystem(
                {"pubspec.yaml": "dependencies:\n  flutter:\n    sdk: flutter\n"}
            ),
        )
        self.assertIn("`gradle build`", self.ecosystem({"build.gradle": ""}))
        self.assertIn(
            "`./gradlew build`", self.ecosystem({"build.gradle": "", "gradlew": ""})
        )


class TestTesting(unittest.TestCase):
    def test_framework_from_config_file(self):
        with FixtureRepo() as fixture:
            fixture.write("vitest.config.ts", "export default {}")
            fixture.write_many(
                ["src/a.test.ts", "src/b.test.ts", "src/c.test.ts"], TS_SOURCE
            )
            found = keys(testing.detect(fixture.repo()))
            self.assertIn("vitest", found["test-framework"].rule)

    def test_location_and_naming_are_derived_from_the_corpus(self):
        with FixtureRepo() as fixture:
            fixture.write_many(["tests/test_%s.py" % n for n in "abcdefgh"], PY_SOURCE)
            found = keys(testing.detect(fixture.repo()))
            self.assertIn("top-level `tests/`", found["test-location"].rule)
            self.assertIn("`test_<name>.py`", found["test-naming"].rule)

    def test_colocated_tests_are_recognized(self):
        with FixtureRepo() as fixture:
            fixture.write_many(["src/%s.test.ts" % n for n in "abcdefgh"], TS_SOURCE)
            found = keys(testing.detect(fixture.repo()))
            self.assertIn("co-located", found["test-location"].rule)

    def test_one_python_file_does_not_name_the_runner(self):
        """A Node project with one Python helper test is not a unittest project."""
        node_test = "import test from 'node:test';\ntest('x', () => {});\n"
        with FixtureRepo() as fixture:
            fixture.write_many(
                ["lib/tests/t%d.test.mjs" % i for i in range(12)], node_test
            )
            fixture.write("tools/test_helper.py", "import unittest\n")
            rule = keys(testing.detect(fixture.repo()))["test-framework"].rule
            self.assertIn("node --test", rule)
            self.assertNotIn("unittest", rule)

    def test_a_single_import_is_not_a_convention(self):
        with FixtureRepo() as fixture:
            fixture.write("tests/test_only.py", "import unittest\n")
            fixture.write_many(
                ["tests/test_%d.py" % i for i in range(3)],
                "def test_x():\n    assert True\n",
            )
            self.assertNotIn("test-framework", keys(testing.detect(fixture.repo())))

    def test_pytest_configured_in_pyproject_or_conftest(self):
        with FixtureRepo() as fixture:
            fixture.write(
                "pyproject.toml", "[tool.pytest.ini_options]\naddopts = '-q'\n"
            )
            fixture.write_many(
                ["tests/test_%d.py" % i for i in range(3)],
                "def test_x():\n    assert True\n",
            )
            self.assertIn(
                "pytest", keys(testing.detect(fixture.repo()))["test-framework"].rule
            )
        with FixtureRepo() as fixture:
            fixture.write("tests/conftest.py", "")
            fixture.write_many(
                ["tests/test_%d.py" % i for i in range(3)],
                "def test_x():\n    assert True\n",
            )
            self.assertIn(
                "pytest", keys(testing.detect(fixture.repo()))["test-framework"].rule
            )

    def test_four_test_files_are_not_a_convention(self):
        """README: "Below 8 observations, nothing is asserted." Four test
        files produced three unqualified rules."""
        with FixtureRepo() as fixture:
            fixture.write_many(
                ["tests/test_%s.py" % n for n in "abcd"], "import unittest\n"
            )
            found = keys(testing.detect(fixture.repo()))
            for key in ("test-framework", "test-location", "test-naming"):
                self.assertNotIn(key, found)
            fixture.write_many(
                ["tests/test_%s.py" % n for n in "efgh"], "import unittest\n"
            )
            found = keys(testing.detect(fixture.repo()))
            for key in ("test-framework", "test-location", "test-naming"):
                self.assertIn(key, found)

    def test_every_sampled_rule_uses_the_one_minimum(self):
        import inspect

        from agentsmith.detectors import history, layout, testing

        for module in (history, layout, testing):
            self.assertNotIn("min_sample=", inspect.getsource(module), module)

    def test_tests_deep_in_a_package_are_in_nested_test_directories(self):
        """typescript-sdk: all 309 tests are under `test/`, and the rule said
        "co-located beside the file under test (72%)"."""
        with FixtureRepo() as fixture:
            fixture.write_many(
                ["packages/client/test/client/t%d.test.ts" % i for i in range(10)],
                TS_SOURCE,
            )
            fixture.write_many(
                ["packages/server/src/m%d.ts" % i for i in range(10)], TS_SOURCE
            )
            rule = keys(testing.detect(fixture.repo()))["test-location"].rule
            self.assertEqual(rule, "Tests live in nested `test/` directories.")

    def test_fixtures_under_a_test_directory_are_not_tests(self):
        """kit: 159 tests were counted as 2,582 because every fixture app
        under `test/apps/` was a "test file"."""
        with FixtureRepo() as fixture:
            fixture.write_many(
                ["packages/kit/src/m%d.spec.js" % i for i in range(9)], TS_SOURCE
            )
            fixture.write_many(
                [
                    "packages/kit/test/apps/basics/src/routes/r%d/+page.js" % i
                    for i in range(60)
                ],
                TS_SOURCE,
            )
            found = keys(testing.detect(fixture.repo()))
            location = found["test-location"]
            self.assertIn("co-located", location.rule)
            self.assertEqual(location.evidence[0].total, 9)

    def test_tests_without_test_names_are_still_found_in_test_directories(self):
        """mocha's `test/*.js` files carry no `.test.` in their names."""
        with FixtureRepo() as fixture:
            fixture.write_many(["src/m%d.js" % i for i in range(12)], TS_SOURCE)
            fixture.write_many(["test/m%d.js" % i for i in range(9)], TS_SOURCE)
            found = keys(testing.detect(fixture.repo()))
            self.assertNotIn("tests-absent", found)
            self.assertIn("top-level `test/`", found["test-location"].rule)

    def test_rust_inline_tests_are_a_test_suite(self):
        inline = "pub fn f() -> u8 { 1 }\n\n#[cfg(test)]\nmod tests {\n    #[test]\n    fn t() {}\n}\n"
        with FixtureRepo() as fixture:
            fixture.write("Cargo.toml", "[package]\nname = 'x'\n")
            fixture.write_many(["src/m%d.rs" % i for i in range(3)], inline)
            fixture.write_many(
                ["src/plain%d.rs" % i for i in range(9)], "pub fn g() {}\n"
            )
            found = keys(testing.detect(fixture.repo()))
            self.assertNotIn("tests-absent", found)
            self.assertNotIn("test-rust-inline", found)  # 3 files: below 8
            fixture.write_many(["src/n%d.rs" % i for i in range(6)], inline)
            found = keys(testing.detect(fixture.repo()))
            self.assertIn("#[cfg(test)]", found["test-rust-inline"].rule)

    def test_absent_suite_is_reported_only_for_code_repos(self):
        with FixtureRepo() as fixture:
            fixture.write_many(["src/%d.ts" % i for i in range(12)], TS_SOURCE)
            found = keys(testing.detect(fixture.repo()))
            self.assertIn("tests-absent", found)

    def test_docs_only_repo_is_not_scolded_for_missing_tests(self):
        with FixtureRepo() as fixture:
            fixture.write_many(["docs/%d.md" % i for i in range(12)], "# doc")
            self.assertEqual(testing.detect(fixture.repo()), [])


class TestStyle(unittest.TestCase):
    def test_semicolon_and_quote_conventions_from_source(self):
        with FixtureRepo() as fixture:
            fixture.write_many(["src/%d.ts" % i for i in range(12)], TS_SOURCE)
            found = keys(style.detect(fixture.repo()))
            self.assertIn("end with semicolons", found["js-semicolons"].rule)
            self.assertIn("single quotes", found["js-quotes"].rule)

    def test_jsx_attributes_do_not_decide_the_string_style(self):
        tsx = (
            "import { Button } from './button';\n\n"
            "export function Panel() {\n"
            '  return <div className="a" id="b"><Button kind="c" label="d" /></div>;\n'
            "}\n"
            "const title = 'Panel';\nconst other = 'More';\nconst last = 'End';\n"
        )
        with FixtureRepo() as fixture:
            fixture.write_many(["src/P%d.tsx" % i for i in range(10)], tsx)
            rule = keys(style.detect(fixture.repo()))["js-quotes"].rule
            self.assertEqual(rule, "String literals use single quotes.")

    def test_semicolon_free_codebase_is_detected(self):
        with FixtureRepo() as fixture:
            fixture.write_many(["src/%d.ts" % i for i in range(12)], TS_SOURCE_NO_SEMI)
            found = keys(style.detect(fixture.repo()))
            self.assertIn("omit semicolons", found["js-semicolons"].rule)

    def test_prettier_config_conflicting_with_code_is_reported(self):
        """The most useful thing this detector can find."""
        with FixtureRepo() as fixture:
            fixture.write_many(["src/%d.ts" % i for i in range(12)], TS_SOURCE_NO_SEMI)
            fixture.write_json(".prettierrc", {"semi": True})
            found = keys(style.detect(fixture.repo()))
            self.assertIn("does not match", found["prettier"].rule)

    def test_prettier_conflicts_read_as_sentences(self):
        """It printed "config says end with semicolons, code uses omit
        semicolons in 100% of files"."""
        with FixtureRepo() as fixture:
            fixture.write_many(["src/%d.ts" % i for i in range(12)], TS_SOURCE_NO_SEMI)
            fixture.write_json(".prettierrc", {"semi": True, "singleQuote": False})
            rule = keys(style.detect(fixture.repo()))["prettier"].rule
            self.assertIn(
                "the config asks for double quotes, but 100% of files use single "
                "quotes; the config asks for semicolons, but 100% of files omit them.",
                rule,
            )

    def test_prettier_agreeing_with_code_is_stated_plainly(self):
        with FixtureRepo() as fixture:
            fixture.write_many(["src/%d.ts" % i for i in range(12)], TS_SOURCE)
            fixture.write_json(".prettierrc", {"semi": True, "singleQuote": True})
            found = keys(style.detect(fixture.repo()))
            self.assertIn("owns formatting", found["prettier"].rule)

    NESTED_TSX = """\
import { useState } from 'react';

export function Panel({ items }: { items: string[] }) {
  const [open, setOpen] = useState(false);
  return (
    <section>
      <ul>
        {items.map((item) => (
          <li key={item}>
            <button
              onClick={() => {
                setOpen(!open);
              }}
            >
              {item}
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

const css = `
        .panel { color: red; }
`;

/**
 * A comment whose lines start with one space.
 */
"""

    def test_nested_two_space_code_is_two_spaces_without_a_share(self):
        """Counting absolute widths called this file "8 spaces"."""
        with FixtureRepo() as fixture:
            fixture.write_many(
                ["src/Panel%d.tsx" % i for i in range(10)], self.NESTED_TSX
            )
            indent = keys(style.detect(fixture.repo()))["js-indent"]
            self.assertEqual(indent.rule, "Indentation is 2 spaces.")
            self.assertEqual(indent.confidence, Confidence.STRONG)

    def test_four_space_and_tab_files_are_recognised(self):
        four = "\n".join(
            "    " * depth + "const x%d = 1;" % depth for depth in (0, 1, 2, 1, 2, 3, 0)
        )
        tabbed = "\n".join("\t" * d + "const y = 1;" for d in (0, 1, 2, 1, 1, 0))
        for source, expected in ((four, "4 spaces"), (tabbed, "tabs")):
            with FixtureRepo() as fixture:
                fixture.write_many(["src/f%d.ts" % i for i in range(10)], source)
                rule = keys(style.detect(fixture.repo()))["js-indent"].rule
                self.assertEqual(rule, "Indentation is %s." % expected)

    def test_python_conventions(self):
        with FixtureRepo() as fixture:
            fixture.write_many(["pkg/%d.py" % i for i in range(12)], PY_SOURCE)
            found = keys(style.detect(fixture.repo()))
            self.assertIn("py-type-hints", found)
            self.assertIn("py-docstrings", found)

    def test_tiny_repo_produces_no_style_rules(self):
        with FixtureRepo() as fixture:
            fixture.write_many(["src/a.ts", "src/b.ts"], TS_SOURCE)
            found = keys(style.detect(fixture.repo()))
            self.assertNotIn("js-quotes", found)

    def test_editorconfig_is_authoritative(self):
        with FixtureRepo() as fixture:
            fixture.write(".editorconfig", "[*]\nindent_style = tab\nindent_size = 4\n")
            found = keys(style.detect(fixture.repo()))
            self.assertIn("indent_style = tab", found["editorconfig"].rule)


class TestHistory(unittest.TestCase):
    def test_conventional_commits_detected_with_types_and_scopes(self):
        with FixtureRepo(git=True) as fixture:
            for i in range(14):
                fixture.commit("feat(api): add endpoint %d" % i)
            for i in range(4):
                fixture.commit("fix(ui): correct alignment %d" % i)
            found = keys(history.detect(fixture.repo()))
            self.assertIn("commit-convention", found)
            self.assertIn("Conventional Commits", found["commit-convention"].rule)
            self.assertIn("`api`", found["commit-convention"].rule)

    def test_ticket_prefixed_commits_detected(self):
        with FixtureRepo(git=True) as fixture:
            for i in range(16):
                fixture.commit("PROJ-%d: do the thing" % i)
            found = keys(history.detect(fixture.repo()))
            self.assertIn("issue key", found["commit-convention"].rule)

    def test_inconsistent_history_produces_no_convention(self):
        with FixtureRepo(git=True) as fixture:
            for i in range(16):
                fixture.commit("random change number %d here" % i)
            found = keys(history.detect(fixture.repo()))
            self.assertNotIn("commit-convention", found)

    def test_imperative_mood_detected(self):
        with FixtureRepo(git=True) as fixture:
            for i in range(16):
                fixture.commit("Add support for feature %d" % i)
            found = keys(history.detect(fixture.repo()))
            self.assertIn("imperative", found["commit-subject-style"].rule)

    def test_past_tense_detected(self):
        with FixtureRepo(git=True) as fixture:
            for i in range(16):
                fixture.commit("Added support for feature %d" % i)
            found = keys(history.detect(fixture.repo()))
            self.assertIn("past tense", found["commit-subject-style"].rule)

    def test_third_person_subjects_count_against_the_imperative(self):
        """commerce: Update 31, Fixes 22, Adds 21, Fix 16, Add 8 was
        "imperative, strong, 64 of 66"."""
        with FixtureRepo(git=True) as fixture:
            for i in range(15):
                fixture.commit("Add support for feature %d" % i)
                fixture.commit("Adds support for widget %d" % i)
            self.assertNotIn(
                "commit-subject-style", keys(history.detect(fixture.repo()))
            )

    def test_bot_commits_do_not_count(self):
        """flask: 34 of the 62 "imperative" subjects were Dependabot's."""
        with FixtureRepo(git=True) as fixture:
            for i in range(30):
                fixture.commit("Bump dependency %d" % i, author="dependabot[bot]")
            for i in range(16):
                fixture.commit("updated the docs for page %d" % i)
            found = keys(history.detect(fixture.repo()))["commit-subject-style"]
            self.assertIn("past tense", found.rule)
            self.assertEqual(found.evidence[0].total, 16)
            for sample in found.evidence[0].samples:
                self.assertTrue(sample.startswith("updated"), sample)

    def test_unclassified_subjects_count_in_the_total(self):
        with FixtureRepo(git=True) as fixture:
            for i in range(8):
                fixture.commit("Add support for feature %d" % i)
            for i in range(10):
                fixture.commit("WIP %d" % i)
            self.assertNotIn(
                "commit-subject-style", keys(history.detect(fixture.repo()))
            )

    def test_non_git_directory_produces_nothing(self):
        with FixtureRepo() as fixture:
            fixture.write("README.md", "# hi")
            self.assertEqual(history.detect(fixture.repo()), [])

    def test_shallow_history_produces_nothing(self):
        with FixtureRepo(git=True) as fixture:
            fixture.commit("first")
            self.assertEqual(history.detect(fixture.repo()), [])

    def test_hot_paths_surface_frequently_changed_files(self):
        with FixtureRepo(git=True) as fixture:
            for i in range(25):
                fixture.commit("change %d" % i, touch="src/hot.ts")
            for i in range(25):
                fixture.commit("other %d" % i, touch="src/other-%d.ts" % i)
            found = keys(history.detect(fixture.repo()))
            if "hot-paths" in found:
                self.assertIn("src/hot.ts", found["hot-paths"].rule)


class TestLayout(unittest.TestCase):
    def test_naming_convention_per_directory(self):
        with FixtureRepo() as fixture:
            fixture.write_many(
                [
                    "src/components/ButtonPrimary.tsx",
                    "src/components/CardHeader.tsx",
                    "src/components/ModalDialog.tsx",
                    "src/components/NavBar.tsx",
                    "src/components/SidePanel.tsx",
                    "src/components/UserAvatar.tsx",
                    "src/components/FormField.tsx",
                    "src/components/TabStrip.tsx",
                ],
                TS_SOURCE,
            )
            found = keys(layout.detect(fixture.repo()))
            naming = [f for k, f in found.items() if k.startswith("naming-")]
            self.assertTrue(naming)
            self.assertIn("PascalCase", naming[0].rule)

    def test_root_naming_says_root(self):
        with FixtureRepo() as fixture:
            fixture.write_many(
                ["%s_%s.go" % (a, b) for a in "abcd" for b in ("x", "y")], ""
            )
            naming = [
                f.rule
                for k, f in keys(layout.detect(fixture.repo())).items()
                if k.startswith("naming-")
            ]
            self.assertEqual(
                naming, ["Files at the repository root are named in snake_case."]
            )

    def test_top_level_counts_include_every_project_file(self):
        """Snapshots, `.d.ts` files and lockfiles were left out of the count."""
        with FixtureRepo() as fixture:
            fixture.write_many(["web/src/m%d.ts" % i for i in range(3)], TS_SOURCE)
            fixture.write("web/types.d.ts", "")
            fixture.write("web/pnpm-lock.yaml", "")
            fixture.write("api/main.py", PY_SOURCE)
            rule = keys(layout.detect(fixture.repo()))["top-level-layout"].rule
            self.assertIn("`web/` — 5 files", rule)

    def test_boundaries_include_migrations_and_lockfiles(self):
        with FixtureRepo() as fixture:
            fixture.write("supabase/migrations/001_init.sql", "select 1;")
            fixture.write("package-lock.json", "{}")
            found = keys(layout.detect(fixture.repo()))
            self.assertIn("boundaries", found)
            self.assertIn("migrations", found["boundaries"].rule)
            self.assertIn("package-lock.json", found["boundaries"].rule)

    def boundaries(self, fixture):
        found = keys(layout.detect(fixture.repo())).get("boundaries")
        return found.rule if found else ""

    def test_a_directory_named_migrations_must_hold_migrations(self):
        """typescript-sdk's codemod sources and a migration guide were both
        declared applied, immutable migrations."""
        with FixtureRepo() as fixture:
            fixture.write("packages/codemod/src/migrations/v1-to-v2/importMap.ts", "x")
            fixture.write("docs/migrations/v1.md", "# Moving to v1")
            self.assertNotIn("migrations", self.boundaries(fixture))
            fixture.write("db/migrations/20240101_init.sql", "create table t ();")
            fixture.write("app/migrations/0001_initial.py", "")
            rule = self.boundaries(fixture)
            self.assertIn("`db/migrations/`", rule)
            self.assertIn("`app/migrations/`", rule)
            self.assertNotIn("codemod", rule)

    def test_framework_migration_messages_are_reachable(self):
        with FixtureRepo() as fixture:
            fixture.write("prisma/migrations/20240101_init/migration.sql", "")
            fixture.write("supabase/migrations/0001_init.sql", "")
            rule = self.boundaries(fixture)
            self.assertIn(
                "`prisma/migrations/` — Applied migrations are immutable — change the schema",
                rule,
            )
            self.assertIn(
                "`supabase/migrations/` — Applied migrations are immutable — add a new migration",
                rule,
            )

    def test_gitattributes_lists_only_what_it_marks_generated(self):
        with FixtureRepo() as fixture:
            fixture.write(
                ".gitattributes",
                "# linguist-generated files are listed below\n"
                "*.snap linguist-generated=false\n"
                "src/schema.ts linguist-generated=true\n"
                "docs/** -linguist-generated\n"
                "api/*.pb.go !linguist-generated\n"
                "gen/** linguist-generated\n"
                "uv.lock linguist-generated\n",
            )
            fixture.write("uv.lock", "")
            rule = self.boundaries(fixture)
            self.assertIn("`src/schema.ts` — marked linguist-generated", rule)
            self.assertIn("`gen/**` — marked linguist-generated", rule)
            for absent in ("`#`", "*.snap", "docs/**", "api/*.pb.go"):
                self.assertNotIn(absent, rule)
            self.assertEqual(rule.count("uv.lock"), 1)

    def test_committed_vendored_and_build_directories_are_listed(self):
        """README: "Do not edit: ... vendored code". A tracked `vendor/` was
        dropped from the listing before boundaries were looked for."""
        with FixtureRepo(git=True) as fixture:
            fixture.write("vendor/lib/x.js", "x")
            fixture.write("dist/index.js", "x")
            fixture.write("build/package.sh", "#!/bin/sh")
            fixture.write("src/a.ts", TS_SOURCE)
            fixture.commit("Add sources")
            rule = self.boundaries(fixture)
            self.assertIn("`vendor/` — Vendored third-party code", rule)
            self.assertIn("`dist/` — Build output", rule)
            self.assertNotIn("build/", rule)

    def test_ignored_build_output_is_not_listed(self):
        with FixtureRepo(git=True) as fixture:
            fixture.write(".gitignore", "dist/\n")
            fixture.write("dist/index.js", "x")
            fixture.write("src/a.ts", TS_SOURCE)
            fixture.commit("Add sources")
            self.assertNotIn("dist/", self.boundaries(fixture))

    def test_alias_imports_detected_from_tsconfig(self):
        with FixtureRepo() as fixture:
            fixture.write_json(
                "tsconfig.json",
                {"compilerOptions": {"paths": {"@/*": ["./src/*"]}}},
            )
            fixture.write_many(["src/%d.ts" % i for i in range(10)], TS_SOURCE)
            found = keys(layout.detect(fixture.repo()))
            self.assertIn("import-style", found)
            self.assertIn("@/*", found["import-style"].rule)

    def test_a_paths_table_alone_does_not_make_aliases_the_convention(self):
        """vuejs/core: "use path aliases", certain, with 0 of 150 files."""
        source = "import { a } from '../../shared/a';\nexport const b = a;\n"
        with FixtureRepo() as fixture:
            fixture.write_json(
                "tsconfig.json",
                {
                    "compilerOptions": {
                        "paths": {"@vue/*": ["packages/*/src"], "vue": ["x"]}
                    }
                },
            )
            fixture.write_many(
                ["packages/x/src/deep/m%d.ts" % i for i in range(20)], source
            )
            found = keys(layout.detect(fixture.repo()))
            self.assertNotIn("import-style", found)
            self.assertEqual(
                found["import-paths"].rule,
                "`tsconfig.json` maps import paths in `compilerOptions.paths`: "
                "`@vue/*`, `vue`.",
            )

    def test_aliases_used_by_a_minority_are_not_the_convention(self):
        with FixtureRepo() as fixture:
            fixture.write_json(
                "tsconfig.json", {"compilerOptions": {"paths": {"@/*": ["./src/*"]}}}
            )
            fixture.write_many(
                ["src/a/b/r%d.ts" % i for i in range(7)], "import x from '../../x';\n"
            )
            fixture.write_many(["src/c%d.ts" % i for i in range(3)], TS_SOURCE)
            self.assertNotIn("import-style", keys(layout.detect(fixture.repo())))

    def test_mixed_naming_produces_no_rule(self):
        with FixtureRepo() as fixture:
            fixture.write_many(
                [
                    "src/x/AlphaBeta.ts",
                    "src/x/gamma-delta.ts",
                    "src/x/epsilon_zeta.ts",
                    "src/x/EtaTheta.ts",
                    "src/x/iota-kappa.ts",
                    "src/x/lambda_mu.ts",
                ],
                TS_SOURCE,
            )
            found = keys(layout.detect(fixture.repo()))
            self.assertFalse([k for k in found if k.startswith("naming-")])


class TestVerification(unittest.TestCase):
    def test_ci_commands_extracted_and_noise_dropped(self):
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/ci.yml",
                "on: [push, pull_request]\n"
                "jobs:\n"
                "  test:\n"
                "    steps:\n"
                "      - uses: actions/checkout@v4\n"
                "      - run: actions/checkout@v4 cache\n"
                "      - run: pnpm install\n"
                "      - run: pnpm run test\n"
                "      - run: pnpm run typecheck\n",
            )
            found = keys(verification.detect(fixture.repo()))
            rule = found["ci-commands"].rule
            self.assertIn("pnpm run typecheck", rule)
            self.assertNotIn("checkout", rule)

    def test_python_matrix_is_ordered_numerically(self):
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/ci.yml",
                "on: pull_request\njobs:\n  t:\n    strategy:\n"
                '      matrix:\n        python-version: ["3.9", "3.10", "3.13"]\n'
                "    steps:\n      - run: python -m pytest\n",
            )
            found = keys(verification.detect(fixture.repo()))
            rule = found["ci-commands"].rule
            self.assertIn("3.9, 3.10, 3.13", rule)

    def test_one_version_is_not_a_matrix(self):
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/ci.yml",
                workflow("pull_request", "npm test", matrix=[("node-version", ["20"])]),
            )
            rule = keys(verification.detect(fixture.repo()))["ci-commands"].rule
            self.assertIn("CI runs on node 20 — do not use syntax", rule)
            self.assertNotIn("matrix", rule)

    def test_a_trailing_slash_does_not_make_a_second_command(self):
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/ci.yml",
                workflow(
                    "pull_request",
                    "PATH=$HOME/go/bin/:$PATH go test ./...",
                    "PATH=$HOME/go/bin:$PATH go test ./...",
                ),
            )
            rule = keys(verification.detect(fixture.repo()))["ci-commands"].rule
            self.assertEqual(rule.count("go test"), 1)

    def test_hooks_detected(self):
        with FixtureRepo() as fixture:
            fixture.write(".husky/pre-commit", "npx lint-staged\n")
            found = keys(verification.detect(fixture.repo()))
            self.assertIn("hooks", found)

    def test_no_ci_produces_nothing(self):
        with FixtureRepo() as fixture:
            fixture.write("README.md", "# hi")
            self.assertEqual(verification.detect(fixture.repo()), [])


def workflow(on, *steps, matrix=None, job_extra=""):
    """A minimal workflow file: one job, the given `run:` lines as steps."""
    lines = ["on: %s" % on, "jobs:", "  check:", "    runs-on: ubuntu-latest"]
    if job_extra:
        lines.append(job_extra)
    if matrix:
        lines += ["    strategy:", "      matrix:"]
        lines += ["        %s: [%s]" % (key, ", ".join(vals)) for key, vals in matrix]
    lines += ["    steps:", "      - uses: actions/checkout@v4"]
    for step in steps:
        if "\n" in step:
            lines.append("      - run: |")
            lines += ["          " + line for line in step.splitlines()]
        else:
            lines.append("      - run: %s" % step)
    return "\n".join(lines) + "\n"


class TestVerificationGates(unittest.TestCase):
    """Only CI that runs on a change may be described as what a change must pass."""

    def rule(self, fixture):
        return keys(verification.detect(fixture.repo())).get("ci-commands")

    def test_scheduled_workflow_is_not_a_gate(self):
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/nightly.yml",
                workflow("\n  schedule:\n    - cron: '0 3 * * *'", "npm run refresh"),
            )
            found = keys(verification.detect(fixture.repo()))
            self.assertNotIn("ci-commands", found)
            self.assertIn("ci-not-gating", found)
            self.assertIn("No GitHub Actions workflow", found["ci-not-gating"].rule)

    def test_manual_release_workflow_is_not_a_gate(self):
        """A TestFlight upload button is automation, not a check on changes."""
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/release.yml",
                workflow("workflow_dispatch", "npm run verify"),
            )
            self.assertIsNone(self.rule(fixture))

    def test_tag_only_push_is_not_a_gate(self):
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/release.yml",
                workflow("\n  push:\n    tags: ['v*']", "python -m build"),
            )
            self.assertIsNone(self.rule(fixture))

    def test_gate_commands_ignore_other_workflows(self):
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/ci.yml",
                workflow("[push, pull_request]", "npm test"),
            )
            fixture.write(
                ".github/workflows/nightly.yml",
                workflow("\n  schedule:\n    - cron: '0 3 * * *'", "npm run scrape"),
            )
            rule = self.rule(fixture).rule
            self.assertIn("npm test", rule)
            self.assertNotIn("scrape", rule)

    def test_multi_line_run_blocks_are_read(self):
        """A lint step written as `run: |` used to be invisible."""
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/ci.yml",
                workflow("pull_request", "npm run lint\nnpm test"),
            )
            rule = self.rule(fixture).rule
            self.assertIn("`npm run lint`", rule)
            self.assertIn("`npm test`", rule)

    def test_shell_programs_are_pointed_at_not_reproduced(self):
        """Splitting a script with a background server and a loop into
        "commands" would list `next start &` as a check."""
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/ci.yml",
                workflow(
                    "pull_request",
                    "npm run build",
                    "npx next start &\nfor i in 1 2 3; do curl -sf localhost:3000 && break; done\nnpx playwright test",
                ),
            )
            rule = self.rule(fixture).rule
            self.assertIn("npm run build", rule)
            self.assertNotIn("next start", rule)
            self.assertNotIn("playwright test", rule)
            self.assertIn("read `.github/workflows/ci.yml`", rule)


class TestReusableWorkflows(unittest.TestCase):
    """vuejs/core's tests run in `test.yml` (`on: workflow_call`), called from
    `ci.yml`. Judged by its own trigger, `test.yml` was ignored, and the
    listed "gate" was the autofix bot and a preview release."""

    CALLER = (
        "on:\n  pull_request:\njobs:\n  test:\n    uses: ./.github/workflows/test.yml\n"
    )

    def rule(self, fixture):
        return keys(verification.detect(fixture.repo()))["ci-commands"]

    def test_a_called_workflow_is_part_of_the_gate(self):
        with FixtureRepo() as fixture:
            fixture.write(".github/workflows/ci.yml", self.CALLER)
            fixture.write(
                ".github/workflows/test.yml",
                workflow("workflow_call", "pnpm install", "pnpm run test-unit"),
            )
            found = self.rule(fixture)
            self.assertIn("`pnpm run test-unit`", found.rule)
            self.assertIn("`pnpm install`", found.rule.split("Before the checks")[1])
            details = " ".join(e.detail for e in found.evidence)
            self.assertIn("1 reusable workflow(s) they call", details)
            self.assertNotIn("ignored", details)

    def test_the_repository_relative_form_is_followed_too(self):
        """python-sdk's main.yml calls `$/.github/workflows/shared.yml`."""
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/main.yml",
                self.CALLER.replace(
                    "./.github/workflows/test.yml", "$/.github/workflows/shared.yml"
                ),
            )
            fixture.write(
                ".github/workflows/shared.yml",
                workflow("workflow_call", "uv run --frozen pytest"),
            )
            self.assertIn("`uv run --frozen pytest`", self.rule(fixture).rule)

    def test_a_workflow_called_only_by_a_tag_release_is_not_a_gate(self):
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/release.yml",
                "on:\n  push:\n    tags: ['v*']\njobs:\n  test:\n"
                "    uses: ./.github/workflows/test.yml\n",
            )
            fixture.write(
                ".github/workflows/test.yml",
                workflow("workflow_call", "npm test"),
            )
            self.assertNotIn("ci-commands", keys(verification.detect(fixture.repo())))

    def test_literal_inputs_are_substituted_and_others_pointed_at(self):
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/ci.yml",
                "on: pull_request\njobs:\n  test:\n"
                "    uses: ./.github/workflows/test.yml\n"
                "    with:\n      suite: unit\n      token: ${{ secrets.T }}\n",
            )
            fixture.write(
                ".github/workflows/test.yml",
                "on:\n  workflow_call:\n    inputs:\n      suite:\n"
                "        type: string\n      shard:\n        default: '1'\n"
                "      token:\n        type: string\n"
                "jobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n"
                "      - run: npm run test:${{ inputs.suite }} -- --shard=${{ inputs.shard }}\n"
                "      - name: Upload\n"
                "        run: npm run report -- ${{ inputs.token }}\n",
            )
            rule = self.rule(fixture).rule
            self.assertIn("`npm run test:unit -- --shard=1`", rule)
            self.assertNotIn("${{", rule)
            self.assertIn("read `.github/workflows/test.yml`", rule)

    def test_a_call_cycle_terminates(self):
        with FixtureRepo() as fixture:
            fixture.write(".github/workflows/ci.yml", self.CALLER)
            fixture.write(
                ".github/workflows/test.yml",
                "on: workflow_call\njobs:\n  again:\n"
                "    uses: ./.github/workflows/more.yml\n"
                "  t:\n    steps:\n      - run: npm test\n",
            )
            fixture.write(
                ".github/workflows/more.yml",
                "on: workflow_call\njobs:\n  back:\n"
                "    uses: ./.github/workflows/test.yml\n"
                "  m:\n    steps:\n      - run: npm run lint\n",
            )
            rule = self.rule(fixture).rule
            self.assertIn("`npm test`", rule)
            self.assertIn("`npm run lint`", rule)

    def test_steps_in_a_parallel_group_are_read(self):
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/ci.yml",
                "on: pull_request\njobs:\n  lint:\n    steps:\n"
                "      - run: pnpm install\n"
                "      - parallel:\n"
                "          - name: Run eslint\n            run: pnpm run lint\n"
                "          - name: Run prettier\n            run: pnpm run format-check\n"
                "      - run: pnpm run check\n",
            )
            rule = self.rule(fixture).rule
            for command in ("pnpm run lint", "pnpm run format-check", "pnpm run check"):
                self.assertIn("`%s`" % command, rule)

    def test_another_repositorys_workflow_is_named_not_guessed(self):
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/ci.yml",
                "on: pull_request\njobs:\n  shared:\n"
                "    uses: org/ci/.github/workflows/node.yml@v2\n"
                "  t:\n    steps:\n      - run: npm test\n",
            )
            rule = self.rule(fixture).rule
            self.assertIn("`org/ci/.github/workflows/node.yml@v2` from another", rule)


class TestNonCheckJobs(unittest.TestCase):
    """Only commands a contributor must make pass before merging are checks.
    Release uploads, deploys, autofix bots and post-merge workflows were all
    listed as "work is not done until they pass locally"."""

    PR_CI = workflow("pull_request", "pnpm install", "pnpm test")

    def rule(self, fixture):
        return keys(verification.detect(fixture.repo()))["ci-commands"]

    def test_a_publish_workflow_after_merge_is_not_a_check(self):
        """vite: publish.yml runs on push to main, and its npm upgrade was
        listed as the setup for every check."""
        with FixtureRepo() as fixture:
            fixture.write(".github/workflows/ci.yml", self.PR_CI)
            fixture.write(
                ".github/workflows/publish.yml",
                workflow(
                    "\n  push:\n    branches: [main, 'v[0-9]*']",
                    "pnpm run build",
                    'npm i -g npm@^11.5.2 && pnpm run ci-publish "$TAG"',
                ),
            )
            found = self.rule(fixture)
            self.assertIn("`pnpm test`", found.rule)
            self.assertNotIn("pnpm run build", found.rule)
            self.assertNotIn("npm i -g", found.rule)
            details = " ".join(e.detail for e in found.evidence)
            self.assertIn("run only after a change is merged", details)

    def test_without_pull_requests_a_push_to_main_workflow_is_the_gate(self):
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/ci.yml",
                workflow("\n  push:\n    branches: [main]", "npm test"),
            )
            self.assertIn("`npm test`", self.rule(fixture).rule)

    def test_a_release_job_inside_a_gating_workflow_is_not_a_check(self):
        """vuejs/core's ci.yml has a preview-release job beside the tests."""
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/ci.yml",
                "on: [push, pull_request]\njobs:\n"
                "  test:\n    steps:\n      - run: pnpm install\n"
                "      - run: pnpm run test-unit\n"
                "  continuous-release:\n    steps:\n      - run: pnpm install\n"
                "      - run: pnpm build --withTypes\n"
                "      - run: pnpx pkg-pr-new publish --compact --pnpm './packages/*'\n",
            )
            found = self.rule(fixture)
            self.assertIn("`pnpm run test-unit`", found.rule)
            self.assertNotIn("withTypes", found.rule)
            self.assertNotIn("pkg-pr-new", found.rule)
            details = " ".join(e.detail for e in found.evidence)
            self.assertIn("1 job(s) ignored because they publish", details)

    def test_an_autofix_job_is_not_a_check(self):
        """`lint --fix` and `format` pass whatever the code looks like."""
        with FixtureRepo() as fixture:
            fixture.write_json("package.json", {"scripts": {"lint": "eslint ."}})
            fixture.write("pnpm-lock.yaml", "")
            fixture.write("eslint.config.js", "export default [];")
            fixture.write(".github/workflows/ci.yml", self.PR_CI)
            fixture.write(
                ".github/workflows/autofix.yml",
                "on:\n  pull_request:\njobs:\n  autofix:\n    steps:\n"
                "      - run: pnpm install\n      - run: pnpm run lint --fix\n"
                "      - run: pnpm run format\n"
                "      - uses: autofix-ci/action@7a166d75\n",
            )
            self.assertNotIn("--fix", self.rule(fixture).rule)
            eslint = keys(style.detect(fixture.repo()))["tool-eslint"].rule
            self.assertNotIn("CI runs", eslint)

    def test_deploy_jobs_are_not_checks(self):
        """rack's documentation workflow publishes GitHub Pages."""
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/test.yml",
                workflow("[push, pull_request]", "bundle exec rake"),
            )
            fixture.write(
                ".github/workflows/docs.yml",
                "on:\n  push:\npermissions:\n  pages: write\njobs:\n"
                "  generate:\n    steps:\n"
                "      - run: bundle exec rdoc --op docs/main --main README.md\n",
            )
            fixture.write(
                ".github/workflows/deploy.yml",
                "on: push\njobs:\n  ship:\n    environment: production\n"
                "    steps:\n      - run: npm run build\n",
            )
            rule = self.rule(fixture).rule
            self.assertIn("`bundle exec rake`", rule)
            self.assertNotIn("rdoc", rule)
            self.assertNotIn("npm run build", rule)

    def test_setup_is_taken_only_from_jobs_that_check(self):
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/ci.yml",
                "on: pull_request\njobs:\n"
                "  warm:\n    steps:\n      - run: pnpm install --no-frozen-lockfile\n"
                "  test:\n    steps:\n      - run: pnpm install --frozen-lockfile\n"
                "      - run: pnpm test\n",
            )
            rule = self.rule(fixture).rule
            self.assertIn("--frozen-lockfile", rule)
            self.assertNotIn("--no-frozen-lockfile", rule)

    def test_setup_for_some_matrix_cells_is_not_how_ci_sets_up(self):
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/ci.yml",
                "on: pull_request\njobs:\n  t:\n    strategy:\n      matrix:\n"
                "        vite: ['', '6']\n    steps:\n"
                "      - if: matrix.vite\n        run: pnpm install --no-frozen-lockfile\n"
                "      - run: pnpm install --frozen-lockfile\n      - run: pnpm test\n",
            )
            rule = keys(verification.detect(fixture.repo()))["ci-commands"].rule
            self.assertIn("`pnpm install --frozen-lockfile`", rule)
            self.assertNotIn("--no-frozen-lockfile", rule)

    def test_diagnostics_are_not_checks_and_installers_are_setup(self):
        """kit printed `pnpm ls vite` and a flaky-test report as checks; vite
        listed `pnpm playwright install chromium` as one."""
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/ci.yml",
                workflow(
                    "pull_request",
                    "pnpm --dir packages/kit ls vite",
                    "pnpm playwright install chromium",
                    "pnpm runtime set node 22 -g",
                    "node node_modules/puppeteer/install.mjs",
                    "pnpm test",
                    "node scripts/print-flaky-test-report.js",
                ),
            )
            checks, _, setup = self.rule(fixture).rule.partition("Before the checks")
            self.assertIn("`pnpm test`", checks)
            for absent in (
                "ls vite",
                "print-flaky",
                "playwright install",
                "runtime set",
            ):
                self.assertNotIn(absent, checks)
            for present in ("playwright install", "runtime set", "puppeteer/install"):
                self.assertIn(present, setup)
            self.assertNotIn("ls vite", setup)


class TestLongCheckLists(unittest.TestCase):
    """The list was cut at 12 commands with no note, and workflows were read
    alphabetically, so typescript-sdk's unit tests were the part cut."""

    def test_the_main_workflow_comes_first_and_the_cut_is_reported(self):
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/conformance.yml",
                workflow(
                    "pull_request", *["npm run conformance-%d" % i for i in range(20)]
                ),
            )
            fixture.write(
                ".github/workflows/test.yml",
                workflow("pull_request", "npm run unit", "npm run e2e", "npm run lint"),
            )
            rule = keys(verification.detect(fixture.repo()))["ci-commands"].rule
            for command in ("npm run unit", "npm run e2e", "npm run lint"):
                self.assertIn("`%s`" % command, rule)
            self.assertEqual(rule.count("\n- `"), 20)
            self.assertIn(
                "CI runs 3 more check(s), not listed here, in "
                "`.github/workflows/conformance.yml`.",
                rule,
            )

    def test_the_file_name_outranks_the_workflow_name(self):
        """typescript-sdk's conformance.yml is named "Conformance Tests"; its
        main.yml holds the unit tests and must still come first."""
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/conformance.yml",
                "name: Conformance Tests\n"
                + workflow("pull_request", "npm run conformance"),
            )
            fixture.write(
                ".github/workflows/main.yml", workflow("pull_request", "npm run unit")
            )
            rule = keys(verification.detect(fixture.repo()))["ci-commands"].rule
            self.assertLess(
                rule.index("npm run unit"), rule.index("npm run conformance")
            )

    def test_a_list_that_fits_has_no_note(self):
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/ci.yml",
                workflow("pull_request", *["npm run c%d" % i for i in range(15)]),
            )
            rule = keys(verification.detect(fixture.repo()))["ci-commands"].rule
            self.assertEqual(rule.count("\n- `"), 15)
            self.assertNotIn("more check", rule)


class TestVerificationExpressions(unittest.TestCase):
    def rule(self, fixture):
        return keys(verification.detect(fixture.repo()))["ci-commands"].rule

    def test_literal_matrix_values_are_expanded(self):
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/ci.yml",
                workflow(
                    "pull_request",
                    "npx playwright test --project=${{ matrix.browser }}",
                    matrix=[("browser", ["chromium", "firefox", "webkit"])],
                ),
            )
            rule = self.rule(fixture)
            self.assertIn("`npx playwright test --project=<browser>`", rule)
            self.assertIn("for each of chromium, firefox, webkit", rule)
            self.assertNotIn("${{", rule)

    def test_single_matrix_value_is_substituted(self):
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/ci.yml",
                workflow(
                    "pull_request",
                    "npm test -- --shard=${{ matrix.shard }}",
                    matrix=[("shard", ["1"])],
                ),
            )
            self.assertIn("`npm test -- --shard=1`", self.rule(fixture))

    def test_non_matrix_expressions_are_omitted(self):
        """`${{ inputs.x }}` has no value a reader could type."""
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/ci.yml",
                workflow(
                    "pull_request",
                    "npm test",
                    "npm run e2e -- --env=${{ inputs.environment }}",
                ),
            )
            rule = self.rule(fixture)
            self.assertNotIn("${{", rule)
            self.assertNotIn("e2e", rule.split("read")[0])

    def test_a_tool_named_by_an_expression_is_pointed_at(self):
        """ripgrep runs `${{ env.CARGO }} test`; it was dropped without the
        pointer to the workflow that other expressions get."""
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/ci.yml",
                workflow(
                    "pull_request",
                    "cargo fmt --all --check",
                    "${{ env.CARGO }} test --verbose --workspace",
                    'echo "cargo command is: ${{ env.CARGO }}"',
                ),
            )
            rule = self.rule(fixture)
            self.assertIn("`cargo fmt --all --check`", rule)
            self.assertNotIn("${{", rule)
            self.assertIn("read `.github/workflows/ci.yml` for those", rule)

    def test_expression_built_matrix_is_not_expanded(self):
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/ci.yml",
                "on: pull_request\n"
                "jobs:\n  t:\n    strategy:\n      matrix:\n"
                "        browser: ${{ fromJSON(inputs.browsers) }}\n"
                "    steps:\n"
                "      - run: npm run build\n"
                "      - run: npx playwright test --project=${{ matrix.browser }}\n",
            )
            rule = self.rule(fixture)
            self.assertNotIn("${{", rule)
            self.assertNotIn("playwright test", rule.split("read")[0])

    def test_setup_steps_are_not_listed_as_checks(self):
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/ci.yml",
                workflow(
                    "pull_request",
                    "npm ci",
                    "npx playwright install --with-deps chromium",
                    "sudo apt-get install -y ffmpeg",
                    "python -m pip install -e '.[dev]'",
                    "npm test",
                ),
            )
            rule = self.rule(fixture)
            checks, _, setup = rule.partition("Before the checks")
            self.assertIn("npm test", checks)
            for command in ("npm ci", "playwright install", "apt-get", "pip install"):
                self.assertNotIn(command, checks)
                self.assertIn(command, setup)

    def test_version_probes_are_not_checks(self):
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/ci.yml",
                workflow("pull_request", "node --version", "python -V", "npm test"),
            )
            rule = self.rule(fixture)
            self.assertIn("npm test", rule)
            self.assertNotIn("--version", rule)
            self.assertNotIn("python -V", rule)

    def test_checks_whose_failures_are_ignored_say_so(self):
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/ci.yml",
                workflow("pull_request", "npm test", "npm run e2e || true"),
            )
            rule = self.rule(fixture)
            self.assertIn("`npm run e2e || true` (CI ignores its failures)", rule)
            self.assertNotIn("`npm test` (CI ignores", rule)

    def test_setup_only_workflow_produces_no_check_list(self):
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/ci.yml", workflow("pull_request", "npm ci")
            )
            self.assertNotIn("ci-commands", keys(verification.detect(fixture.repo())))

    def test_matrix_versions_come_from_gating_jobs_only(self):
        with FixtureRepo() as fixture:
            fixture.write(
                ".github/workflows/ci.yml",
                workflow(
                    "push", "pytest", matrix=[("python-version", ['"3.10"', '"3.12"'])]
                ),
            )
            fixture.write(
                ".github/workflows/legacy.yml",
                workflow(
                    "workflow_dispatch",
                    "pytest",
                    matrix=[("python-version", ['"2.7"'])],
                ),
            )
            rule = self.rule(fixture)
            self.assertIn("3.10, 3.12", rule)
            self.assertNotIn("2.7", rule)


class TestLinterClaims(unittest.TestCase):
    """CI enforcement is claimed only when a gating step is seen running the tool."""

    def eslint_repo(self, fixture, scripts):
        fixture.write_json("package.json", {"name": "x", "scripts": scripts})
        fixture.write("package-lock.json", "{}")
        fixture.write("eslint.config.mjs", "export default [];")

    def test_configured_but_not_in_ci_claims_no_enforcement(self):
        """The invented claim from a real audit: ESLint configured, CI runs
        install, build, audit — and the file said CI rejects unformatted work."""
        with FixtureRepo() as fixture:
            self.eslint_repo(fixture, {"lint": "eslint .", "build": "next build"})
            fixture.write(
                ".github/workflows/ci.yml",
                workflow(
                    "pull_request",
                    "npm ci",
                    "npm run build",
                    "npm audit --audit-level=high",
                ),
            )
            rule = keys(style.detect(fixture.repo()))["tool-eslint"].rule
            self.assertIn("ESLint (linter) is configured in `eslint.config.mjs`", rule)
            self.assertIn("Run `npm run lint` before finishing", rule)
            self.assertNotIn("CI", rule)
            self.assertNotIn("format", rule)

    def test_enforcement_through_a_script_chain_is_claimed(self):
        with FixtureRepo() as fixture:
            self.eslint_repo(
                fixture,
                {
                    "verify": "npm run typecheck && npm run lint",
                    "lint": "eslint .",
                    "typecheck": "tsc",
                },
            )
            fixture.write(
                ".github/workflows/ci.yml", workflow("pull_request", "npm run verify")
            )
            rule = keys(style.detect(fixture.repo()))["tool-eslint"].rule
            self.assertIn(
                "CI runs `npm run verify` and rejects work that fails it", rule
            )
            self.assertIn("`npm run lint`", rule)

    def test_npm_pre_hooks_count_as_the_chain(self):
        with FixtureRepo() as fixture:
            self.eslint_repo(fixture, {"pretest": "eslint .", "test": "vitest run"})
            fixture.write(
                ".github/workflows/ci.yml", workflow("pull_request", "npm test")
            )
            rule = keys(style.detect(fixture.repo()))["tool-eslint"].rule
            self.assertIn("CI runs `npm test`", rule)

    def test_lint_in_a_scheduled_workflow_is_not_enforcement(self):
        with FixtureRepo() as fixture:
            self.eslint_repo(fixture, {"lint": "eslint ."})
            fixture.write(
                ".github/workflows/weekly.yml",
                workflow("\n  schedule:\n    - cron: '0 3 * * 1'", "npm run lint"),
            )
            rule = keys(style.detect(fixture.repo()))["tool-eslint"].rule
            self.assertNotIn("CI", rule)

    def test_continue_on_error_runs_but_does_not_reject(self):
        with FixtureRepo() as fixture:
            self.eslint_repo(fixture, {"lint": "eslint ."})
            fixture.write(
                ".github/workflows/ci.yml",
                workflow(
                    "pull_request",
                    "npm run lint",
                    job_extra="    continue-on-error: true",
                ),
            )
            rule = keys(style.detect(fixture.repo()))["tool-eslint"].rule
            self.assertIn("CI runs `npm run lint`.", rule)
            self.assertNotIn("rejects", rule)

    def test_formatter_without_check_mode_is_not_enforcement(self):
        """`black .` in CI rewrites files and exits 0."""
        with FixtureRepo() as fixture:
            fixture.write("pyproject.toml", "[tool.black]\nline-length = 100\n")
            fixture.write(".github/workflows/ci.yml", workflow("push", "black ."))
            rule = keys(style.detect(fixture.repo()))["tool-black"].rule
            self.assertIn("Black (formatter)", rule)
            self.assertNotIn("rejects", rule)

    def test_formatter_in_check_mode_is_enforcement(self):
        with FixtureRepo() as fixture:
            fixture.write("pyproject.toml", "[tool.black]\nline-length = 100\n")
            fixture.write(
                ".github/workflows/ci.yml", workflow("push", "black --check .")
            )
            rule = keys(style.detect(fixture.repo()))["tool-black"].rule
            self.assertIn("rejects work that fails it", rule)

    def test_ruff_is_a_formatter_only_when_something_formats_with_it(self):
        with FixtureRepo() as fixture:
            fixture.write("pyproject.toml", "[tool.ruff]\nline-length = 100\n")
            fixture.write(".github/workflows/ci.yml", workflow("push", "ruff check ."))
            rule = keys(style.detect(fixture.repo()))["tool-ruff"].rule
            self.assertIn("Ruff (linter)", rule)
            self.assertIn("CI runs `ruff check .` and rejects", rule)

        with FixtureRepo() as fixture:
            fixture.write("pyproject.toml", "[tool.ruff]\nline-length = 100\n")
            fixture.write(
                ".github/workflows/ci.yml",
                workflow("push", "ruff check .", "ruff format --check ."),
            )
            rule = keys(style.detect(fixture.repo()))["tool-ruff"].rule
            self.assertIn("Ruff (linter and formatter)", rule)
            self.assertIn("ruff format --check .", rule)

    def test_tox_ini_alone_is_not_flake8(self):
        """tox.ini exists in repositories that have never run Flake8."""
        with FixtureRepo() as fixture:
            fixture.write("tox.ini", "[tox]\nenvlist = py39\n")
            self.assertNotIn("tool-flake8", keys(style.detect(fixture.repo())))
            fixture.write(
                "tox.ini", "[tox]\nenvlist = py39\n\n[flake8]\nmax-line-length = 100\n"
            )
            fresh = fixture.repo()
            self.assertIn("tox.ini", keys(style.detect(fresh))["tool-flake8"].rule)

    def test_python_style_rules_name_the_language(self):
        with FixtureRepo() as fixture:
            fixture.write_many(["pkg/%d.py" % i for i in range(12)], PY_SOURCE)
            found = keys(style.detect(fixture.repo()))
            self.assertTrue(found["py-docstrings"].rule.startswith("Python "))
            self.assertTrue(found["py-type-hints"].rule.startswith("Python "))


class TestFileListing(unittest.TestCase):
    """What counts as the project decides every count in the output."""

    def test_gitignored_files_are_not_sampled(self):
        with FixtureRepo(git=True) as fixture:
            fixture.write(".gitignore", "artifacts/\n")
            fixture.write("src/app.ts", TS_SOURCE)
            fixture.write_many(["artifacts/report-%d.js" % i for i in range(30)], "x")
            files = fixture.repo().files()
            self.assertIn("src/app.ts", files)
            self.assertFalse([f for f in files if f.startswith("artifacts/")])

    def test_nested_worktree_is_not_part_of_the_project(self):
        """A Claude Code worktree under `.claude/worktrees/` is a second copy
        of the repository; its migrations are not this checkout's."""
        with FixtureRepo() as fixture:
            fixture.write("src/app.ts", TS_SOURCE)
            fixture.write(".claude/worktrees/feature/.git", "gitdir: /elsewhere\n")
            fixture.write(".claude/worktrees/feature/supabase/migrations/001.sql", "x")
            repo = fixture.repo()
            self.assertFalse([f for f in repo.files() if "worktrees" in f])
            boundaries = keys(layout.detect(repo)).get("boundaries")
            self.assertTrue(boundaries is None or "worktrees" not in boundaries.rule)

    def test_worktree_checkout_is_recognised_as_git(self):
        """In a linked worktree `.git` is a file — and worktrees are where
        coding agents run. History must still be read there."""
        with FixtureRepo(git=True) as fixture:
            fixture.commit("Add the first file", touch="src/app.ts")
            fixture._git(
                "worktree", "add", "-q", ".claude/worktrees/feat", "-b", "feat"
            )
            outer = fixture.repo()
            self.assertFalse([f for f in outer.all_files() if "worktrees" in f])
            inner = Repo(os.path.join(fixture.root, ".claude", "worktrees", "feat"))
            self.assertTrue(inner.is_git)
            self.assertEqual(inner.commit_subjects(), ["Add the first file"])

    def test_a_virtualenv_with_any_name_is_not_the_project(self):
        """`python -m venv myenv` in the repository put `myenv/` in Layout."""
        for git in (True, False):
            with FixtureRepo(git=git) as fixture:
                fixture.write("src/a.py", PY_SOURCE)
                fixture.write("tests/test_a.py", PY_SOURCE)
                fixture.write("myenv/pyvenv.cfg", "home = /usr/bin\n")
                fixture.write_many(
                    ["myenv/lib/m%d.py" % i for i in range(11)], "x = 1\n"
                )
                fixture.write("condaenv/conda-meta/history", "")
                fixture.write("condaenv/lib/x.py", "")
                files = fixture.repo().all_files()
                self.assertFalse(
                    [f for f in files if f.startswith(("myenv/", "condaenv/"))], git
                )

    def test_tooling_files_are_findable_but_not_sampled(self):
        with FixtureRepo(git=True) as fixture:
            fixture.write(".cursor/install.sh", "echo hi")
            fixture.write("src/app.ts", TS_SOURCE)
            repo = fixture.repo()
            self.assertIn(".cursor/install.sh", repo.all_files())
            self.assertNotIn(".cursor/install.sh", repo.files())

    def test_instruction_files_are_findable_but_not_sampled(self):
        """`--target copilot` creates `.github/copilot-instructions.md`.
        Sampled, it put `.github/` into the next run's layout, so running the
        same `--target` command twice changed the rules."""
        with FixtureRepo() as fixture:
            fixture.write_many(["src/a.ts", "lib/b.ts"], TS_SOURCE)
            fixture.write(".github/copilot-instructions.md", "# Copilot\n")
            fixture.write("AGENTS.md", "# Rules\n")
            repo = fixture.repo()
            for path in (".github/copilot-instructions.md", "AGENTS.md"):
                self.assertIn(path, repo.all_files())
                self.assertNotIn(path, repo.files())
            top = keys(layout.detect(repo))["top-level-layout"]
            self.assertNotIn(".github", top.rule)

    def test_instruction_files_are_the_ones_check_and_target_use(self):
        self.assertEqual(INSTRUCTION_FILES, frozenset(AGENT_FILES))
        for _name, path in TARGETS:
            self.assertIn(path, INSTRUCTION_FILES)

    def test_a_read_cut_inside_a_character_keeps_the_text(self):
        """Sampled reads stop at MAX_READ_BYTES. A longer file cut partway
        through a multi-byte character used to read as not UTF-8 at all.
        Configuration and instruction files are read whole."""
        with FixtureRepo() as fixture:
            head = "a" * (MAX_READ_BYTES - 1)
            fixture.write("big.md", head + "\u00e9" + "tail")
            fixture.write("bad.md", "ok\n")
            with open(os.path.join(fixture.root, "bad.md"), "ab") as handle:
                handle.write(b"\xff\n")
            repo = fixture.repo()
            self.assertEqual(repo.read_sample("big.md"), head)
            self.assertIsNone(repo.read_sample("bad.md"))
            self.assertEqual(repo.read("big.md"), head + "\u00e9tail")
            self.assertIsNone(repo.read("bad.md"))


class TestLimitsAreReported(unittest.TestCase):
    """Past 20,000 files the listing was cut alphabetically and silently:
    `zzz/` and its tests vanished and the output said there was no test
    suite. A subdirectory or a directory without git was just as silent."""

    def test_a_large_listing_is_sampled_across_directories_and_says_so(self):
        from unittest import mock

        with FixtureRepo() as fixture:
            for top in ("aaa", "mmm"):
                fixture.write_many(
                    ["%s/m%02d.ts" % (top, i) for i in range(20)], TS_SOURCE
                )
            fixture.write_many(["zzz/src/m%02d.ts" % i for i in range(10)], TS_SOURCE)
            fixture.write_many(
                ["zzz/tests/t%02d.test.ts" % i for i in range(10)], TS_SOURCE
            )
            with mock.patch("agentsmith.repo.MAX_FILES", 30):
                repo = fixture.repo()
                found = keys(run_all(repo))
            self.assertTrue(repo.sampled)
            self.assertEqual(len(repo.files()), 30)
            self.assertTrue(any("sampled 30 of 60 files" in n for n in repo.notes))
            self.assertIn("`zzz/`", found["top-level-layout"].rule)
            self.assertNotIn("tests-absent", found)

    def test_no_absence_claim_from_a_sample(self):
        from unittest import mock

        with FixtureRepo() as fixture:
            fixture.write_many(["src/m%02d.ts" % i for i in range(40)], TS_SOURCE)
            with mock.patch("agentsmith.repo.MAX_FILES", 20):
                found = keys(testing.detect(fixture.repo()))
            self.assertNotIn("tests-absent", found)

    def test_a_subdirectory_uses_the_repository_and_makes_no_absence_claim(self):
        with FixtureRepo(git=True) as fixture:
            fixture.write_many(["src/pkg/m%02d.py" % i for i in range(12)], PY_SOURCE)
            fixture.write_many(["tests/test_%02d.py" % i for i in range(10)], PY_SOURCE)
            for i in range(16):
                fixture.commit("Add module %d" % i, touch="src/pkg/n%02d.txt" % i)
            sub = Repo(os.path.join(fixture.root, "src"))
            self.assertTrue(sub.is_git)
            self.assertEqual(sub.subdirectory, "src")
            self.assertTrue(any("analysing src inside" in n for n in sub.notes))
            self.assertIn("pkg/m00.py", sub.files())
            found = keys(run_all(sub))
            self.assertNotIn("tests-absent", found)
            self.assertIn("commit-subject-style", found)

    def test_a_directory_without_git_says_history_was_skipped(self):
        with FixtureRepo() as fixture:
            fixture.write("src/a.ts", TS_SOURCE)
            repo = fixture.repo()
            self.assertFalse(repo.is_git)
            self.assertTrue(any("not a git repository" in n for n in repo.notes))

    def test_notes_reach_stderr_and_json(self):
        import json

        from .test_cli import run_cli

        with FixtureRepo() as fixture:
            fixture.write("src/a.ts", TS_SOURCE)
            code, out, err = run_cli(fixture.root, "--format", "json")
            self.assertEqual(code, 0)
            self.assertIn("note: not a git repository", err)
            self.assertTrue(json.loads(out)["notes"])


class TestHotPathAccuracy(unittest.TestCase):
    def hot(self, fixture):
        return keys(history.detect(fixture.repo())).get("hot-paths")

    def test_window_is_the_real_commit_count(self):
        """ "of the last 300 commits" about a 32-commit history is a small lie."""
        with FixtureRepo(git=True) as fixture:
            for i in range(6):
                fixture.commit("change %d" % i, touch="src/hot.ts")
                fixture.commit("change %d" % i, touch="src/warm.ts")
            for i in range(20):
                fixture.commit("other %d" % i, touch="src/other-%d.ts" % i)
            found = self.hot(fixture)
            self.assertIn("Changes over the last 32 commits", found.evidence[0].detail)
            self.assertNotIn("300", found.evidence[0].detail)

    def test_deleted_files_are_not_listed(self):
        with FixtureRepo(git=True) as fixture:
            for i in range(8):
                fixture.commit("change %d" % i, touch="src/gone.ts")
            for i in range(20):
                fixture.commit("other %d" % i, touch="src/other-%d.ts" % i)
            for i in range(5):
                fixture.commit("keep %d" % i, touch="src/kept.ts")
                fixture.commit("keep %d" % i, touch="src/also.ts")
            fixture._git("rm", "-q", "src/gone.ts")
            fixture._git("commit", "-q", "-m", "Remove gone")
            rule = self.hot(fixture).rule
            self.assertNotIn("src/gone.ts", rule)
            self.assertIn("src/kept.ts", rule)

    def test_files_changed_once_are_not_hot(self):
        """In a 14-commit history the list was one hot file and seven files
        changed once, an applied migration and AGENTS.md among them."""
        with FixtureRepo(git=True) as fixture:
            for i in range(13):
                fixture.commit("change %d" % i, touch="src/orders.ts")
            for i in range(20):
                fixture.commit("other %d" % i, touch="migrations/%04d_t.sql" % i)
            fixture.commit("Notes", touch="AGENTS.md")
            self.assertIsNone(self.hot(fixture))
            for i in range(4):
                fixture.commit("again %d" % i, touch="src/payments.ts")
                fixture.commit("again %d" % i, touch="AGENTS.md")
            rule = self.hot(fixture).rule
            self.assertIn("`src/orders.ts`", rule)
            self.assertIn("`src/payments.ts`", rule)
            self.assertNotIn("migrations/", rule)
            self.assertNotIn("AGENTS.md", rule)

    def test_the_rule_does_not_change_with_every_commit(self):
        """Counts in the rule made every commit change the managed block, so
        a scheduled merge was never idempotent."""
        with FixtureRepo(git=True) as fixture:
            for i in range(10):
                fixture.commit("change %d" % i, touch="src/hot.ts")
                fixture.commit("change %d" % i, touch="src/warm.ts")
            for i in range(20):
                fixture.commit("other %d" % i, touch="src/other-%d.ts" % i)
            before = self.hot(fixture).rule
            fixture.commit("Unrelated", touch="docs/a.md")
            fixture.commit("Unrelated again", touch="docs/b.md")
            self.assertEqual(self.hot(fixture).rule, before)

    def test_a_shallow_clone_counts_like_the_full_history(self):
        """The oldest commit of a shallow clone lists the whole tree as changed."""
        import subprocess

        with FixtureRepo(git=True) as fixture, FixtureRepo() as clone:
            for i in range(30):
                fixture.commit("change %d" % i, touch="src/f%d.ts" % (i % 5))
            target = os.path.join(clone.root, "shallow")
            subprocess.run(
                [
                    "git",
                    "clone",
                    "-q",
                    "--depth",
                    "10",
                    "file://" + fixture.root,
                    target,
                ],
                check=True,
                capture_output=True,
                timeout=60,
            )
            shallow = Repo(target)
            full = fixture.repo()
            self.assertEqual(shallow.recent_commit_count(), 9)
            self.assertEqual(shallow.changed_file_counts(), full.changed_file_counts(9))


class TestHostileManifests(unittest.TestCase):
    """A package.json that is not an object leaked a Python exception into
    the user's AGENTS.md; odd script values printed as `None` or a dict; a
    multi-line script broke the list; a byte-order mark hid every script."""

    def output(self, raw):
        from .test_cli import run_cli

        with FixtureRepo() as fixture:
            with open(os.path.join(fixture.root, "package.json"), "wb") as handle:
                handle.write(raw.encode("utf-8"))
            fixture.write("pnpm-lock.yaml", "")
            return run_cli(fixture.root)

    def test_manifests_that_are_not_objects_are_ignored(self):
        for raw in ("[]", '"str"', "42", "null"):
            code, out, err = self.output(raw)
            self.assertEqual(code, 0, err)
            self.assertNotIn("failed", out + err, raw)
            self.assertNotIn("Error", out, raw)

    def test_script_values_that_are_not_strings_are_skipped(self):
        code, out, _ = self.output(
            '{"scripts": {"test": null, "build": {"a": 1}, "lint": "eslint ."}}'
        )
        self.assertEqual(code, 0)
        self.assertNotIn("None", out)
        self.assertNotIn("{'a': 1}", out)
        self.assertIn("`pnpm run lint` — eslint .", out)

    def test_a_multi_line_script_stays_on_its_list_item(self):
        _, out, _ = self.output('{"scripts": {"lint": "oxfmt --check .\\n&& echo ok"}}')
        self.assertIn("`pnpm run lint` — oxfmt --check . && echo ok", out)

    def test_a_byte_order_mark_does_not_hide_the_manifest(self):
        _, out, _ = self.output('\ufeff{"scripts": {"test": "vitest run"}}')
        self.assertIn("`pnpm run test` — vitest run", out)


class TestDetectorIsolation(unittest.TestCase):
    def test_a_failing_detector_does_not_kill_the_run(self):
        """Real repositories contain malformed files. One should not abort all."""
        import agentsmith.detectors as registry

        def exploding(_repo):
            raise ValueError("boom")

        original = registry.DETECTORS
        registry.DETECTORS = (("boom", exploding), *original)
        try:
            with FixtureRepo() as fixture:
                fixture.write_json("package.json", {"name": "x"})
                fixture.write("pnpm-lock.yaml", "")
                repo = fixture.repo()
                found = keys(run_all(repo))
                self.assertIn("package-manager", found)
                self.assertFalse([k for k in found if "boom" in k])
                self.assertTrue(
                    any(
                        "the boom detector failed (ValueError: boom)" in n
                        for n in repo.notes
                    )
                )
        finally:
            registry.DETECTORS = original


if __name__ == "__main__":
    unittest.main()
