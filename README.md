# agentsmith

Derive coding-agent instructions from repository evidence and detect drift as
the codebase changes.

[![CI](https://github.com/erickdronski/agentsmith/actions/workflows/ci.yml/badge.svg)](https://github.com/erickdronski/agentsmith/actions/workflows/ci.yml)
[![MIT license](https://img.shields.io/badge/license-MIT-101828)](LICENSE)

[Install](#try-it) · [Instruction preview](#which-instructions-apply) · [Drift detection](#drift-detection) ·
[Supported agents](#one-set-of-rules-every-agent---target) ·
[Evidence and limits](#evidence-and-limits)

`agentsmith` derives coding-agent instructions from a repository's code,
configuration, and Git history. It records the evidence behind each rule and
checks existing instructions for drift as the repository changes.

Use it to keep package-manager commands, test conventions, generated-file
boundaries, and CI guidance aligned across the tools your team uses. Mechanical
rules can be regenerated while hand-written architectural guidance stays intact.

| Capability | Practical use |
|---|---|
| Generate instructions | Create an evidence-backed starting point for `AGENTS.md` |
| Trace instructions | See which files apply to a service and which rule takes precedence |
| Check drift | Catch contradictory commands and stale references during review or CI |
| Preserve team knowledge | Merge generated rules without replacing hand-written sections |
| Support multiple agents | Write formats for Claude Code, Gemini CLI, Cursor, Copilot, and `AGENTS.md` readers |

The tool runs locally without an LLM or runtime dependencies. Generated rules
still need review: observable conventions cannot explain architectural intent.

## Try it

Open the repository you want to check. Activate a Python 3.9+ virtual
environment and install the tagged release with Git available on your PATH.

```bash
python -m pip install "git+https://github.com/erickdronski/agentsmith@v0.4.0"
agentsmith --explain                  # inspect the evidence behind each rule
agentsmith --effective .              # compare five clients without writing files
agentsmith --target agents --dry-run  # preview the proposed AGENTS.md
agentsmith --target agents            # create or update its managed section
agentsmith --check                    # compare the instructions with the repository
```

Installing from git is the supported path today — this is not on PyPI yet, and
the obvious name there belongs to an unrelated project, so `pip install agentsmith`
would get you someone else's package. When it is published the distribution
name will be `agentsmith-md`.

No API key or configuration file is required. Analysis runs offline; files are
written only when an output option is supplied. Use `--dry-run` to preview changes.

<details>
<summary>Try a passing and failing check in a temporary project</summary>

Run this Python example in the same environment. It creates a project in a
temporary folder, checks the generated instructions, removes the build script,
and checks again.

```python
from pathlib import Path
import subprocess
import tempfile

with tempfile.TemporaryDirectory() as folder:
    manifest = Path(folder) / "package.json"
    manifest.write_text('{"scripts":{"build":"tsc","test":"vitest"}}', encoding="utf-8")
    subprocess.run(["agentsmith", folder, "--target", "agents"], check=True)
    subprocess.run(["agentsmith", folder, "--check"], check=True)
    manifest.write_text('{"scripts":{"test":"vitest"}}', encoding="utf-8")
    result = subprocess.run(["agentsmith", folder, "--check"])
    assert result.returncode == 1
```

The first check passes. The second names the missing `build` script and lists
`test` as an available script. Neither script is executed.

</details>

Real output, from a React Native codebase (an excerpt — Stack, Layout, and
part of the history section are cut for length):

```markdown
## Commands

- Use `npm` for all dependency operations.

- Use the package scripts rather than invoking tools directly:

  - `npm run start` — expo start
  - `npm run test` — vitest run
  - `npm run lint` — expo lint --no-cache
  - `npm run typecheck` — tsc --noEmit

## Verification

- No GitHub Actions workflow here runs on push or pull request — all 9 are scheduled, manually dispatched, or tag-triggered. Do not assume CI will catch a broken change.

## Tests

- Tests run under `vitest`.

- Tests live in a top-level `tests/` directory.

- Test files are named `<name>.test.<ext>`.

- Tests are grouped in `describe()` blocks.

## Code style

- ESLint (linter) is configured in `eslint.config.js`. Run `npm run lint` before finishing.

- String literals use single quotes.

- Statements end with semicolons.

- Indentation is 2 spaces. _(seen in 69% of files)_

## Git and history

- These files change most often, so they are the ones most likely to conflict with concurrent work. Re-read them before editing rather than working from memory:

  - `docs/HANDOFF.md` — changed in 158 of the last 300 commits
  - `src/app/product/[id].tsx` — changed in 30 of the last 300 commits

## Do not edit

- Do not hand-edit these:

  - `package-lock.json` — regenerate through the package manager, never hand-edit
  - `supabase/migrations/` — Applied migrations are immutable — add a new one instead of editing an existing file
```

Note the rule marked _(seen in 69% of files)_. That is a tendency, not a law,
and the file says so. A rule backed by 69% and a rule backed by 100% are
different information, and flattening them into the same confident sentence is
how instruction files start lying.

Note the Verification section, too. This repository has nine workflows, and
version 0.1 took the commands of a manually dispatched release job and wrote
"CI runs these commands. Work is not done until they pass locally" — a
sentence that reads like every other generated rule and was false. Only
workflows that run on push or pull request count as checks now, and when none
do, the file says that instead.

## Which instructions apply?

A repository can use pnpm at the root and npm inside an API service. Someone
updates `services/api/AGENTS.md`, yet Codex keeps following the older command.
Use `--effective` to see which file to edit.

```bash
# From a clone, run a disposable example with two package managers.
python examples/inspect_workspace.py

# For your own project, supply the repository root and an existing directory inside it.
agentsmith . --effective services/api/src
agentsmith . --effective services/api/src --format json --strict
```

In the [example](examples/inspect_workspace.py), the nearest lockfile belongs to
npm. The Codex section shows why changing the service's regular file had no effect.

```text
- expected · AGENTS.md — Project instructions
- expected · services/api/AGENTS.override.md — Directory override
- shadowed · services/api/AGENTS.md — services/api/AGENTS.override.md takes this directory's slot
```

The override applies only at that directory level. Claude Code and Gemini CLI
still import the service's regular `AGENTS.md`. Move the shared instruction to
a file each client reads or update the override too. Use `--check --file` to
audit individual documents separately.

| Tool | What the preview looks for |
|---|---|
| [Codex](https://developers.openai.com/codex/guides/agents-md/) | Root to working directory, one file per level, override before regular file, default 32 KiB project budget |
| [Claude Code](https://code.claude.com/docs/en/memory) | Parent and local Claude files, imports, path-scoped rules and the default `AGENTS.md` fallback on 2.1.277+ when supported |
| [Cursor](https://cursor.com/docs/context/rules) | Agent window project rules with `alwaysApply`, conditional rules, and nested `AGENTS.md` scope |
| [Copilot coding agent](https://docs.github.com/en/copilot/how-tos/copilot-on-github/customize-copilot/add-custom-instructions/add-repository-instructions) | Repository-wide instructions, nearest `AGENTS.md` precedence and path-specific candidates |
| [Gemini CLI](https://geminicli.com/docs/cli/gemini-md/) | Workspace and ancestor `GEMINI.md` files, including [relative imports](https://geminicli.com/docs/reference/memport/) |

**What the result means.** This read-only preview models default discovery
inside the supplied root. It reports paths and reasons without printing
instruction bodies or contacting an agent. `conditional` means another fact
such as a file match, client setting or manual selection is needed. Use the
client to verify custom settings, external approvals, additional roots,
on-demand context and what was actually loaded. Lockfiles are evidence of
package-manager usage. They cannot establish a team's intended policy.

Only simple relative Markdown imports such as `@guide.md` or `@./docs/rules.md`
are traced, up to four hops for Claude and five for Gemini. Absolute paths,
names with spaces and non-Markdown imports are outside this model. The preview
skips links outside the repository. It inspects up to 1 MiB per file and 256 import references per tool.
`--strict` exits 1 for missing imports, blocked or unreadable sources,
truncation and inspection limits. Expected overrides and conditional rules are
informational. An invalid directory or conflicting command exits 2. Use
`--check --file AGENTS.md` if a file must exist.

## Drift detection

Generating the file once is a convenience. Keeping it true is the actual
problem.

```bash
agentsmith --check
```

```
Checked AGENTS.md against the repository.

✗ AGENTS.md says to use `npm` (found 'npm install'), but this repository's lockfile is pnpm-lock.yaml. An agent following this will produce a divergent dependency tree.
    → Replace `npm` commands with `pnpm`.
✗ AGENTS.md tells the reader to run `verify`, but package.json defines no such script.
    → Available scripts: build, test
· AGENTS.md does not mention which paths must not be hand-edited, which this repository has a clear convention for.
    → Run `agentsmith` to see the detected rule.

2 contradiction(s), 0 stale reference(s), 1 undocumented convention(s).

Contradictions are the ones that cause damage: an agent will follow them confidently into a wall.
```

Exit code 1 signals a contradiction or missing required script. Add `--strict`
to fail on warnings and undocumented conventions too. Auto-discovery exits 0
if there is no instruction file. Use `agentsmith --check --file AGENTS.md`
to require that specific file in CI. An absent explicit file or unreadable file
exits 2.

The checker recognizes generated manager rules,
compares commands marked `(in …)` with the nearest lockfile and manifest, and
warns on conflicting managers. Both [`bun.lock` and `bun.lockb`](https://bun.sh/docs/pm/lockfile)
identify Bun. It checks each instruction file and import in full up to 1 MiB.
Larger documents exit 2.

Default checks cover a subset of commands, paths, and conventions. Changes
to arbitrary prose, implementation details, and the bodies of existing scripts
still need review.

### GitHub Action

```yaml
- uses: actions/checkout@v4
  with:
    fetch-depth: 0
- uses: erickdronski/agentsmith@v0
```

The action installs agentsmith from its own checkout, so the tag you name is
the code that runs, into a private virtualenv that leaves the job's Python
alone. It then runs `agentsmith --check`, and a contradiction fails the job.
Inputs reach the shell only as environment variables, never pasted into the
script, so a value cannot run as a command. `fetch-depth: 0` matters:
`actions/checkout` fetches a single commit by default, and the commit
convention `--check` looks for is derived from git history. A ready-made
workflow is in
[`.github/workflows/agentsmith.yml`](.github/workflows/agentsmith.yml).

| Input | Default | Effect |
|---|---|---|
| `path` | `.` | repository to check |
| `file` | the first that exists of `AGENTS.md`, `CLAUDE.md`, `.claude/CLAUDE.md`, `.github/copilot-instructions.md`, `.cursorrules`, `.cursor/rules/agentsmith.mdc`, `GEMINI.md` | instruction file to check (`--file`); the step fails if a named file does not exist, or if the file checked, or one it imports, cannot be read |
| `strict` | `false` | `true` also fails on stale references and undocumented conventions |
| `python-version` | `3.12` | Python that runs agentsmith, 3.9 or newer |

`@v0` follows the 0.x releases: each release moves the `v0` tag to its own
commit ([CONTRIBUTING.md](CONTRIBUTING.md#releasing) lists the steps).
`@v0.4.0` pins one release. Without the action, install from the repository and
run the check yourself:

```yaml
- run: python -m pip install "git+https://github.com/erickdronski/agentsmith@v0.4.0"
- run: agentsmith --check
```

### pre-commit

```yaml
# .pre-commit-config.yaml
repos:
  - repo: https://github.com/erickdronski/agentsmith
    rev: v0.4.0
    hooks:
      - id: agentsmith-check
        # args: [--file, CLAUDE.md]   or   args: [--strict]
```

pre-commit installs the hook from the tagged repository with pip, so it does
not wait on a PyPI release. The hook checks the whole repository on every
commit, whichever files are staged.

**Precision is the whole design.** A drift checker that cries wolf gets deleted
from CI within a week, taking its true findings with it. So contradictions are
the only class that fails a build; stale references warn; undocumented
conventions are informational. And the checker deliberately declines to guess —
it will not flag `` `Node.js` `` as a missing file, or `` `../sibling-repo/` ``
as a broken path, or the word "yarn" in a sentence about migrating away from it.

A reference is read the way its author meant it, in order: the literal path
first; then, for a bare filename like `` `install.sh` ``, the same name anywhere
in the project; then, for a template like
`` `data/properties/<slug>/facts.toml` `` (or `{name}`, `*`, `**`, `...`,
`NNNN`), a glob. Bracketed names such as `` `src/app/product/[id].tsx` `` are
real files in Next.js and expo-router, so they are only treated as templates
after the literal path fails. A file that genuinely is not there anymore is
still reported. Each of those is a test in
[`tests/test_drift.py`](tests/test_drift.py), and so is the rule that a file
this tool generates must pass this tool's own check.

For npm scripts, the checker skips optional invocations (`--if-present`) and
commands that select packages with `--workspace`, `--workspaces`, or
`--prefix`. Their success does not require the script in the current manifest.

`--check` reads what the agent actually reads. A `CLAUDE.md` that is just
`@AGENTS.md`, or a `GEMINI.md` that is just `@./AGENTS.md`, is checked through
the import (an import of a missing file is reported), and
`--file .cursor/rules/x.mdc` skips the frontmatter. When the file, or a file it
imports, exists but cannot be read as UTF-8 text, `--check` exits 2 rather than
passing; Windows PowerShell 5.1's `>` writes UTF-16, for example.

## What it detects

| Section | Derived from |
|---------|-------------|
| **Stack** | Dependencies, ecosystem marker files, `requires-python` |
| **Commands** | Lockfiles, `packageManager`, package scripts, workspaces |
| **Verification** | The commands in CI workflows that run on push or pull request — setup steps kept apart from checks, `${{ matrix.* }}` values expanded — plus version matrices and commit hooks |
| **Tests** | Framework config, where test files actually live, how they are named, `describe()` vs bare `test()` |
| **Code style** | Linter, formatter, and type-checker configs, whether CI actually runs them, **and the committed source** — including when the two disagree |
| **Layout** | Top-level structure, file naming per directory, path aliases |
| **Git and history** | Commit conventions with real type and scope lists, subject mood, branch naming, most-churned files |
| **Do not edit** | Migrations, generated output, vendored code, lockfiles, `linguist-generated` |

Two of those are worth calling out.

**Config versus practice.** Most tools read your Prettier config and stop. This
one also reads your source, and reports the gap:

> Prettier is configured (`.prettierrc`), but the committed code does not match
> it: config says semicolons, code omits them in 91% of files. Match the
> committed code and raise the discrepancy — it usually means the formatter is
> not wired into CI.

**Churn as a warning.** The files that change in 60% of commits are the ones an
agent is most likely to conflict on. Nobody writes that down, and it is
computable in one `git log`.

## Evidence and limits

The failure mode that would make this tool useless is not missing a convention.
It is confidently inventing one from four files.

So:

- **Sampled conventions** generally require at least eight observations and
  a 60% majority. Direct evidence, such as a lockfile or a version in a
  manifest, can support a rule on its own.
- **Nothing generic is ever added.** No "write clean code", no "add tests". If
  the detectors found nothing about testing, there is no Tests section. Padding
  a generated file with filler trains readers to skim it, which destroys the
  value of the specific rules sitting next to the filler.
- **Sampling excludes known generated and vendored paths**, including
  `node_modules`. Review any custom output directories in the evidence.
- **In a Git checkout, samples include tracked and unignored untracked files.** A gitignored
  test-artifacts directory, or a Claude Code worktree under
  `.claude/worktrees/` holding a second copy of the repository, is not the
  project, and counting it once produced rules about another checkout's
  migrations.
- **CI enforcement is never assumed.** "CI will reject this" is only written
  when a workflow that runs on push or pull request is seen running the tool —
  directly, or through `npm run verify` → `npm run lint` → `eslint .` — in a
  step that can fail the build. A configured linter CI never runs is described
  as configured, with the command to run it, and nothing more. A formatter
  only counts as enforced in check mode, because `black .` in CI rewrites files
  and exits 0. A nightly cron job and a manual release button are not merge
  gates, and their commands are never listed as checks.
- **It will not silently overwrite a hand-written file.** If `AGENTS.md` exists
  without the generated marker, you get a warning naming what is being replaced.

## Keep your own writing: `--merge`

Existing instruction files often contain architectural decisions that cannot
be inferred from source. `--merge` preserves those sections while updating
the mechanical rules this tool can derive.

```bash
agentsmith --out AGENTS.md --merge
```

Generated rules go inside a marked block. **Everything outside it is preserved** when the managed block is updated:

```markdown
## Architecture
The billing pipeline is eventually consistent. Never assume a write is
readable in the same request.            <- yours, permanently

<!-- agentsmith:begin -->
## Commands
- Use `pnpm` for all dependency operations.   <- regenerated each run
<!-- agentsmith:end -->

## Review notes
Ping @alice on anything touching auth.  <- yours, permanently
```

The split is the point. Mechanical facts — package manager, test layout, CI
commands, generated paths — go stale constantly and are exactly what this tool
derives. Architectural knowledge is what no tool can see, and what is worth
protecting.

A file with no markers keeps all its content and gains the block at the end.
Merging is idempotent, so it is safe on a schedule or in a pre-commit hook. Use
`--dry-run` to see what would change first. If the markers are ever malformed,
it **refuses and writes nothing** rather than guessing which text is yours.

Merged into a file that already has a title, the block adds no title of its
own. A file written earlier by plain `--out` (generated, but without the
markers) gets a warning on merge: its old rules sit outside the block and would
otherwise never be updated again.

## One set of rules, every agent: `--target`

A team is rarely on one tool. Claude Code reads `CLAUDE.md`, Gemini CLI reads
`GEMINI.md`, Cursor reads `.cursor/rules/*.mdc`, Copilot reads
`.github/copilot-instructions.md` — and five hand-maintained copies of the same
rules drift apart, which is the problem this tool exists to remove.

```bash
agentsmith --target agents,claude,cursor,copilot,gemini --dry-run   # show, write nothing
agentsmith --target agents,claude,cursor,copilot,gemini
```

| Target | Writes | What goes in it |
|---|---|---|
| `agents` (default file) | `AGENTS.md` | the generated rules |
| `claude` | `CLAUDE.md` | an `@AGENTS.md` import, so Claude Code reads the same file instead of a copy. Without an AGENTS.md (existing or requested in the same run) the rules go in directly — an import of a missing file would be a broken instruction |
| `cursor` | `.cursor/rules/agentsmith.mdc` | the rules, after `description:` / `alwaysApply: true` frontmatter |
| `copilot` | `.github/copilot-instructions.md` | the rules, as [repository-wide instructions](https://docs.github.com/en/copilot/how-tos/copilot-on-github/customize-copilot/add-custom-instructions/add-repository-instructions) |
| `gemini` | `GEMINI.md` | an `@./AGENTS.md` import: GEMINI.md is Gemini CLI's [default context file](https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/gemini-md.md), and `@./` is the [import form it documents](https://github.com/google-gemini/gemini-cli/blob/main/docs/reference/memport.md). Without an AGENTS.md the rules go in directly, as for `claude` |

Windsurf has no target of its own. Its rules page,
docs.windsurf.com/windsurf/cascade/memories, now redirects to
[docs.devin.ai/desktop/cascade/memories](https://docs.devin.ai/desktop/cascade/memories),
which reads a root `AGENTS.md` as an always-on rule and lists `.windsurf/rules/`
as a legacy location, so `--target agents` already reaches it.

Every target goes through the same marker/merge machinery as `--merge`:
generated content lives between the markers, and **everything outside them is
never touched** — your existing `CLAUDE.md` keeps every line and gains the
import. A `CLAUDE.md` or `GEMINI.md` that already imports the local
`AGENTS.md`, or is a symlink to it, is left alone. An import of `../AGENTS.md`
remains separate from the local file. Two targets that are the same file, such
as a `GEMINI.md` symlinked to `CLAUDE.md`, are written once, by the target
listed first in the table above. All
targets are planned before any is written, so if one file has malformed
markers the run refuses and **writes nothing at all**. Running it again
changes nothing.

`--target` writes each tool's file at its conventional path inside the analyzed
repository. A target that resolves outside the repository through a symlink
stops the entire run before any target is written. `--out` writes one file you
name, anywhere. They cannot be combined.
To keep the extra files honest in CI, check them by name:

```bash
agentsmith --check --file .cursor/rules/agentsmith.mdc
```

## Use it as a starting point, not an oracle

The generated file is a floor, not a ceiling. It captures what is mechanically
observable — commands, layout, naming, boundaries — which is most of what agents
get wrong and none of what makes your project interesting.

The right workflow is: generate it, then add the things no tool can see. Why the
architecture is the way it is. Which abstractions are load-bearing. What the
last person who touched the payment code wishes they had known. Then keep
`--check` in CI so the mechanical half never rots underneath the hand-written
half.

## Options

```
agentsmith [path]
  --out, -o FILE        write to one file instead of stdout, creating missing
                        directories
  --merge               with --out, rewrite only the managed block
  --target TOOL         agents, claude, cursor, copilot, gemini; repeatable or
                        comma-separated; always merges; not with --out
  --dry-run             with --out or --target, print what would be written
                        and write nothing
  --format {markdown,json}
  --explain             include evidence for every rule, as collapsible detail
  --effective DIR       preview instruction files from a directory inside the repo
  --check               report drift in an existing instruction file
  --file FILE           which file to check (default: AGENTS.md, CLAUDE.md, ...);
                        @imports are followed, .mdc frontmatter is skipped;
                        exits 2 if the file cannot be read
  --strict              fail on all drift warnings or instruction preview issues
  --min-confidence {certain,strong,likely,weak}
  --skip DETECTOR       skip a detector; repeatable
```

`--format json` emits every finding with its full evidence, for building your
own tooling on top.

## Testing

```bash
python -m unittest discover -s tests -t .
```

Detectors are tested against real repositories built on disk, including real git
histories — testing them against mocks would test the mocks. Roughly half the
suite asserts that a detector finds *nothing*, because restraint is the property
that makes the output trustworthy.

## Related

Part of a set of small, standalone tools for working with coding agents:

| Tool | Job |
|---|---|
| [contexttest](https://github.com/erickdronski/contexttest) | A/B tests whether an AGENTS.md change actually helps |
| [gtm-skills](https://github.com/erickdronski/gtm-skills) | Go-to-market skills for agents, on a tested arithmetic engine |

## License

MIT.
