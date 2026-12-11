"""Build a disposable workspace and explain the rules seen by each agent.

Run from the checkout root with Python 3.9+ or use an installed agentsmith.
Pass --format json for a machine-readable report. No agent account is needed.
"""

import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

FILES = {
    "pnpm-lock.yaml": "lockfileVersion: '9.0'\n",
    "AGENTS.md": "Use pnpm at the repository root.\n",
    "CLAUDE.md": "@AGENTS.md\n",
    "GEMINI.md": "@./AGENTS.md\n",
    ".cursor/rules/team.mdc": "---\nalwaysApply: true\n---\nRun the local tests.\n",
    ".github/copilot-instructions.md": "Check the local lockfile before installing.\n",
    ".github/instructions/api.instructions.md": (
        '---\napplyTo: "services/api/**/*.ts"\n---\nKeep the public API stable.\n'
    ),
    "services/api/package-lock.json": '{"lockfileVersion": 3}\n',
    "services/api/AGENTS.md": "Use npm in the API service.\n",
    "services/api/AGENTS.override.md": "Run npm ci and npm test in this service.\n",
    "services/api/CLAUDE.md": "@AGENTS.md\n",
    "services/api/GEMINI.md": "@./AGENTS.md\n",
    "services/api/src/index.ts": "export const ready = true;\n",
}


def main() -> int:
    """Use the public command with the root and working directory separated."""
    with TemporaryDirectory(prefix="agentsmith-example-") as folder:
        for name, text in FILES.items():
            path = Path(folder) / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_text(text, encoding="utf-8")
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "agentsmith",
                folder,
                "--effective",
                "services/api/src",
                *sys.argv[1:],
            ],
            check=False,
        ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
