# Contributing

New detectors are the most valuable contribution. So are false-positive reports.

## The bar

**A detector must be able to find nothing.** The failure mode that would make
this tool useless is not missing a convention — it is confidently inventing one
from four files. Every detector needs at least one test proving it stays silent
on a repository that has no such convention.

**Evidence, always.** A detector never emits a bare instruction. It emits a
`Finding` carrying the rule, the evidence, and a confidence derived from how
dominant the pattern actually is. If you cannot count it, you cannot assert it.

**Use `dominant()`.** Do not hand-roll majority logic. It encodes the minimum
sample size and the confidence thresholds in one place, and those thresholds are
the reason the output is trustworthy.

**No dependencies.** Standard library only; CI fails if a `requirements.txt`
appears. This installs anywhere Python runs, with no supply chain.

**Python 3.9 compatible.** No `X | Y` unions, no `match`.

## Adding a detector

1. Create `agentsmith/detectors/<name>.py` exposing `detect(repo) -> List[Finding]`.
2. Register it in `agentsmith/detectors/__init__.py`, in the order its section
   should appear.
3. Add its section to `SECTION_ORDER` if it is new.
4. Test it against a real fixture repository — see `tests/fixtures.py`, which
   builds actual directories and actual git histories.

`tests/corpus/` holds the shapes of real public repositories in miniature
(vuejs/core, vite, python-sdk, kit, rack, ripgrep and others, each trimmed
from a pinned commit named in its header) with the output agentsmith gives
for each. A change to a detector shows up there as a diff of real-shaped
output: review it, then regenerate the golden files with
`AGENTSMITH_UPDATE_CORPUS=1 python -m unittest tests.test_corpus`. The same
suite checks that every case's own instruction files raise no contradiction
and that `--target agents` followed by `--check` exits 0.

If a detector needs to know what CI runs, use `agentsmith.ci.gate_commands`
rather than reading workflow files: it already knows which workflows run on a
change, which steps are setup, and how to follow `npm run verify` down to the
tool it runs.

```bash
python -m unittest discover -s tests -t .
python -m agentsmith .          # dogfood it
python -m agentsmith . --check
```

## Reporting a false positive

This is the most useful bug report you can file. Include the repository shape
that triggered it — the file layout, the config, the doc line — and what the
tool said. Precision is the design constraint here: a checker that cries wolf
gets deleted from CI within a week, taking its true findings with it.

Every past false positive is pinned by a test. `Node.js` read as a missing file,
a sibling repository flagged as a stale path, the bare word "yarn" in a
sentence about migrating away from it, `install.sh` living in `automation/`,
and `data/properties/<slug>/facts.toml` read literally are all in
`tests/test_drift.py` — as is the rule that a file this tool generates must
pass this tool's own `--check`.

The same goes for invented rules. If the tool asserted something the repository
does not support — a CI enforcement it never saw, a test runner named from one
file — the report is as valuable as a false positive, and the fix gets a test
asserting the claim is *not* made.

## Style

Explain *why* in comments, not *what*. The code says what it does; the comment
should say what would go wrong without it.

## Releasing

The maintainer cuts releases. For version `X.Y.Z`:

1. Set the version in `pyproject.toml` and `agentsmith/__init__.py`, give the
   CHANGELOG entry its `[X.Y.Z]` heading and date, and update `rev:` in the
   README's pre-commit example. Merge that to `main`.
2. Tag the release commit on `main` and push the tag. That starts
   `.github/workflows/release.yml`, which tests, builds and checks the
   distributions:

   ```bash
   git tag -a vX.Y.Z -m "agentsmith X.Y.Z"
   git push origin vX.Y.Z
   ```

3. Move the floating major tag to the same commit. A workflow step with
   `uses: erickdronski/agentsmith@v0` runs whatever `v0` points at, and the
   README says `@v0` follows the 0.x releases, so this step is part of every
   release:

   ```bash
   git tag -f v0 'vX.Y.Z^{}'
   git push -f origin v0
   ```

   The release workflow only starts for full version tags (`v*.*.*`), so
   this does not build or publish anything again.
4. Write the GitHub Release for `vX.Y.Z` by hand; no workflow creates it.
