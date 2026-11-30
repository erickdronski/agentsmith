"""Tests for merge mode.

This is the feature that makes the tool adoptable, and its failure mode is
destroying somebody's writing — the most expensive thing this codebase can do.
So the tests are heavier on preservation than on the happy path, and several
assert that the tool *refuses* rather than guesses.
"""

import os
import unittest

from agentsmith.merge import (
    BEGIN_MARKER,
    END_MARKER,
    MergeError,
    has_markers,
    merge,
    preview,
    split_managed,
)

from .fixtures import FixtureRepo
from .test_cli import run_cli

HANDWRITTEN = """# AGENTS.md

## Architecture
The billing pipeline is eventually consistent. Never assume a write is
readable in the same request.

## Review notes
Ping @alice on anything touching auth.
"""


class TestSplit(unittest.TestCase):
    def test_no_markers(self):
        before, managed, after = split_managed("hello")
        self.assertEqual(before, "hello")
        self.assertIsNone(managed)
        self.assertEqual(after, "")

    def test_finds_the_block(self):
        text = "a\n%s\nX\n%s\nb" % (BEGIN_MARKER, END_MARKER)
        before, managed, after = split_managed(text)
        self.assertEqual(before, "a\n")
        self.assertIn("X", managed)
        self.assertEqual(after, "\nb")

    def test_duplicate_markers_refuse_rather_than_guess(self):
        """Guessing which text is managed risks deleting someone's writing."""
        text = "%s\nA\n%s\n%s\nB\n%s" % (
            BEGIN_MARKER,
            END_MARKER,
            BEGIN_MARKER,
            END_MARKER,
        )
        with self.assertRaises(MergeError):
            split_managed(text)

    def test_half_open_block_refuses(self):
        with self.assertRaises(MergeError):
            split_managed("%s\nA\n" % BEGIN_MARKER)

    def test_reversed_markers_refuse(self):
        with self.assertRaises(MergeError):
            split_managed("%s\nA\n%s" % (END_MARKER, BEGIN_MARKER))


class TestMarkersInProse(unittest.TestCase):
    """Marker text quoted in a sentence or shown in an example was taken as a
    real block, and every hand-written line between the two was deleted."""

    QUOTED = (
        "# Notes\n\n"
        "Everything between `%s` and the\n"
        "end marker is generated. IMPORTANT: never touch billing/.\n"
        "The `%s` marker closes it.\n" % (BEGIN_MARKER, END_MARKER)
    )

    FENCED = (
        "# Notes\n\nThe block looks like this:\n\n```markdown\n%s\n"
        "rules go here\n%s\n```\n\nIMPORTANT: never touch billing/.\n"
        % (BEGIN_MARKER, END_MARKER)
    )

    def assert_every_line_survives(self, original, merged):
        for line in original.splitlines():
            if line.strip():
                self.assertIn(line, merged, "lost a hand-written line: %r" % line)

    def test_markers_quoted_inline_are_prose(self):
        self.assertFalse(has_markers(self.QUOTED))
        self.assertEqual(split_managed(self.QUOTED)[1], None)
        merged = merge(self.QUOTED, "## Commands\n- Use pnpm.")
        self.assert_every_line_survives(self.QUOTED, merged)
        self.assertEqual(merge(merged, "## Commands\n- Use pnpm."), merged)

    def test_markers_in_a_fenced_example_are_prose(self):
        for fence in ("```", "~~~", "````"):
            text = self.FENCED.replace("```", fence)
            self.assertFalse(has_markers(text), fence)
            merged = merge(text, "## Commands\n- Use pnpm.")
            self.assert_every_line_survives(text, merged)

    def test_markers_in_an_indented_code_block_are_prose(self):
        text = "Example:\n\n    %s\n    x\n    %s\n\nKeep me.\n" % (
            BEGIN_MARKER,
            END_MARKER,
        )
        self.assertFalse(has_markers(text))
        self.assert_every_line_survives(text, merge(text, "## Commands"))

    def test_a_real_block_beside_a_fenced_example_is_the_one_updated(self):
        once = merge(self.FENCED, "## Commands\n- Use npm.")
        twice = merge(once, "## Commands\n- Use pnpm.")
        self.assert_every_line_survives(self.FENCED, twice)
        self.assertIn("- Use pnpm.", twice)
        self.assertNotIn("- Use npm.", twice)
        self.assertEqual(twice.count(BEGIN_MARKER), 2)  # the example and the block

    def test_an_unclosed_fence_hides_the_rest_of_the_file(self):
        text = "```\n%s\nnot a block\n%s\n" % (BEGIN_MARKER, END_MARKER)
        self.assertFalse(has_markers(text))

    def test_indented_real_markers_still_count(self):
        text = "  %s\nold\n  %s\nafter\n" % (BEGIN_MARKER, END_MARKER)
        before, managed, after = split_managed(text)
        self.assertEqual(before, "  ")
        self.assertIn("old", managed)
        self.assertEqual(after, "\nafter\n")

    def test_duplicate_line_markers_still_refuse(self):
        text = "%s\n%s\n```\n%s\n```\n%s\n" % (
            BEGIN_MARKER,
            BEGIN_MARKER,
            END_MARKER,
            END_MARKER,
        )
        with self.assertRaises(MergeError):
            split_managed(text)

    def test_target_keeps_text_between_quoted_markers(self):
        with FixtureRepo() as fixture:
            fixture.write_json("package.json", {"name": "x"})
            fixture.write("pnpm-lock.yaml", "")
            fixture.write("AGENTS.md", self.QUOTED)
            code, _, err = run_cli(fixture.root, "--target", "agents")
            self.assertEqual(code, 0, err)
            with open(os.path.join(fixture.root, "AGENTS.md"), encoding="utf-8") as h:
                merged = h.read()
            self.assert_every_line_survives(self.QUOTED, merged)
            self.assertIn("pnpm", merged)


class TestMergePreservesWriting(unittest.TestCase):
    def test_first_merge_keeps_every_existing_line(self):
        result = merge(HANDWRITTEN, "## Commands\n- Use pnpm.")
        for line in HANDWRITTEN.splitlines():
            if line.strip():
                self.assertIn(line, result, "lost a hand-written line: %r" % line)

    def test_first_merge_appends_rather_than_prepends(self):
        """The human's framing should still be the first thing a reader meets."""
        result = merge(HANDWRITTEN, "## Commands\n- Use pnpm.")
        self.assertLess(result.index("## Architecture"), result.index(BEGIN_MARKER))

    def test_second_merge_replaces_only_the_block(self):
        once = merge(HANDWRITTEN, "## Commands\n- Use npm.")
        twice = merge(once, "## Commands\n- Use pnpm.")
        self.assertIn("eventually consistent", twice)
        self.assertIn("@alice", twice)
        self.assertIn("pnpm", twice)
        self.assertNotIn("Use npm.", twice)

    def test_content_added_after_the_block_survives(self):
        once = merge(HANDWRITTEN, "## Commands\n- Use pnpm.")
        edited = once + "\n## Later\nAdded after the fact.\n"
        again = merge(edited, "## Commands\n- Use bun.")
        self.assertIn("Added after the fact.", again)
        self.assertIn("eventually consistent", again)

    def test_merging_is_idempotent(self):
        once = merge(HANDWRITTEN, "## Commands\n- Use pnpm.")
        twice = merge(once, "## Commands\n- Use pnpm.")
        self.assertEqual(once, twice)

    def test_exactly_one_blank_line_before_the_block(self):
        """The first merge used to leave two blank lines (markdownlint MD012)."""
        for existing in ("# Notes\nText.", "# Notes\nText.\n", "# Notes\nText.\n\n\n"):
            result = merge(existing, "## Commands\n- Use pnpm.")
            self.assertIn("Text.\n\n" + BEGIN_MARKER, result)
            self.assertNotIn("\n\n\n", result)

    def test_heading_is_not_glued_to_the_marker(self):
        result = merge("", "## Commands\n- Use pnpm.")
        self.assertTrue(result.startswith(BEGIN_MARKER + "\n\n## Commands"))
        self.assertIn("- Use pnpm.\n\n" + END_MARKER, result)

    def test_empty_file_gets_just_the_block(self):
        result = merge("", "## Commands\n- Use pnpm.")
        self.assertTrue(result.startswith(BEGIN_MARKER))
        self.assertIn("pnpm", result)

    def test_markers_are_always_present_after_merge(self):
        result = merge(HANDWRITTEN, "## Commands")
        self.assertTrue(has_markers(result))

    def test_nothing_outside_the_block_is_ever_removed(self):
        """The property that makes this safe to run on a schedule."""
        once = merge(HANDWRITTEN, "## A\n- one")
        for body in ("## B\n- two", "", "## C\n- three\n- four"):
            once = merge(once, body)
            self.assertIn("eventually consistent", once)
            self.assertIn("@alice", once)


class TestPreview(unittest.TestCase):
    def test_describes_a_first_merge(self):
        self.assertIn("preserve", preview(HANDWRITTEN, "## Commands"))

    def test_describes_a_replacement(self):
        once = merge(HANDWRITTEN, "## Commands\n- a")
        self.assertIn("replace", preview(once, "## Commands\n- b"))

    def test_counts_the_block_without_its_markers(self):
        """The generated body has no markers, so counting them in the old
        block made an unchanged length read as two lines shorter."""
        once = merge(HANDWRITTEN, "## Commands\n- a")
        self.assertIn("(2 lines -> 2)", preview(once, "## Commands\n- b"))
        self.assertIn("(2 lines -> 3)", preview(once, "## Commands\n- b\n- c"))

    def test_an_unchanged_block_is_up_to_date(self):
        once = merge(HANDWRITTEN, "## Commands\n- a")
        self.assertEqual(preview(once, "## Commands\n- a"), "already up to date")

    def test_reports_a_malformed_file_without_raising(self):
        self.assertIn("cannot merge", preview(BEGIN_MARKER, "## Commands"))


class TestMergeCLI(unittest.TestCase):
    def repo_with_handwritten_agents(self):
        fixture = FixtureRepo()
        fixture.write_json("package.json", {"name": "x"})
        fixture.write("pnpm-lock.yaml", "")
        fixture.write("AGENTS.md", HANDWRITTEN)
        self.addCleanup(fixture.cleanup)
        return fixture

    def read(self, fixture):
        with open(os.path.join(fixture.root, "AGENTS.md"), encoding="utf-8") as handle:
            return handle.read()

    def test_merge_preserves_and_adds(self):
        fixture = self.repo_with_handwritten_agents()
        target = os.path.join(fixture.root, "AGENTS.md")
        code, _out, err = run_cli(fixture.root, "--out", target, "--merge")
        self.assertEqual(code, 0)
        text = self.read(fixture)
        self.assertIn("eventually consistent", text)
        self.assertIn("pnpm", text)
        self.assertIn("preserved", err)

    def test_merge_does_not_warn_about_overwriting(self):
        fixture = self.repo_with_handwritten_agents()
        target = os.path.join(fixture.root, "AGENTS.md")
        _code, _out, err = run_cli(fixture.root, "--out", target, "--merge")
        self.assertNotIn("being replaced", err)

    def test_without_merge_the_warning_still_fires(self):
        """The destructive path must keep telling the truth about itself."""
        fixture = self.repo_with_handwritten_agents()
        target = os.path.join(fixture.root, "AGENTS.md")
        _code, _out, err = run_cli(fixture.root, "--out", target)
        self.assertIn("being replaced", err)

    def test_dry_run_writes_nothing(self):
        fixture = self.repo_with_handwritten_agents()
        target = os.path.join(fixture.root, "AGENTS.md")
        before = self.read(fixture)
        code, _out, err = run_cli(fixture.root, "--out", target, "--merge", "--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(self.read(fixture), before)
        self.assertIn("would", err)

    def test_malformed_markers_exit_two_without_writing(self):
        fixture = self.repo_with_handwritten_agents()
        target = os.path.join(fixture.root, "AGENTS.md")
        fixture.write(
            "AGENTS.md",
            "%s\nA\n%s\n%s\nB\n%s"
            % (BEGIN_MARKER, END_MARKER, BEGIN_MARKER, END_MARKER),
        )
        before = self.read(fixture)
        code, _out, err = run_cli(fixture.root, "--out", target, "--merge")
        self.assertEqual(code, 2)
        self.assertEqual(self.read(fixture), before, "wrote despite refusing")
        self.assertIn("marker", err)

    def test_merged_block_has_no_second_title(self):
        """The hand-written file already has its H1; the block is a section."""
        fixture = self.repo_with_handwritten_agents()
        target = os.path.join(fixture.root, "AGENTS.md")
        run_cli(fixture.root, "--out", target, "--merge")
        text = self.read(fixture)
        self.assertEqual(text.count("# AGENTS.md"), 1)
        self.assertNotIn("\n\n\n", text)

    def test_merging_into_a_full_generation_warns_about_the_leftovers(self):
        """A file from plain --out has no markers. Merging keeps every line —
        including the old rules, which would then never be updated. Say so."""
        fixture = self.repo_with_handwritten_agents()
        target = os.path.join(fixture.root, "AGENTS.md")
        run_cli(fixture.root, "--out", target)
        _code, _out, err = run_cli(fixture.root, "--out", target, "--merge")
        self.assertIn("earlier full generation", err)
        _code, _out, err = run_cli(fixture.root, "--out", target, "--merge")
        self.assertIn("earlier full generation", err)

    def test_merging_into_a_block_only_file_does_not_warn(self):
        fixture = self.repo_with_handwritten_agents()
        os.remove(os.path.join(fixture.root, "AGENTS.md"))
        target = os.path.join(fixture.root, "AGENTS.md")
        run_cli(fixture.root, "--out", target, "--merge")
        _code, _out, err = run_cli(fixture.root, "--out", target, "--merge")
        self.assertNotIn("warning", err)
        self.assertTrue(self.read(fixture).startswith(BEGIN_MARKER + "\n\n# AGENTS.md"))

    def test_dry_run_prints_the_merged_file(self):
        fixture = self.repo_with_handwritten_agents()
        target = os.path.join(fixture.root, "AGENTS.md")
        _code, out, _err = run_cli(
            fixture.root, "--out", target, "--merge", "--dry-run"
        )
        self.assertIn("eventually consistent", out)
        self.assertIn(BEGIN_MARKER, out)

    def test_repeated_merges_stay_identical(self):
        fixture = self.repo_with_handwritten_agents()
        target = os.path.join(fixture.root, "AGENTS.md")
        run_cli(fixture.root, "--out", target, "--merge")
        first = self.read(fixture)
        run_cli(fixture.root, "--out", target, "--merge")
        self.assertEqual(first, self.read(fixture))


class TestPlainOutOverAMergedFile(unittest.TestCase):
    """`--out` without `--merge` replaced a file that `--target` had merged
    into, silently: the generated marker inside the block made it look like
    "a previous agentsmith output", and the hand-written lines were gone."""

    def setUp(self):
        self.fixture = FixtureRepo()
        self.addCleanup(self.fixture.cleanup)
        self.fixture.write_json("package.json", {"name": "x"})
        self.fixture.write("pnpm-lock.yaml", "")
        self.target = os.path.join(self.fixture.root, "AGENTS.md")

    def contents(self):
        with open(self.target, "rb") as handle:
            return handle.read()

    def test_refuses_to_replace_hand_written_text(self):
        self.fixture.write(
            "AGENTS.md",
            "# Team notes\n\nThe billing pipeline is eventually consistent.\n"
            "Ping @alice about auth.\n",
        )
        code, _, err = run_cli(self.fixture.root, "--target", "agents")
        self.assertEqual(code, 0, err)
        merged = self.contents()
        for extra in ([], ["--dry-run"], ["--format", "json"]):
            code, out, err = run_cli(self.fixture.root, "--out", self.target, *extra)
            self.assertEqual(code, 2, err)
            self.assertTrue(err.startswith("error: "), err)
            self.assertEqual(err.count("\n"), 1, err)
            self.assertIn("hand-written text outside the agentsmith block", err)
            self.assertIn("--merge", err)
            self.assertEqual(out, "")
            self.assertEqual(self.contents(), merged)
        code, _, err = run_cli(self.fixture.root, "--out", self.target, "--merge")
        self.assertEqual(code, 0, err)

    def test_long_hand_written_text_before_the_block_is_protected_too(self):
        """The 4,000-character marker sniff missed the marker here and
        printed the generic warning, then overwrote the file anyway."""
        self.fixture.write("AGENTS.md", "Architecture notes.\n" * 400)
        run_cli(self.fixture.root, "--target", "agents")
        merged = self.contents()
        code, _, err = run_cli(self.fixture.root, "--out", self.target)
        self.assertEqual(code, 2, err)
        self.assertEqual(self.contents(), merged)

    def test_a_block_with_nothing_around_it_can_still_be_replaced(self):
        code, _, err = run_cli(self.fixture.root, "--out", self.target, "--merge")
        self.assertEqual(code, 0, err)
        code, _, err = run_cli(self.fixture.root, "--out", self.target)
        self.assertEqual(code, 0, err)
        self.assertNotIn(BEGIN_MARKER, self.contents().decode("utf-8"))

    def test_malformed_markers_are_not_replaced(self):
        self.fixture.write("AGENTS.md", "Mine.\n%s\nhalf a block\n" % BEGIN_MARKER)
        before = self.contents()
        code, _, err = run_cli(self.fixture.root, "--out", self.target)
        self.assertEqual(code, 2, err)
        self.assertIn("cannot replace", err)
        self.assertEqual(self.contents(), before)


class TestLineEndings(unittest.TestCase):
    """A CRLF file came back with LF line endings everywhere, so `git diff`
    showed every hand-written line as changed."""

    CRLF = "# Notes\r\n\r\nThe billing pipeline is eventually consistent.\r\n"

    def test_crlf_text_outside_the_block_is_kept_byte_for_byte(self):
        once = merge(self.CRLF, "## Commands\n- Use pnpm.")
        self.assertTrue(once.startswith(self.CRLF.rstrip("\r\n")))
        self.assertNotIn("\n", once.replace("\r\n", ""))  # no bare LF anywhere
        edited = once + "Ping @alice.\r\n"
        twice = merge(edited, "## Commands\n- Use bun.")
        before, _managed, after = split_managed(twice)
        self.assertEqual(before, edited[: edited.index(BEGIN_MARKER)])
        self.assertEqual(after, edited[edited.index(END_MARKER) + len(END_MARKER) :])
        self.assertEqual(merge(twice, "## Commands\n- Use bun."), twice)

    def test_mixed_endings_follow_the_majority_and_keep_the_rest(self):
        text = "one\ntwo\r\nthree\n"
        merged = merge(text, "## Commands")
        self.assertTrue(
            merged.startswith("one\ntwo\r\nthree\n\n" + BEGIN_MARKER + "\n")
        )

    def test_target_and_merge_keep_crlf_on_disk(self):
        for args in (["--target", "agents"], ["--out", "AGENTS.md", "--merge"]):
            with FixtureRepo() as fixture:
                fixture.write_json("package.json", {"name": "x"})
                fixture.write("pnpm-lock.yaml", "")
                path = os.path.join(fixture.root, "AGENTS.md")
                with open(path, "wb") as handle:
                    handle.write(self.CRLF.encode("utf-8"))
                if "--out" in args:
                    args = ["--out", path, "--merge"]
                code, _, err = run_cli(fixture.root, *args)
                self.assertEqual(code, 0, err)
                with open(path, "rb") as handle:
                    written = handle.read()
                self.assertTrue(written.startswith(self.CRLF.encode("utf-8")))
                self.assertNotIn(b"\n", written.replace(b"\r\n", b""))
                code, _, err = run_cli(fixture.root, *args)
                self.assertIn("already up to date", err)
                with open(path, "rb") as handle:
                    self.assertEqual(handle.read(), written)


if __name__ == "__main__":
    unittest.main()
