# Changelog

## [Unreleased]

### Breaking

Each of these changes an exit code or an output format. The migration note
says what to do if a script depends on the old behaviour.

- `--out FILE` without `--merge` exits 2, and writes nothing, when `FILE` has
  hand-written text outside an agentsmith block or has markers that cannot
  be paired. It used to replace the whole file. To update such a file, add
  `--merge` (or use `--target agents`); to replace it, delete it first.
- `--check --format json` reports a package script the file says to run but
  the package does not define as `"kind": "contradiction"`. It was
  `"kind": "stale"` with `"severity": "error"`, while the text report already
  counted it as a contradiction. Consumers that filtered on `kind == "stale"`
  to find missing scripts should filter on the message or on
  `kind == "contradiction"`; `severity` is unchanged and is still what fails
  the run.
- An unexpected error exits 3 with a one-line message and a link for
  reporting it, instead of exiting 1 with a traceback. Exit 1 now means only
  that `--check` found drift, so a CI step can tell a crash from a
  contradiction. Ctrl-C exits 130 and prints `interrupted`. The GitHub Action
  and the pre-commit hook still fail on any non-zero code; a script that
  treated every non-zero code as drift should treat 1 as drift and 2 or 3 as
  "the check did not run".
- Flag combinations that were silently ignored now exit 2 with a one-line
  usage error: `--merge` without `--out`; `--dry-run` without `--out` or
  `--target`; `--file` or `--strict` without `--check`; `--check` with
  `--out`, `--merge`, `--dry-run` or `--explain`; `--merge` with
  `--format json`; and a `--target` with no tool name (`--target ""`). Drop
  the flag that had no effect. `--out -` now means stdout instead of a file
  named `-`.
- When `--check` cannot read the instruction file (exit 2), the message goes
  to stderr as `error: Could not read ...`, like every other error; it was
  printed on stdout without a prefix. "No instruction file found" is still
  information on stdout, and `--format json` still prints its object on
  stdout.
- `--target` exits 2 instead of 1 (with a traceback) when a target cannot be
  written, and writes none of the targets. A read-only target file is
  refused rather than replaced; make it writable to update it.

### Added

- A golden corpus in `tests/corpus/`: twelve public repositories (vuejs/core,
  vite, python-sdk, typescript-sdk, kit, zod, rack, ripgrep, flask,
  commerce, ky, cobra) rebuilt in miniature from pinned commits, with the
  expected output for each. The suite also checks that each one's own
  instruction files raise no contradiction and that a file agentsmith
  generates passes `--check`. Run against 0.3.1, every golden differs and the
  vite and typescript-sdk generated files fail their own check.
- Notes: the limits an analysis ran under (a sampled listing, a
  subdirectory, no git) and, for `--check`, what was not checked and why.
  They are printed to stderr as `note:` lines after a successful run, and are
  a `notes` list in both JSON outputs.

### Changed

- The last line of a failing `--check` report says what to do and what
  decides the exit code ("Fix the contradictions above. Stale references and
  undocumented conventions fail the run only with --strict."), instead of a
  remark about contradictions; with `--strict` it says every finding fails
  the run. The README sample is updated to match.
- `--help` ends with the exit status table: 0 success, 1 drift, 2 could not
  run, 3 internal error, 130 interrupted. The same table is in the module
  docstring and the action's comments.

- Files agentsmith creates are written with LF line endings on every
  platform; on Windows they used to get CRLF. Existing files keep their own
  line endings.

### Fixed

- Marker text quoted in prose or shown in a code example was taken as the
  managed block, and `--target` or `--merge` deleted every hand-written line
  between the two quotes. A marker now counts only on a line of its own,
  outside fenced and indented code; everything else is your text and is kept.
- A write that failed partway (a full disk, a quota, a file-size limit,
  Ctrl-C) left `--out`, `--merge` and `--target` files truncated, with
  hand-written lines lost. Files are now written to a temporary file beside
  the original and renamed over it, so a failure leaves the original exactly
  as it was. Permission bits are kept and a symlinked file stays a symlink.
- Plain `--out` over a file that `--target` or `--merge` had merged into
  deleted the hand-written text around the managed block without a warning,
  because the generated marker inside the block made the file look like an
  earlier agentsmith output. It now refuses (see Breaking).
- `--target` on a read-only `AGENTS.md`, or with a `.cursor` file where the
  directory belongs, ended in a traceback and exit 1, after writing the
  targets that came first. Every target is now checked while planning, and
  the new contents are all written beside their files before any is renamed
  into place, so a refused or failed run exits 2 with one error line and
  writes nothing at all, as the README says.
- `agentsmith >&-` (stdout closed) crashed with AttributeError, and output
  piped into a reader that stops early (`agentsmith --explain | head`) ended
  with "Exception ignored ... BrokenPipeError" and exit 120 on Python 3.12.
  Both now exit with the code the run earned: a `--check` that found a
  contradiction still exits 1 when nobody reads its report.
- On a Windows console or a Windows runner, where Python writes a pipe in
  cp1252, any `--check` finding crashed with UnicodeEncodeError, exit 1 and
  nothing on stdout, because cp1252 has no `✗` or `→`; the action's
  `python -I` ignored the usual `PYTHONUTF8` workaround. When stdout cannot
  encode them, the report now uses `x`, `!`, `-` and `->`, and any other
  character it cannot show becomes `?`. The action runs Python with
  `-X utf8`, which `-I` honours.
- Merging into a file saved with CRLF line endings converted every line to
  LF, so `git diff` showed hand-written lines as changed. The managed block
  now uses the file's own line ending and the text outside it is kept byte
  for byte.
- `--check` reported correct sentences as contradictions, the one class that
  fails CI: "Never run `npm install` here", "Install pnpm with
  `npm install -g pnpm`", "We migrated from npm to pnpm", "Users can add it
  with `yarn add x`", a question ("Does publishing use `npm run build`?"), and
  a fenced block labelled as the wrong way. A package-manager command now
  counts only as an instruction to use it: not after a negation or migration
  word in the same sentence, not when it installs a package manager or
  installs globally, not in a sentence addressed to users of the package, not
  in a question, and not in a fenced block introduced as a counter-example.
  "Run `npm install`" and "Don't forget to run `npm install`" are still
  contradictions. This also stops files generated by agentsmith from failing
  its own `--check` when CI installs npm globally (`npm i -g npm@11`).
- A Bun repository whose lockfile is `bun.lock` (Bun's default since 1.2)
  passed `--check` with "Run `npm install`", and `bun.lock` was missing from
  "Do not edit". The generator, the drift check and the "Do not edit" list
  now read one lockfile table, which also adds `npm-shrinkwrap.json`,
  `Pipfile.lock`, `pdm.lock`, `go.sum`, `pubspec.lock`, `mix.lock`,
  `Package.resolved` and `flake.lock`. `bun.lock` beside `bun.lockb` is one
  package manager, not a conflict.
- With lockfiles for two package managers, `--check` picked npm by table
  order and reported every pnpm command as a contradiction. It now follows
  `packageManager` in package.json when that names one of them, and otherwise
  checks no package-manager commands and says so in a note.
- Correct script references were reported as contradictions:
  `cd web && npm run dev` (checked against the root package.json instead of
  `web/package.json`), `bun run src/index.ts` (Bun runs files), and
  `yarn run eslint .` (yarn, pnpm and bun run a dependency's binary when no
  script has that name). A `cd dir &&` now scopes the commands after it, a
  path or source file after `bun`, `pnpm` or `yarn run` is not a script name,
  and a name that a dependency installs as a binary is accepted for those
  three. `npm run` with no such script is still a contradiction.
- `--check` read only the first 120,000 bytes of an instruction file, so a
  contradiction near the end of a long AGENTS.md passed. Instruction files,
  the files they import, and configuration files (package.json, workflows,
  pyproject.toml) are now read whole, up to 5 MB; a larger instruction file
  exits 2 and says so. Only files sampled for style are still read in part.
- Imports more than five levels deep were skipped without a word. Claude Code
  and Gemini CLI stop there too, so such a file is never read by an agent;
  `--check` now reports each one as a warning.
- At most 20 stale references were reported, and the count said 20. Every
  one is now reported and counted.
- Past 20,000 files the listing was cut alphabetically and silently: in a
  repository of `aaa/`, `mmm/` and `zzz/`, `zzz/` and its tests disappeared,
  and the output said there was no test suite. Up to 50,000 files are now
  sampled; a larger project is sampled evenly across its top-level
  directories, a note says so, and no rule claims something is absent from a
  sample.
- Running on a subdirectory (`agentsmith flask/src`) read no git history
  and claimed there was no test suite, and running outside a git repository
  dropped every history rule without a word. A subdirectory of a repository
  is now analysed with that repository's git (its files, and history
  relative to it), makes no absence claims, and says so; without git, a
  note says history-based rules were skipped.
- The README says "Below 8 observations, nothing is asserted", but the test
  detector asserted framework, location and naming from four test files,
  the per-directory naming rule from six files, and the branch-naming and
  test-structure rules from five. Every rule drawn from a sample now uses the
  one minimum of 8. A test framework named by its own configuration file
  (`vitest.config.ts`) still needs no sample.
- Test location and test files were misjudged. A test in
  `packages/client/test/client/` was "co-located" because only the first and
  the second-to-last path segments were looked at, so typescript-sdk, whose
  309 tests are all under `test/`, was told its tests are co-located; and
  every file under a test directory counted as a test, so kit's 159 tests
  were 2,582 "test files" with its fixture apps. Test files are now picked
  by name (`*.test.*`, `*.spec.*`, `test_*.py`, `*_test.go`, `spec_*.rb`,
  `*Test.java`, a `.rs` file in `tests/`, and others) when there are at
  least 8, falling back to every source file in a test directory for suites
  like mocha's `test/*.js`; a test directory at any depth makes a test
  "nested".
- A Rust crate whose unit tests are all `#[cfg(test)]` modules was told "No
  meaningful test suite was found". Such files now count as tests, and with
  8 or more the Tests section says unit tests live inside the source files.
- "Do not edit" had false entries and missing ones. Any directory named
  `migrations` was declared applied and immutable, including
  typescript-sdk's codemod sources and a `docs/migrations/` guide; now its
  files must look like migrations (numbered or timestamped names, or SQL),
  and Rails' `db/migrate/` is recognised. `.gitattributes` comments,
  `linguist-generated=false`, `-linguist-generated` and `!linguist-generated`
  were listed as generated; only `linguist-generated` and `=true` count now,
  and a lockfile is not listed twice. The Prisma and Supabase migration
  messages could never appear, because the generic entry matched first.
  Committed `vendor/`, `node_modules/`, `Pods/`, `.next/` and `dist/` (when
  it holds built files) were never listed, although the README says vendored
  code is; they are now, when git tracks them. `build/` is not, because it
  often holds hand-written build scripts.
- "Cross-directory imports use path aliases" was asserted as certain
  whenever tsconfig.json had a `paths` table, including on vuejs/core where 0
  of 150 sampled files used an alias. It is now a majority rule over files
  that import across directories, with the usual minimum of 8; `paths` keys
  that name packages (`vue`, `@vue/*`) are not aliases; and a `paths` table
  on its own gets a plain statement that tsconfig.json maps those paths.
- The Stack line counted development dependencies as the stack: `ky`, an
  HTTP client, was "Built with Express" (its test server), and zod and
  vuejs/core were "Built with Vite" (for Vitest). `dependencies` and
  `peerDependencies` are the stack; a development dependency counts only in
  an application (a private package that is not a monorepo root), when the
  build script runs it, or for TypeScript.
- "Standard commands" for other ecosystems came from a fixed table: rack,
  which tests with Minitest through rake, was told `bundle exec rspec`; a
  pure Dart package `flutter test`; a Gradle build without a wrapper
  `./gradlew build`. Ruby gets `bundle exec rspec` only with evidence of
  RSpec, otherwise `bundle exec rake` when there is a Rakefile, otherwise
  just `bundle install`; Dart gets `flutter test` only for a Flutter app;
  Gradle gets `./gradlew` only when the wrapper is committed.
- The commit-mood rule counted only subjects starting with one of a dozen
  capitalised verbs, used those as the total, and counted bots: commerce,
  whose history is as much "Fixes" and "Adds" as "Fix" and "Add", was
  "imperative, strong, 64 of 66", and 34 of flask's 62 "imperative" subjects
  were Dependabot's. Every human subject is now classified,
  case-insensitively, as imperative, past tense, third person or
  unclassified; commits by bots (Dependabot, Renovate, `[bot]` accounts and
  others) are left out of all history rules; and the samples shown are
  subjects of the winning mood.
- Rules about commits said "_(seen in 83% of files)_". The share now names
  what was counted: commits, branches, test files or files. JSON evidence
  with a share has a `unit` field.
- Every generated file ended with a legend for "Rules marked _(seen in N%
  of files)_", including files where no rule was marked. The legend now
  appears only when a rule carries a share, and no longer says "files".
- The often-changed files rule listed files changed once as "change most
  often" (in a 14-commit history, seven of eight entries, including an
  applied migration and AGENTS.md), and its per-file counts ("changed in 15
  of the last 21 commits") changed the managed block on every commit, so a
  scheduled `--merge` was never idempotent. A file is now listed only when it
  changed at least three times and at least a fifth as often as the most
  changed file, agent instruction files are never listed, the rule needs two
  such files, and the counts moved to the evidence (`--explain`). In a
  shallow clone the boundary commit, which git shows as changing every file,
  is no longer counted.
- "Undocumented convention" findings matched substrings: "Be specific in
  pull requests" counted as a mention of CI ("spe-ci-fic"), while kit's
  checklist of the exact commands CI runs, which never says "CI", was
  flagged. Topics are now matched as whole words, and a file that contains
  the commands CI runs documents CI.
- Paths a file correctly describes as absent were reported as stale: zod's
  "gitignored `.triage/` tree", `.next/`, `.venv/`, "copy
  `config.example.json` to `config.json`", "`src/legacy.ts` was deleted",
  "add new pages as `src/pages/about.tsx`". A missing path is no longer
  reported when `.gitignore` matches it, when it is a well-known output or
  environment directory, or when its sentence says it is created, copied,
  generated, ignored, deleted or new.
- A package.json that is not an object (`[]`, `"str"`, `42`) made detectors
  fail, and the failure was written into the generated file as a rule
  ("The `packaging` detector failed ... AttributeError"). Such a manifest is
  now ignored, and a detector that does fail is reported in a note on
  stderr, never in the file. Script values that are not strings are skipped
  instead of printed as `None` or a dict, a script body with a newline is
  printed on one line, and a package.json saved with a byte-order mark is
  read.
- A virtualenv with a name other than `venv`, `.venv` or `env` inside the
  repository (`python -m venv myenv`) was listed under Layout as project
  code. A directory holding `pyvenv.cfg` or `conda-meta/` is now left out,
  whatever its name.
- `--min-confidence` was applied to Markdown only: `--format json` and
  `--check` used every finding. It now applies to all three.
- `wrote FILE — N rule(s) from M detector(s)` counted rules before
  `--min-confidence` filtered them, and counted a repeated `--skip` twice.
  Both numbers now match what was written.
- `--target` in a directory with nothing to detect created an AGENTS.md
  that said so, and printed none of the note the other modes print. It now
  writes nothing and prints the note; a file that already has a managed
  block is still updated.
- The Prettier conflict sentence was ungrammatical ("config says end with
  semicolons, code uses omit semicolons in 100% of files"), and the README
  quoted a version of it the code never printed. It now reads "the config
  asks for semicolons, but 91% of files omit them", and a test rebuilds the
  README's quote from a repository and compares it word for word.
- JSX attribute values (`className="..."`) counted as double-quoted string
  literals, so a single-quote codebase with a lot of JSX could be told its
  strings use double quotes. They take double quotes whatever the string
  style (Prettier writes them that way), and are no longer counted.
- Smaller output defects: "Files in `./`" is now "Files at the repository
  root"; one matrix value reads "CI runs on node 20" rather than "a matrix
  across node 20"; two CI commands that differ only by a trailing slash
  (`$HOME/go/bin/` and `$HOME/go/bin`) are listed once; and top-level file
  counts include every project file, as `git ls-files` counts them, not only
  the sampled ones.
- Reusable workflows were not followed. A job with `uses:
  ./.github/workflows/test.yml` (or `$/.github/workflows/...`) runs that
  workflow as part of the check, but the called file, judged by its own
  `on: workflow_call`, was counted as a workflow that never gates, so on
  vuejs/core and modelcontextprotocol/python-sdk the real test suite was
  missing from the Verification section. Called workflows are now read as
  part of the gate, to any depth, with `${{ inputs.* }}` replaced where the
  caller passes a literal value. A reusable workflow from another repository
  is named rather than guessed at.
- Commands that are not checks were listed as "work is not done until they
  pass locally": vuejs/core's preview release (`pkg-pr-new publish`) and its
  autofix bot (`lint --fix`, `format`), rack's documentation deploy, the npm
  upgrade in vite's and typescript-sdk's publish workflows (as "CI sets up
  with"), and kit's diagnostics (`pnpm ls vite`, a flaky-test report). Now a
  job is left out when it publishes, deploys or pushes commits (a publish
  command, `git push`, a known release, deploy or autofix action, a GitHub
  environment, or `pages`/`packages`/`deployments: write`); a workflow that
  runs only on push to named branches is left out when pull requests are
  checked by another workflow; setup steps come only from jobs whose checks
  are listed, and not from a step that runs for some matrix cells only (kit
  unfreezes its lockfile in one vite-version cell); `pnpm ls`, `npm why` and
  `print-*` scripts are not checks; and
  `pnpm playwright install`, `pnpm runtime set` and dependency install
  scripts are setup. The evidence counts what was left out and why.
- The CI command list stopped at 12 commands without saying so, and
  workflows were read in alphabetical order, so on typescript-sdk the unit
  tests were the part cut. Workflows whose file name or `name:` marks them as
  the main checks (ci, test, check, lint, main, build, verify, validate, pr)
  are read first, the file name counting before the `name:` (so
  `conformance.yml` named "Conformance Tests" follows `main.yml`), up to 20
  commands are listed, and a longer list ends with how many more checks CI
  runs and in which workflow files. Matrix keys spelled `node_version` and
  `python_version` count as version matrices.
- "Indentation is 2 spaces _(seen in 67% of files)_" on JavaScript
  repositories that are 99-100% 2-space (vite, vuejs/core, zod, commerce,
  ai-chatbot, claude-code-action). Each file was classified by its most
  common absolute indentation width, and in nested JSX or TypeScript more
  lines sit 4 or 8 spaces deep than 2. A file's unit is now the step from
  one line to the more deeply indented line after it, ignoring template
  literals and block-comment lines, so such a repository gets "Indentation
  is 2 spaces." with no share.
- A check that names its tool only through an expression (ripgrep's
  `${{ env.CARGO }} test --workspace`) was dropped without the "read this
  workflow" pointer other unreproducible steps get. It now gets the pointer.
- Steps grouped under `parallel:` (vuejs/core runs ESLint and Prettier that
  way) were skipped. Each member of the group is now read as a step.

## [0.3.1] — 2026-11-24

- Fixed false CI failures on optional or workspace-selected npm scripts, including
  `npm run build --workspaces --if-present`. Required scripts are still checked,
  including when they pass options to the script after `--`.
- The quick start installs the tagged release, previews its changes, and preserves
  existing hand-written instructions on the first run.

## [0.3.0] — 2026-11-24

The drift check runs where teams already gate changes — a GitHub Action and a
pre-commit hook — and the rules can be written for Gemini CLI.

### Added

- A composite GitHub Action: `uses: erickdronski/agentsmith@v0` runs
  `agentsmith --check`, with optional `path`, `file`, `strict`, and
  `python-version` inputs. It installs agentsmith from the action's own
  checkout into a private virtualenv, passes inputs to the shell only as
  environment variables, and fails the job on a contradiction. CI runs it on
  this repository and on a generated repository it has to fail.
- A pre-commit hook, `agentsmith-check`, in `.pre-commit-hooks.yaml`. It
  takes no filenames and runs on every commit.
- `--target gemini` writes `GEMINI.md` with an `@./AGENTS.md` import, the form
  Gemini CLI documents, or the rules themselves when there is no AGENTS.md.
  `--check` follows the import, and finds a `GEMINI.md` that is the only
  instruction file.

### Fixed

- `--out` into a directory that did not exist (`--out docs/agents/AGENTS.md`,
  `--out .cursor/rules/x.mdc`) crashed with a FileNotFoundError traceback, and
  `--out` naming a directory with an IsADirectoryError. Missing directories
  are now created, with or without `--merge`, and `--dry-run` names the one it
  would create. A directory, a path through an existing file, or an unwritable
  location exits 2 with one line saying what to fix. A `~` the shell did not
  expand, as in a quoted `--out '~/notes/AGENTS.md'`, means the home
  directory, as it already did for the repository path, and a `~name` that
  names no home directory exits 2.
- `--check` exited 0 when the instruction file could not be read. A typo in
  `--file` in a CI configuration passed forever, and so did an AGENTS.md saved
  as UTF-16 (what Windows PowerShell 5.1's `>` writes) in the action and the
  pre-commit hook. It now exits 2 and says why, whether the file was named
  with `--file` or found, and so does an import that exists but cannot be
  read, which was reported as a missing file.
- `--help`, the "No instruction file found" message, the action's `file`
  input and the README named three of the seven files `--check` looks for.
  They now name all seven, GEMINI.md included.
- Two targets that are one file, such as a `GEMINI.md` symlinked to
  `CLAUDE.md`, were both planned, so every `--target` run rewrote the file,
  alternating between the two imports. It is now written once, by whichever
  comes first of agents, claude, cursor, copilot and gemini, and the other
  reports that it is the same file.
- Running the same `--target` command twice could change files the second
  time: the `.github/copilot-instructions.md` written by the first run was
  counted in the Layout section. Agent instruction files are no longer
  sampled as evidence of the project's conventions.
- `--out FILE --merge --dry-run` on a file with nothing to change said it
  would replace the managed block, with line counts that differed by the two
  marker lines. It now says "already up to date", as `--target` does, the
  counts leave the markers out, and without `--dry-run` such a file is not
  rewritten.
- Each file is read up to its first 120,000 bytes. When that cut fell inside
  a multi-byte character, the whole file was treated as not UTF-8 text; now
  only the cut character is dropped.
- The README's `--check` sample was wrapped by hand and left out two lines the
  command prints. It is now the command's output, verbatim, and a test fails
  if they differ.

### Changed

- The sample workflow, `.github/workflows/agentsmith.yml`, uses the action.
- The release workflow starts only for full version tags (`v*.*.*`), and the
  release procedure in CONTRIBUTING.md moves a floating `v0` tag to each 0.x
  release, the tag `uses: erickdronski/agentsmith@v0` resolves to. Moving it
  does not start another release build.
- The package metadata names its license with the SPDX expression `MIT`, and
  building from source needs setuptools 77 or later. setuptools stops
  accepting the table form it replaces after February 18, 2027, and the
  action and the pre-commit hook both build from source.

## [0.2.2] — 2026-11-20

### Fixed

- Check package scripts in the working directory recorded in generated CI
  instructions. Missing scripts now identify the relevant package manifest,
  including in workspaces with their own build and test commands.
- Preserve `CLAUDE.md` symlinks to the local `AGENTS.md` when writing targets,
  including a link whose requested `AGENTS.md` does not exist yet. Previously
  the import could overwrite the generated rules through the link.
- Refuse target paths that resolve outside the repository before writing any
  target. Keep parent-directory imports distinct from the local `AGENTS.md`.

## [0.2.1] — 2026-10-06

### Fixed

- `--check` ignores the frontmatter of a Cursor rule saved with Windows line
  endings or a byte-order mark. The file is read as raw bytes, so a
  `---\r\n` block was never recognised, and its `description:` was checked
  as if it were rules. Caught by the Windows CI job; a new test writes CRLF
  bytes explicitly so the case fails on every platform, not only on Windows.

## [0.2.0] — 2026-10-06

Precision fixes from running 0.1 against real repositories, Markdown that
passes markdownlint, and one set of rules written for every coding agent.

### Fixed: false positives in `--check`

- A bare filename is found anywhere in the project: "then a plain
  `install.sh`" names `automation/install.sh`, not a missing root file
- Placeholder paths match as globs — `<slug>`, `{name}`, `*`, `**`, `...`,
  `NNNN` — so `data/properties/<slug>/facts.toml` resolves; literal
  `[id]` route names are checked as real files before being read as templates
- Naming conventions render as `test_<name>.py`; `test_name.py` was reported
  as a missing file on output the tool had just generated
- Discovery no longer picks the `.cursor/rules` directory as a file

### Fixed: invented or wrong rules

- CI enforcement is claimed only when a push or pull-request workflow is seen
  running the tool, directly or through package scripts, Makefile targets, or
  pre-commit hooks; ESLint is a linter, Black a formatter, mypy a type checker
- Only workflows that run on push or pull request count as checks; scheduled,
  manually dispatched, and tag-only workflows are no longer "work is not done
  until these pass", and a repository with none says so
- Multi-line `run: |` steps are read; shell programs are pointed at rather than
  split into misleading "commands"
- `${{ matrix.x }}` expands against literal matrix values ("for each of
  chromium, firefox, webkit"); other expressions are omitted, not printed
- Setup steps (`npm ci`, `pip install`, `playwright install`, `apt-get
  install`) are listed apart from checks
- `continue-on-error`, `|| true`, and formatters without `--check` never count
  as enforcement
- File sampling uses git's view of the project: ignored directories and
  nested worktrees (`.claude/worktrees/`) no longer produce rules, and no
  longer exhaust the file budget before `.github/` is reached
- Hot paths count the commits actually examined and skip deleted files
- The test runner is inferred by majority across languages (one Python file
  no longer makes a Node project "unittest"); `node:test` and pytest
  configured in `pyproject.toml` or `conftest.py` are recognised
- `tox.ini` alone no longer means Flake8; Python style rules say "Python"
- Analysis inside a git worktree (where `.git` is a file) reads history
- `--dry-run` without `--merge` no longer writes the file
- The drop-in workflow installed `agentsmith` from PyPI, an unrelated package

### Features

- `--target agents,claude,cursor,copilot` writes `AGENTS.md`, `CLAUDE.md`
  (as an `@AGENTS.md` import), `.cursor/rules/agentsmith.mdc`, and
  `.github/copilot-instructions.md` through the merge machinery; all-or-nothing
  on malformed markers; `--dry-run` prints each file
- `--check` follows `@imports` and reports imports of missing files; it reads
  `.mdc` files with frontmatter skipped
- A warning when merging into a file that still holds an earlier full
  generation outside the managed block

### Changed

- Output has single blank lines between blocks (markdownlint MD012), a
  footer without nested emphasis, and no second H1 when merged into a titled
  file; the H1 follows the output file's name
- The line-length rule describes the configured value rather than claiming a
  hard limit

### Tooling

- 215 tests, up from 111; workflows parsed with a dependency-free YAML subset
  parser (`agentsmith/miniyaml.py`)

## [0.1.0] — 2026-08-14

Initial release.

### Detectors

- `packaging` — package manager from lockfiles, script commands, workspaces, stack
- `verification` — real `run:` steps from CI workflows, version matrices, hooks
- `testing` — framework, location, naming, and structure derived from the corpus
- `style` — linter configs plus committed source, including config/practice conflicts
- `layout` — top-level structure, per-directory naming, path aliases, boundaries
- `history` — commit conventions, subject mood, branch naming, churn hot spots

### Features

- `--check` drift detection with severity-based exit codes for CI
- `--explain` to include the evidence behind every rule
- `--format json` for building on top
- Refuses to assert below 8 observations or a 60% majority
- Warns rather than silently overwriting a hand-written instruction file

### Tooling

- 86 tests against real on-disk repositories with real git histories
- CI across Python 3.9–3.13, plus a job that runs the tool on itself
