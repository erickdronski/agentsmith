"""Golden output for the shapes of real repositories.

Every false rule an audit found on fourteen public repositories came from a
shape the unit fixtures never had: a reusable workflow, a publish job that
runs on push to main, an autofix bot, a codemod with a `migrations/`
directory, Dependabot in the history. Each file in `tests/corpus/` rebuilds
one such repository in miniature: the files that decide the output, trimmed
from the upstream repository at a pinned commit (named in the case's
header), plus a history where the history matters. Nothing is cloned; the
suite stays offline.

Three things are checked for every case:

* the generated Markdown equals `<case>.expected.md`, so any change to a
  detector shows up as a reviewable diff of real-shaped output;
* every instruction file the repository already has passes `--check` with
  no contradiction (they are correct files, so a contradiction is a false
  alarm);
* after `--target agents`, `--check` exits 0: a file this tool writes must
  pass this tool's check.

After an intended change to the output, regenerate the golden files and
review the diff:

    AGENTSMITH_UPDATE_CORPUS=1 python -m unittest tests.test_corpus

Case format: `#` comment lines, then sections. `>>> file <path>` starts a
file whose content is every line up to the next `>>>` line. `>>> commits`
starts lines of `author | subject`, committed in order after an initial
commit of all the files.
"""

import os
import unittest

from agentsmith.drift import AGENT_FILES

from .fixtures import FixtureRepo
from .test_cli import run_cli

CORPUS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "corpus")
UPDATE = os.environ.get("AGENTSMITH_UPDATE_CORPUS") == "1"


def load(path):
    """(files, commits) of a case file."""
    files = {}
    commits = []
    section = None
    lines = []

    def close():
        if section and section != "commits":
            files[section] = "".join(lines)

    with open(path, encoding="utf-8") as handle:
        for line in handle:
            if line.startswith(">>> "):
                close()
                lines = []
                command = line[4:].strip()
                if command == "commits":
                    section = "commits"
                elif command.startswith("file "):
                    section = command[5:].strip()
                else:
                    raise ValueError("%s: unknown section %r" % (path, command))
                continue
            if section is None:
                continue  # the header
            if section == "commits":
                if line.strip():
                    author, _, subject = line.partition("|")
                    commits.append((author.strip(), subject.strip()))
            else:
                lines.append(line)
    close()
    return files, commits


def build(path):
    """A FixtureRepo holding the case, committed."""
    files, commits = load(path)
    fixture = FixtureRepo(git=True)
    for relative, content in files.items():
        fixture.write(relative, content)
    fixture._git("add", "-A")
    fixture._git("commit", "-q", "-m", "Initial commit", "--no-verify")
    for author, subject in commits:
        fixture._git(
            "commit",
            "-q",
            "--allow-empty",
            "--no-verify",
            "-m",
            subject,
            "--author",
            "%s <corpus@example.com>" % author,
        )
    return fixture


def cases():
    return sorted(
        name[: -len(".case")] for name in os.listdir(CORPUS) if name.endswith(".case")
    )


class TestCorpus(unittest.TestCase):
    """The read-only checks share one build of each case."""

    @classmethod
    def setUpClass(cls):
        cls.fixtures = {
            name: build(os.path.join(CORPUS, name + ".case")) for name in cases()
        }

    @classmethod
    def tearDownClass(cls):
        for fixture in cls.fixtures.values():
            fixture.cleanup()

    def test_the_corpus_is_not_empty(self):
        self.assertGreaterEqual(len(self.fixtures), 10)

    def test_every_case_matches_its_golden_output(self):
        for name, fixture in self.fixtures.items():
            with self.subTest(case=name):
                code, out, err = run_cli(fixture.root)
                self.assertEqual(code, 0, err)
                golden = os.path.join(CORPUS, name + ".expected.md")
                if UPDATE:
                    with open(golden, "w", encoding="utf-8", newline="\n") as handle:
                        handle.write(out)
                with open(golden, encoding="utf-8") as handle:
                    self.assertEqual(out, handle.read())

    def test_hand_written_instruction_files_raise_no_false_contradiction(self):
        checked = 0
        for name, fixture in self.fixtures.items():
            for relative in AGENT_FILES:
                if not os.path.isfile(os.path.join(fixture.root, relative)):
                    continue
                with self.subTest(case=name, file=relative):
                    checked += 1
                    code, out, err = run_cli(
                        fixture.root, "--check", "--file", relative
                    )
                    self.assertEqual(code, 0, out + err)
                    self.assertNotIn("\u2717", out)
        self.assertGreaterEqual(checked, 5)

    def test_generated_rules_pass_their_own_check(self):
        # Writes files, so each case gets a fresh build.
        for name in cases():
            with self.subTest(case=name):
                fixture = build(os.path.join(CORPUS, name + ".case"))
                self.addCleanup(fixture.cleanup)
                code, _, err = run_cli(fixture.root, "--target", "agents")
                self.assertEqual(code, 0, err)
                code, out, err = run_cli(fixture.root, "--check")
                self.assertEqual(code, 0, out + err)


if __name__ == "__main__":
    unittest.main()
