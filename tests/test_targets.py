"""Tests for --target: one set of rules, written where each agent reads them.

The failure mode is the same as merge mode's — destroying somebody's writing —
multiplied by five files. So every target is tested for preservation, for
refusing rather than guessing, and for writing nothing at all when any one
target cannot be written safely.
"""

import os
import unittest
from unittest import mock

from agentsmith.drift import imports
from agentsmith.merge import BEGIN_MARKER, END_MARKER
from agentsmith.targets import parse_targets

from .fixtures import TS_SOURCE, FixtureRepo
from .test_cli import run_cli

HANDWRITTEN_CLAUDE = """# CLAUDE.md

Never run the migration scripts against production from a laptop.
"""

HANDWRITTEN_GEMINI = """# GEMINI.md

Use the staging project for experiments, never production.
"""

ALL_TARGETS = "agents,claude,cursor,copilot,gemini"
ALL_PATHS = (
    "AGENTS.md",
    "CLAUDE.md",
    ".cursor/rules/agentsmith.mdc",
    ".github/copilot-instructions.md",
    "GEMINI.md",
)


class TargetCase(unittest.TestCase):
    def setUp(self):
        self.fixture = FixtureRepo()
        self.addCleanup(self.fixture.cleanup)
        self.fixture.write_json(
            "package.json", {"name": "x", "scripts": {"lint": "eslint ."}}
        )
        self.fixture.write("pnpm-lock.yaml", "")
        self.fixture.write("eslint.config.mjs", "export default [];")

    def path(self, relative):
        return os.path.join(self.fixture.root, relative)

    def read(self, relative):
        with open(self.path(relative), encoding="utf-8") as handle:
            return handle.read()

    def run_targets(self, *values, dry_run=False):
        args = [self.fixture.root]
        for value in values:
            args += ["--target", value]
        if dry_run:
            args.append("--dry-run")
        return run_cli(*args)


class TestParsing(unittest.TestCase):
    def test_comma_separated_and_repeated_values_combine(self):
        self.assertEqual(
            parse_targets(["copilot,claude", "agents", "claude"]),
            ["agents", "claude", "copilot"],
        )
        self.assertEqual(parse_targets(["gemini,agents"]), ["agents", "gemini"])

    def test_unknown_values_are_rejected(self):
        with self.assertRaises(ValueError):
            parse_targets(["agents,emacs"])


class TestAgentsTarget(TargetCase):
    def test_creates_a_managed_agents_md(self):
        code, _, err = self.run_targets("agents")
        self.assertEqual(code, 0)
        text = self.read("AGENTS.md")
        self.assertTrue(text.startswith(BEGIN_MARKER))
        self.assertIn("# AGENTS.md", text)
        self.assertIn("pnpm", text)
        self.assertIn("created AGENTS.md", err)

    def test_preserves_a_handwritten_agents_md(self):
        self.fixture.write("AGENTS.md", "# AGENTS.md\n\nAsk before touching billing.\n")
        self.run_targets("agents")
        text = self.read("AGENTS.md")
        self.assertTrue(text.startswith("# AGENTS.md\n\nAsk before touching billing."))
        self.assertEqual(text.count("# AGENTS.md"), 1)


class TestClaudeTarget(TargetCase):
    def test_new_claude_md_imports_rather_than_duplicates(self):
        self.run_targets("agents,claude")
        text = self.read("CLAUDE.md")
        self.assertEqual(imports(text), ["AGENTS.md"])
        self.assertNotIn("pnpm", text, "rules were duplicated instead of imported")
        self.assertTrue(text.startswith(BEGIN_MARKER))

    def test_imports_an_existing_agents_md_without_rewriting_it(self):
        self.fixture.write("AGENTS.md", "# Ours\n\nHand-written.\n")
        self.run_targets("claude")
        self.assertEqual(self.read("AGENTS.md"), "# Ours\n\nHand-written.\n")
        self.assertEqual(imports(self.read("CLAUDE.md")), ["AGENTS.md"])

    def test_without_agents_md_the_rules_go_into_claude_md(self):
        """Importing a file that will not exist would be a broken instruction."""
        code, _, err = self.run_targets("claude")
        self.assertEqual(code, 0)
        text = self.read("CLAUDE.md")
        self.assertIn("pnpm", text)
        self.assertEqual(imports(text), [])
        self.assertFalse(os.path.exists(self.path("AGENTS.md")))
        self.assertIn("--target agents", err)

    def test_handwritten_claude_md_is_preserved_and_gains_the_import(self):
        self.fixture.write("CLAUDE.md", HANDWRITTEN_CLAUDE)
        self.run_targets("agents,claude")
        text = self.read("CLAUDE.md")
        self.assertTrue(text.startswith(HANDWRITTEN_CLAUDE.rstrip("\n")))
        self.assertIn(BEGIN_MARKER, text)
        self.assertIn("@AGENTS.md", text)
        self.assertEqual(text.count("# CLAUDE.md"), 1)

    def test_claude_md_that_already_imports_is_left_alone(self):
        self.fixture.write("AGENTS.md", "# A\n")
        self.fixture.write("CLAUDE.md", "Read this first:\n\n@AGENTS.md\n")
        before = self.read("CLAUDE.md")
        _code, _out, err = self.run_targets("claude")
        self.assertEqual(self.read("CLAUDE.md"), before)
        self.assertIn("already imports AGENTS.md", err)

    def test_parent_import_does_not_replace_the_local_import(self):
        self.fixture.write("AGENTS.md", "# Local rules\n")
        self.fixture.write("CLAUDE.md", "@../AGENTS.md\n")
        code, _, _ = self.run_targets("claude")
        self.assertEqual(code, 0)
        self.assertEqual(imports(self.read("CLAUDE.md")), ["../AGENTS.md", "AGENTS.md"])

    def test_symlink_to_agents_keeps_the_generated_rules(self):
        self.fixture.write("AGENTS.md", "# Team rules\n\nKeep this guidance.\n")
        try:
            os.symlink("AGENTS.md", self.path("CLAUDE.md"))
        except OSError as exc:
            self.skipTest("symlinks unavailable: %s" % exc)
        code, _, err = self.run_targets("agents,claude")
        self.assertEqual(code, 0, err)
        self.assertIn("pnpm", self.read("AGENTS.md"))
        self.assertIn("Keep this guidance.", self.read("AGENTS.md"))
        self.assertEqual(imports(self.read("AGENTS.md")), [])
        self.assertTrue(os.path.islink(self.path("CLAUDE.md")))

    def test_dangling_symlink_to_requested_agents_does_not_create_self_import(self):
        try:
            os.symlink("AGENTS.md", self.path("CLAUDE.md"))
        except OSError as exc:
            self.skipTest("symlinks unavailable: %s" % exc)
        code, _, err = self.run_targets("agents,claude")
        self.assertEqual(code, 0, err)
        self.assertIn("pnpm", self.read("AGENTS.md"))
        self.assertEqual(imports(self.read("AGENTS.md")), [])

    def test_malformed_markers_refuse_and_write_nothing_anywhere(self):
        """One unsafe target stops every target, not just itself."""
        self.fixture.write("CLAUDE.md", "%s\nhalf a block\n" % BEGIN_MARKER)
        before = self.read("CLAUDE.md")
        code, _out, err = self.run_targets("agents,claude,copilot")
        self.assertEqual(code, 2)
        self.assertEqual(self.read("CLAUDE.md"), before)
        self.assertFalse(os.path.exists(self.path("AGENTS.md")))
        self.assertFalse(os.path.exists(self.path(".github/copilot-instructions.md")))
        self.assertIn("nothing was written", err)


class TestCursorTarget(TargetCase):
    def test_mdc_has_valid_frontmatter_first(self):
        self.run_targets("cursor")
        text = self.read(".cursor/rules/agentsmith.mdc")
        lines = text.splitlines()
        self.assertEqual(lines[0], "---")
        closing = lines.index("---", 1)
        frontmatter = lines[1:closing]
        self.assertTrue(any(line.startswith("description: ") for line in frontmatter))
        self.assertIn("alwaysApply: true", frontmatter)
        self.assertIn(BEGIN_MARKER, text)
        self.assertIn("ESLint (linter)", text)
        self.assertNotIn("\n# ", text, "an .mdc rule does not need an H1")

    def test_hand_edits_outside_the_block_survive(self):
        self.run_targets("cursor")
        edited = (
            self.read(".cursor/rules/agentsmith.mdc") + "\nAlso: prefer small PRs.\n"
        )
        self.fixture.write(".cursor/rules/agentsmith.mdc", edited)
        self.run_targets("cursor")
        text = self.read(".cursor/rules/agentsmith.mdc")
        self.assertIn("Also: prefer small PRs.", text)
        self.assertTrue(text.startswith("---\ndescription:"))

    def test_check_reads_the_mdc_file(self):
        self.run_targets("cursor")
        code, out, _ = run_cli(
            self.fixture.root, "--check", "--file", ".cursor/rules/agentsmith.mdc"
        )
        self.assertEqual(code, 0)
        self.assertIn("No drift found", out)


class TestCopilotTarget(TargetCase):
    def test_writes_copilot_instructions(self):
        self.run_targets("copilot")
        text = self.read(".github/copilot-instructions.md")
        self.assertIn("# Copilot instructions", text)
        self.assertIn("--check --file .github/copilot-instructions.md", text)
        self.assertTrue(text.rstrip().endswith(END_MARKER))


class TestGeminiTarget(TargetCase):
    def test_new_gemini_md_imports_rather_than_duplicates(self):
        code, _, err = self.run_targets("agents,gemini")
        self.assertEqual(code, 0, err)
        text = self.read("GEMINI.md")
        self.assertEqual(imports(text), ["./AGENTS.md"])
        self.assertNotIn("pnpm", text, "rules were duplicated instead of imported")
        self.assertTrue(text.startswith(BEGIN_MARKER))
        self.assertIn("# GEMINI.md", text)

    def test_imports_an_existing_agents_md_without_rewriting_it(self):
        self.fixture.write("AGENTS.md", "# Ours\n\nHand-written.\n")
        self.run_targets("gemini")
        self.assertEqual(self.read("AGENTS.md"), "# Ours\n\nHand-written.\n")
        self.assertEqual(imports(self.read("GEMINI.md")), ["./AGENTS.md"])

    def test_without_agents_md_the_rules_go_into_gemini_md(self):
        """Importing a file that will not exist would be a broken instruction."""
        code, _, err = self.run_targets("gemini")
        self.assertEqual(code, 0)
        text = self.read("GEMINI.md")
        self.assertIn("pnpm", text)
        self.assertEqual(imports(text), [])
        self.assertFalse(os.path.exists(self.path("AGENTS.md")))
        self.assertIn("written into GEMINI.md directly", err)
        # A bare --check would not pick GEMINI.md if another file appears, so
        # the file names itself.
        self.assertIn("agentsmith --check --file GEMINI.md", text)
        code, out, _ = run_cli(self.fixture.root, "--check", "--file", "GEMINI.md")
        self.assertEqual(code, 0, out)

    def test_handwritten_gemini_md_is_preserved_and_gains_the_import(self):
        self.fixture.write("GEMINI.md", HANDWRITTEN_GEMINI)
        self.run_targets("agents,gemini")
        text = self.read("GEMINI.md")
        self.assertTrue(text.startswith(HANDWRITTEN_GEMINI.rstrip("\n")))
        self.assertIn(BEGIN_MARKER, text)
        self.assertIn("@./AGENTS.md", text)
        self.assertEqual(text.count("# GEMINI.md"), 1)

    def test_gemini_md_that_already_imports_is_left_alone(self):
        self.fixture.write("AGENTS.md", "# A\n")
        self.fixture.write("GEMINI.md", "Project context:\n\n@./AGENTS.md\n")
        before = self.read("GEMINI.md")
        _code, _out, err = self.run_targets("gemini")
        self.assertEqual(self.read("GEMINI.md"), before)
        self.assertIn("already imports AGENTS.md", err)

    def test_symlink_to_agents_keeps_the_generated_rules(self):
        self.fixture.write("AGENTS.md", "# Team rules\n\nKeep this guidance.\n")
        try:
            os.symlink("AGENTS.md", self.path("GEMINI.md"))
        except OSError as exc:
            self.skipTest("symlinks unavailable: %s" % exc)
        code, _, err = self.run_targets("agents,gemini")
        self.assertEqual(code, 0, err)
        self.assertIn("pnpm", self.read("AGENTS.md"))
        self.assertIn("Keep this guidance.", self.read("AGENTS.md"))
        self.assertEqual(imports(self.read("AGENTS.md")), [])
        self.assertTrue(os.path.islink(self.path("GEMINI.md")))

    def test_symlink_to_claude_md_is_written_once(self):
        """`ln -s CLAUDE.md GEMINI.md` makes two targets one file. Both
        were planned, so every run rewrote it, alternating between
        `@AGENTS.md` and `@./AGENTS.md`."""
        self.fixture.write("CLAUDE.md", HANDWRITTEN_CLAUDE)
        try:
            os.symlink("CLAUDE.md", self.path("GEMINI.md"))
        except OSError as exc:
            self.skipTest("symlinks unavailable: %s" % exc)
        code, _, err = self.run_targets("agents,claude,gemini")
        self.assertEqual(code, 0, err)
        self.assertIn("GEMINI.md: the same file as CLAUDE.md", err)
        first = self.read("CLAUDE.md")
        self.assertEqual(imports(first), ["AGENTS.md"])
        self.assertIn("Never run the migration scripts", first)
        for _ in range(2):
            code, _, err = self.run_targets("agents,claude,gemini")
            self.assertEqual(code, 0, err)
            self.assertEqual(self.read("CLAUDE.md"), first)
            self.assertIn("CLAUDE.md: already up to date", err)
        self.assertTrue(os.path.islink(self.path("GEMINI.md")))

    def test_symlink_outside_the_repository_writes_nothing(self):
        with FixtureRepo() as outside:
            outside.write("GEMINI.md", "Do not change this.\n")
            target = os.path.join(outside.root, "GEMINI.md")
            try:
                os.symlink(target, self.path("GEMINI.md"))
            except OSError as exc:
                self.skipTest("symlinks unavailable: %s" % exc)
            code, _, err = self.run_targets("agents,gemini")
            self.assertEqual(code, 2, err)
            self.assertIn("outside", err)
            self.assertFalse(os.path.exists(self.path("AGENTS.md")))
            with open(target, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "Do not change this.\n")

    def test_malformed_markers_refuse_and_write_nothing_anywhere(self):
        self.fixture.write("GEMINI.md", "%s\nhalf a block\n" % BEGIN_MARKER)
        before = self.read("GEMINI.md")
        code, _out, err = self.run_targets("agents,claude,gemini")
        self.assertEqual(code, 2)
        self.assertEqual(self.read("GEMINI.md"), before)
        self.assertFalse(os.path.exists(self.path("AGENTS.md")))
        self.assertFalse(os.path.exists(self.path("CLAUDE.md")))
        self.assertIn("nothing was written", err)

    def test_check_follows_the_import(self):
        self.run_targets("agents,gemini")
        code, out, _ = run_cli(self.fixture.root, "--check", "--file", "GEMINI.md")
        self.assertEqual(code, 0, out)
        self.assertIn("GEMINI.md (and AGENTS.md, which it imports)", out)

    def test_bare_check_finds_a_lone_gemini_md(self):
        self.fixture.write("GEMINI.md", "Install with `npm install`.\n")
        code, out, _ = run_cli(self.fixture.root, "--check")
        self.assertEqual(code, 1, out)
        self.assertIn("GEMINI.md says to use `npm`", out)


class TestAllTargets(TargetCase):
    def test_target_directory_symlink_cannot_write_outside_the_repository(self):
        with FixtureRepo() as outside:
            outside.write("rules/agentsmith.mdc", "Do not change this.\n")
            outside_path = os.path.join(outside.root, "rules", "agentsmith.mdc")
            with open(outside_path, "rb") as handle:
                before = handle.read()
            try:
                os.symlink(outside.root, self.path(".cursor"), target_is_directory=True)
            except OSError as exc:
                self.skipTest("symlinks unavailable: %s" % exc)
            code, _, err = self.run_targets("agents,cursor")
            self.assertEqual(code, 2, err)
            self.assertIn("outside", err)
            self.assertFalse(os.path.exists(self.path("AGENTS.md")))
            with open(outside_path, "rb") as handle:
                self.assertEqual(handle.read(), before)

    def test_dry_run_shows_everything_and_writes_nothing(self):
        code, out, err = self.run_targets(ALL_TARGETS, dry_run=True)
        self.assertEqual(code, 0)
        for path in ALL_PATHS:
            self.assertFalse(os.path.exists(self.path(path)), path)
            self.assertIn("==> %s <==" % path, out)
            self.assertIn("%s: would create" % path, err)

    def test_second_run_changes_nothing(self):
        self.run_targets(ALL_TARGETS)
        first = {p: self.read(p) for p in ALL_PATHS}
        _code, _out, err = self.run_targets(ALL_TARGETS)
        for path, text in first.items():
            self.assertEqual(self.read(path), text, path)
        self.assertEqual(err.count("already up to date"), len(ALL_PATHS))

    def test_second_run_changes_nothing_when_targets_add_a_directory(self):
        """The first run creates `.github/` for Copilot. Counted as part of
        the layout, it changed three files on the second run."""
        self.fixture.write_many(["src/m%d.ts" % i for i in range(12)], TS_SOURCE)
        self.run_targets(ALL_TARGETS)
        first = {p: self.read(p) for p in ALL_PATHS}
        _code, _out, err = self.run_targets(ALL_TARGETS)
        for path, text in first.items():
            self.assertEqual(self.read(path), text, path)
        self.assertEqual(err.count("already up to date"), len(ALL_PATHS), err)

    def test_output_has_no_double_blank_lines(self):
        self.fixture.write("CLAUDE.md", HANDWRITTEN_CLAUDE)
        self.fixture.write("GEMINI.md", HANDWRITTEN_GEMINI)
        self.run_targets(ALL_TARGETS)
        for path in ALL_PATHS:
            self.assertNotIn("\n\n\n", self.read(path), path)

    def test_every_target_passes_its_own_check(self):
        self.run_targets(ALL_TARGETS)
        for path in ALL_PATHS:
            code, out, _ = run_cli(self.fixture.root, "--check", "--file", path)
            self.assertEqual(code, 0, out)


class TestWriteFailures(TargetCase):
    """A read-only AGENTS.md or a `.cursor` that is a file ended in a
    traceback and exit 1, and the targets before it were already written,
    although the README says a refused run "writes nothing at all"."""

    def snapshot(self):
        out = {}
        for root, _dirs, files in os.walk(self.fixture.root):
            for name in files:
                full = os.path.join(root, name)
                with open(full, "rb") as handle:
                    out[os.path.relpath(full, self.fixture.root)] = handle.read()
        return out

    def assert_refused(self, code, err, fragment):
        self.assertEqual(code, 2, err)
        self.assertNotIn("Traceback", err)
        self.assertIn(fragment, err)
        self.assertTrue(err.startswith("error: "), err)
        self.assertTrue(err.rstrip().endswith("nothing was written."), err)

    @unittest.skipIf(os.name == "nt", "POSIX permission bits")
    @unittest.skipIf(
        hasattr(os, "geteuid") and os.geteuid() == 0, "root ignores permissions"
    )
    def test_a_read_only_file_is_refused_before_anything_is_written(self):
        self.fixture.write("AGENTS.md", "# Rules\n")
        os.chmod(self.path("AGENTS.md"), 0o444)
        self.addCleanup(os.chmod, self.path("AGENTS.md"), 0o644)
        before = self.snapshot()
        code, _, err = self.run_targets("claude,agents")
        self.assert_refused(code, err, "AGENTS.md: it is read-only")
        self.assertEqual(self.snapshot(), before)

    def test_a_file_where_a_directory_belongs_is_refused(self):
        self.fixture.write(".cursor", "not a directory")
        before = self.snapshot()
        code, _, err = self.run_targets("agents,cursor")
        self.assert_refused(code, err, ".cursor is a file, not a directory")
        self.assertEqual(self.snapshot(), before)

    @unittest.skipIf(os.name == "nt", "POSIX permission bits")
    @unittest.skipIf(
        hasattr(os, "geteuid") and os.geteuid() == 0, "root ignores permissions"
    )
    def test_a_read_only_repository_is_refused(self):
        os.chmod(self.fixture.root, 0o555)
        self.addCleanup(os.chmod, self.fixture.root, 0o755)
        before = self.snapshot()
        code, _, err = self.run_targets("agents")
        self.assert_refused(code, err, "the repository directory is not writable")
        self.assertEqual(self.snapshot(), before)

    def test_a_write_failing_on_the_last_target_leaves_the_others_untouched(self):
        from agentsmith import atomic

        real_stage = atomic.stage

        def stage(path, text):
            if path.endswith("GEMINI.md"):
                raise OSError(28, "No space left on device")
            return real_stage(path, text)

        self.fixture.write("AGENTS.md", "# Rules\n\nKeep this.\n")
        before = self.snapshot()
        with mock.patch("agentsmith.cli.stage", stage):
            code, _, err = self.run_targets(ALL_TARGETS)
        self.assertEqual(code, 2, err)
        self.assertIn("could not write GEMINI.md: No space left on device", err)
        self.assertIn("nothing was written", err)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(os.path.exists(self.path(".cursor")))
        self.assertFalse(
            [n for n in os.listdir(self.fixture.root) if n.endswith("-tmp")]
        )


class TestNothingToWrite(unittest.TestCase):
    """An empty directory got an AGENTS.md saying nothing could be detected,
    and none of the note the other modes print."""

    def test_no_findings_writes_nothing_and_says_so(self):
        with FixtureRepo() as fixture:
            code, out, err = run_cli(fixture.root, "--target", ALL_TARGETS)
            self.assertEqual(code, 0, err)
            self.assertEqual(os.listdir(fixture.root), [])
            self.assertIn("no conventions detected", err)
            self.assertIn("Nothing was written.", err)
            self.assertEqual(out, "")

    def test_a_file_with_a_block_is_still_updated(self):
        with FixtureRepo() as fixture:
            fixture.write(
                "AGENTS.md",
                "Mine.\n\n%s\n\nold rules\n\n%s\n" % (BEGIN_MARKER, END_MARKER),
            )
            code, _, err = run_cli(fixture.root, "--target", "agents")
            self.assertEqual(code, 0, err)
            with open(os.path.join(fixture.root, "AGENTS.md"), encoding="utf-8") as h:
                text = h.read()
            self.assertNotIn("old rules", text)
            self.assertIn("No conventions could be detected", text)
            self.assertIn("Mine.", text)


if __name__ == "__main__":
    unittest.main()
