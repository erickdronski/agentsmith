"""Smoke tests that execute the package the way a user does.

The unit suites import `main()` directly, which never runs the
`if __name__ == "__main__":` block. A real bug once lived exactly there — an
automated fix appended `from exc` to `raise SystemExit(main())`, referencing
a name that does not exist at module scope. Every test passed; running the
command would have raised NameError.

So these run the entry points as subprocesses. They are slow relative to the
rest of the suite and they cover the one path nothing else does.
"""

import json
import os
import re
import shlex
import subprocess
import sys
import unittest

import agentsmith

from .fixtures import FixtureRepo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestEntryPoints(unittest.TestCase):
    def run_module(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "agentsmith", *args],
            capture_output=True,
            text=True,
            timeout=120,
        )

    def test_module_executes_as_main(self):
        result = self.run_module("--version")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("agentsmith", result.stdout + result.stderr)

    def test_version_matches_the_package_metadata(self):
        """`--version` and pyproject.toml are two copies of one fact, and the
        kind of thing a release bumps in one place and forgets in the other."""
        with open(os.path.join(ROOT, "pyproject.toml"), encoding="utf-8") as handle:
            declared = re.search(r'^version = "([^"]+)"', handle.read(), re.M).group(1)
        self.assertEqual(agentsmith.__version__, declared)
        result = self.run_module("--version")
        self.assertIn(declared, result.stdout + result.stderr)

    def test_help_executes_as_main(self):
        result = self.run_module("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("usage", (result.stdout + result.stderr).lower())

    def test_help_survives_a_windows_console_encoding(self):
        """Windows pipes `--help` through cp1252; one arrow in a help string
        raises UnicodeEncodeError there and nowhere else."""
        from agentsmith.cli import build_parser

        build_parser().format_help().encode("cp1252")

    def test_no_warnings_on_import(self):
        """A SyntaxWarning from an invalid escape would surface here."""
        result = subprocess.run(
            [sys.executable, "-W", "error::SyntaxWarning", "-c", "import agentsmith"],
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


class TestProcessBoundary(unittest.TestCase):
    """Exit 1 means "the instructions contradict the repository", and only
    that. A crash used to exit 1 too, with a traceback, so in CI it read as
    drift; a closed stdout or a reader that stopped early crashed."""

    def setUp(self):
        self.fixture = FixtureRepo()
        self.addCleanup(self.fixture.cleanup)
        self.fixture.write_json("package.json", {"name": "x"})
        self.fixture.write("pnpm-lock.yaml", "")
        self.fixture.write("AGENTS.md", "Run `npm install` first.\n")

    def run_with_stdout(self, stdout, *args):
        return subprocess.run(
            [sys.executable, "-m", "agentsmith", self.fixture.root, *args],
            stdout=stdout,
            stderr=subprocess.PIPE,
            text=True,
            timeout=120,
            cwd=ROOT,
            env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
        )

    def assert_no_traceback(self, result):
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("Exception ignored", result.stderr)

    def test_a_reader_that_went_away_is_not_an_error(self):
        for args, expected in (([], 0), (["--explain"], 0), (["--check"], 1)):
            read, write = os.pipe()
            os.close(read)  # nobody will read: the first write fails with EPIPE
            try:
                result = self.run_with_stdout(write, *args)
            finally:
                os.close(write)
            self.assertEqual(result.returncode, expected, (args, result.stderr))
            self.assert_no_traceback(result)

    @unittest.skipIf(os.name == "nt", "closing a descriptor with >&- is POSIX")
    def test_a_closed_stdout_keeps_the_exit_code(self):
        for args, expected in (([], 0), (["--check"], 1)):
            quoted = [shlex.quote(sys.executable), "-m", "agentsmith"]
            command = " ".join([*quoted, shlex.quote(self.fixture.root), *args, ">&-"])
            result = subprocess.run(
                command,
                shell=True,
                stderr=subprocess.PIPE,
                text=True,
                timeout=120,
                cwd=ROOT,
            )
            self.assertEqual(result.returncode, expected, result.stderr)
            self.assert_no_traceback(result)

    def test_json_check_output_still_parses(self):
        result = self.run_with_stdout(subprocess.PIPE, "--check", "--format", "json")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)["errors"], 1)


if __name__ == "__main__":
    unittest.main()
