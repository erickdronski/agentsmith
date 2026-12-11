"""Exercise the published inspection command against real nested directories."""

import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from agentsmith.drift import MAX_INSTRUCTION_BYTES
from agentsmith.effective import CODEX_BUDGET, effective

from .fixtures import FixtureRepo
from .test_cli import run_cli


class TestEffective(unittest.TestCase):
    def setUp(self):
        self.fx = FixtureRepo()
        self.addCleanup(self.fx.cleanup)
        self.fx.write("svc/src/app.ts")
        self.root = Path(self.fx.root)

    def files(self, tool, cwd="svc/src"):
        return effective(self.fx.repo(), cwd)["tools"][tool]["files"]

    def statuses(self, tool, cwd="svc/src"):
        return [(f["path"], f["status"]) for f in self.files(tool, cwd)]

    def test_empty_tree_and_siblings_do_not_invent_guidance(self):
        self.fx.write("other/AGENTS.md", "Sibling").write(
            "svc/src/test/CLAUDE.md", "Later"
        )
        result = effective(self.fx.repo(), "svc/src")
        self.assertEqual(
            set(result["tools"]), {"codex", "claude", "cursor", "copilot", "gemini"}
        )
        self.assertTrue(all(not t["files"] for t in result["tools"].values()))
        self.assertTrue(
            all(
                t["documentation"].startswith("https://")
                for t in result["tools"].values()
            )
        )
        self.assertEqual(result["issues"], 0)

    def test_codex_override_takes_one_slot_and_parent_is_preserved(self):
        self.fx.write_many(
            [
                "AGENTS.md",
                "svc/AGENTS.md",
                "svc/AGENTS.override.md",
                "svc/src/AGENTS.md",
            ],
            "Rule",
        )
        self.assertEqual(
            self.statuses("codex"),
            [
                ("AGENTS.md", "expected"),
                ("svc/AGENTS.override.md", "expected"),
                ("svc/AGENTS.md", "shadowed"),
                ("svc/src/AGENTS.md", "expected"),
            ],
        )
        self.assertEqual(self.statuses("codex", "."), [("AGENTS.md", "expected")])

    def test_budget_is_shared_and_counts_utf8_bytes(self):
        self.fx.write("AGENTS.md", "é" * (CODEX_BUDGET // 2 - 1))
        self.fx.write("svc/AGENTS.md", "abc").write("svc/src/AGENTS.md", "end")
        files = self.files("codex")
        self.assertEqual([f.get("included_bytes") for f in files], [None, 2, 0])
        self.assertEqual(
            [f["status"] for f in files], ["expected", "truncated", "truncated"]
        )
        self.assertEqual(
            run_cli(self.fx.root, "--effective", "svc/src", "--strict")[0], 1
        )

    def test_empty_override_does_not_promise_a_fallback(self):
        self.fx.write("svc/AGENTS.override.md", " \n").write("svc/AGENTS.md", "Read me")
        self.assertEqual(
            self.statuses("codex"),
            [("svc/AGENTS.override.md", "empty"), ("svc/AGENTS.md", "conditional")],
        )

    def test_claude_fallback_is_decided_on_full_path(self):
        self.fx.write_many(
            ["AGENTS.md", "svc/.claude/AGENTS.md", "svc/AGENTS.override.md"], "Rule"
        )
        self.fx.write(".claude/rules/common.md", "Common")
        self.assertEqual(
            self.statuses("claude"),
            [
                ("AGENTS.md", "expected"),
                ("svc/.claude/AGENTS.md", "expected"),
                (".claude/rules/common.md", "expected"),
            ],
        )
        self.fx.write("svc/src/CLAUDE.local.md", "Local")
        self.assertEqual(
            self.statuses("claude"),
            [
                ("svc/src/CLAUDE.local.md", "expected"),
                ("AGENTS.md", "shadowed"),
                ("svc/.claude/AGENTS.md", "shadowed"),
                (".claude/rules/common.md", "expected"),
            ],
        )

    def test_imports_resolve_relative_to_the_file_and_break_cycles(self):
        self.fx.write("CLAUDE.md", "@AGENTS.md").write("AGENTS.md", "@CLAUDE.md")
        self.fx.write("svc/.claude/CLAUDE.md", "@../guide.md")
        self.fx.write("svc/guide.md", "Some instructions").write(
            "svc/CLAUDE.local.md", "Personal"
        )
        self.assertEqual(
            self.statuses("claude"),
            [
                ("CLAUDE.md", "expected"),
                ("AGENTS.md", "expected"),
                ("CLAUDE.md", "repeat"),
                ("svc/.claude/CLAUDE.md", "expected"),
                ("svc/guide.md", "expected"),
                ("svc/CLAUDE.local.md", "expected"),
            ],
        )
        self.assertEqual(self.statuses("codex"), [("AGENTS.md", "expected")])

    def test_claude_scoped_rules_are_conditional(self):
        self.fx.write(
            ".claude/rules/nested/spec.md", "---\npaths:\n  - '*.ts'\n---\n@missing.md"
        )
        self.assertEqual(
            self.statuses("claude"), [(".claude/rules/nested/spec.md", "conditional")]
        )

    def test_wide_import_graph_is_bounded_and_reported(self):
        self.fx.write("CLAUDE.md", "@first.md @second.md @third.md")
        self.fx.write_many(["first.md", "second.md", "third.md"], "Rule")
        with patch("agentsmith.effective.MAX_IMPORTS", 2):
            self.assertEqual(
                self.statuses("claude"),
                [
                    ("CLAUDE.md", "expected"),
                    ("first.md", "expected"),
                    ("second.md", "expected"),
                    ("CLAUDE.md", "limit"),
                ],
            )

    def test_duplicate_rule_keys_do_not_imply_always_on(self):
        self.fx.write(
            ".cursor/rules/api.mdc",
            "---\nalwaysApply: true\nalwaysApply: false\n---\nRule",
        )
        self.assertEqual(
            self.statuses("cursor"), [(".cursor/rules/api.mdc", "conditional")]
        )

    def test_different_import_limits_and_unavailable_import(self):
        self.fx.write_many(["CLAUDE.md", "GEMINI.md"], "@./1.md")
        for i in range(1, 5):
            self.fx.write(f"{i}.md", f"@./{i + 1}.md")
        self.assertEqual(self.statuses("claude")[-1], ("5.md", "limit"))
        self.assertEqual(self.statuses("gemini")[-1], ("5.md", "missing"))

    def test_skip_fences_inline_examples_and_unterminated_code(self):
        self.fx.write(
            "GEMINI.md",
            (
                "See `@literal.md`, also ``@inline.md``\n"
                "~~~text\n@hidden.md\n~~~\n@./real.md\n```text\n@unfinished.md"
            ),
        )
        self.fx.write("real.md", "Rule")
        self.assertEqual(
            self.statuses("gemini"),
            [("GEMINI.md", "expected"), ("real.md", "expected")],
        )

    def test_copilot_keeps_global_guidance_and_nearest_precedence(self):
        self.fx.write_many(
            [
                ".github/copilot-instructions.md",
                "AGENTS.md",
                "svc/AGENTS.md",
                ".github/instructions/web.instructions.md",
                ".github/instructions/ignore.md",
            ],
            "Rule",
        )
        self.assertEqual(
            self.statuses("copilot"),
            [
                (".github/copilot-instructions.md", "expected"),
                ("AGENTS.md", "lower priority"),
                ("svc/AGENTS.md", "expected"),
                (".github/instructions/web.instructions.md", "conditional"),
            ],
        )

    def test_cursor_qualifies_manual_scoped_and_nested_rules(self):
        self.fx.write_many(["AGENTS.md", "svc/AGENTS.md"], "rule")
        self.fx.write(
            ".cursor/rules/a.mdc",
            "\ufeff---\nalwaysApply: true\nglobs: '*.py'\n---\nRule",
        )
        self.fx.write(
            ".cursor/rules/b.mdc", "---\nalwaysApply: false\nglobs: '*.py'\n---\nRule"
        )
        self.fx.write(".cursor/rules/c.mdc", "---\nalwaysApply: true\nRule")
        self.fx.write(".cursor/rules/d.mdc", "Example\nalwaysApply: true")
        self.fx.write(".cursor/rules/e.md", "Ignored")
        self.fx.write("svc/.cursor/rules/sub.mdc", "---\nalwaysApply: true\n---\nRule")
        self.assertEqual(
            self.statuses("cursor"),
            [
                ("AGENTS.md", "expected"),
                ("svc/AGENTS.md", "conditional"),
                (".cursor/rules/a.mdc", "expected"),
                (".cursor/rules/b.mdc", "conditional"),
                (".cursor/rules/c.mdc", "conditional"),
                (".cursor/rules/d.mdc", "conditional"),
                ("svc/.cursor/rules/sub.mdc", "conditional"),
            ],
        )

    def test_nearest_and_ambiguous_lockfiles_are_visible(self):
        self.fx.write_many(
            ["pnpm-lock.yaml", "svc/package-lock.json", "svc/bun.lock", "svc/bun.lockb"]
        )
        result = effective(self.fx.repo(), "svc/src")
        self.assertEqual(
            [x["managers"] for x in result["lockfile_evidence"]],
            [["pnpm"], ["bun", "npm"]],
        )
        code, out, err = run_cli(self.fx.root, "--effective", "svc/src")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Nearest lockfiles", out)
        self.assertIn("ambiguous", out)

    def test_relative_escape_and_missing_import_are_issues(self):
        self.fx.write("CLAUDE.md", "@../outside.md\n@broken.md")
        self.assertEqual(
            self.statuses("claude")[-2:],
            [("../outside.md", "blocked"), ("broken.md", "missing")],
        )
        args = [self.fx.root, "--effective", ".", "--format", "json"]
        self.assertEqual(run_cli(*args)[0], 0)
        code, out, err = run_cli(*args, "--strict")
        self.assertEqual((code, err, json.loads(out)["issues"]), (1, "", 2))

    def test_external_symlinks_are_not_read_or_entered(self):
        other = FixtureRepo()
        self.addCleanup(other.cleanup)
        other.write("agent.md", "@leak.md").write("rules/a.mdc", "Rule")
        try:
            (self.root / "CLAUDE.md").symlink_to(Path(other.root) / "agent.md")
            (self.root / ".cursor").mkdir()
            (self.root / ".cursor/rules").symlink_to(
                Path(other.root) / "rules", target_is_directory=True
            )
        except (OSError, NotImplementedError) as exc:
            self.skipTest(str(exc))
        self.assertEqual(self.statuses("claude"), [("CLAUDE.md", "blocked")])
        self.assertEqual(self.statuses("cursor"), [(".cursor/rules", "blocked")])
        self.assertEqual(run_cli(self.fx.root, "--effective", ".cursor/rules")[0], 2)

    def test_unreadable_oversize_and_binary_files_are_not_silent(self):
        (self.root / "CLAUDE.md").write_bytes(b"\xff")
        self.fx.write("GEMINI.md", "x" * (MAX_INSTRUCTION_BYTES + 1))
        self.fx.write("AGENTS.md", "\0")
        self.assertEqual(self.statuses("claude")[0], ("CLAUDE.md", "unreadable"))
        self.assertEqual(self.statuses("gemini"), [("GEMINI.md", "limit")])
        self.assertEqual(self.statuses("codex"), [("AGENTS.md", "unreadable")])

    def test_read_only_json_has_no_file_contents_or_host_paths(self):
        self.fx.write("svc/AGENTS.md", "Private details")
        with patch("agentsmith.cli.run_all", side_effect=AssertionError):
            code, out, err = run_cli(
                self.fx.root, "--effective", "svc/src", "--format", "json"
            )
        self.assertEqual((code, err), (0, ""))
        self.assertNotIn("Private details", out)
        self.assertNotIn(self.fx.root, out)
        self.assertEqual(json.loads(out)["working_directory"], "svc/src")
        self.assertFalse((self.root / "AGENTS.md").exists())

    def test_does_not_accept_writes_check_flags_or_invalid_roots(self):
        for flag in (
            ["--target", "agents"],
            ["--out", str(self.root / "out")],
            ["--check"],
            ["--skip", "layout"],
            ["--file", "AGENTS.md"],
        ):
            with self.subTest(flag=flag):
                self.assertEqual(run_cli(self.fx.root, "--effective", ".", *flag)[0], 2)
        self.assertFalse((self.root / "out").exists())
        self.assertFalse((self.root / "AGENTS.md").exists())
        for path in ("..", "svc/src/app.ts", "missing", ""):
            with self.subTest(path=path):
                self.assertEqual(run_cli(self.fx.root, "--effective", path)[0], 2)

    def test_all_generated_targets_have_an_effective_source(self):
        self.fx.write_json("package.json", {"scripts": {"test": "vitest"}})
        code, _, err = run_cli(
            self.fx.root, "--target", "agents,claude,cursor,copilot,gemini"
        )
        self.assertEqual(code, 0, err)
        report = effective(self.fx.repo(), "svc/src")
        self.assertEqual(report["issues"], 0)
        for client, result in report["tools"].items():
            self.assertTrue(
                any(row["status"] == "expected" for row in result["files"]), client
            )

    def test_documented_example_runs_with_all_five_tools(self):
        root = Path(__file__).resolve().parents[1]
        proc = subprocess.run(
            [
                sys.executable,
                "examples/inspect_workspace.py",
                "--strict",
                "--format",
                "json",
            ],
            cwd=root,
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=True,
        )
        report = json.loads(proc.stdout)
        self.assertEqual(report["working_directory"], "services/api/src")
        self.assertEqual(report["issues"], 0)
        self.assertEqual(report["lockfile_evidence"][-1]["managers"], ["npm"])
        self.assertEqual(len(report["tools"]), 5)
        self.assertIn(
            "shadowed", [f["status"] for f in report["tools"]["codex"]["files"]]
        )
