# Developing the code

## Branches and releases

`main` is the only long-lived branch. Most work should be merged directly to here, but you could
consider a project branch for longer and/or riskier work.

Releases are git tags on `main` (`v1.0.0`, `v1.1.0`, ...). Ideally, production always runs on a release tag.

Branch naming convention:
`<your name>/<issue number>-name-of-feature` e.g. `jeremy/123-low-freq`

Merge PRs with a merge commit, so that history is kept.

## Versioning

We use [semantic versioning](https://semver.org). The version lives in `pyproject.toml` (and is mirrored
in `uv.lock`).

### In every PR

Follow the instructions in the PR template.

Don't change the version number in a feature PR, it causes conflicts between concurrent PRs. Version change happens in the release PR (below).

### Making a release

1. Branch off `main` (e.g. `release/1.1.0`).
2. Look at the impact of everything under `## Unreleased` in the changelog; the highest impact decides the bump.
3. Run `uv version --bump major|minor|patch` (this updates both `pyproject.toml` and `uv.lock`).
4. In `CHANGELOG.md`, rename `## Unreleased` to `## [x.y.z] - YYYY-MM-DD` and start a fresh, empty `## Unreleased` above it.
   Record the PIXL and private queries commits (as pinned in `.github/workflows/pytest.yml`)
   and the Emap version that this release was tested with.
5. Open a PR to `main`; follow normal approval/merge process.
6. Tag the merge commit and push the tag.
   ```
   git switch main && git pull
   git tag -a vx.y.z -m "<changelog section>"
   git push origin vx.y.z
   ```
7. Deploy the tag to production (`git checkout vx.y.z`); see [deployment](deployment.md).

## Code style

Please run the [`pre-commit` command](https://pre-commit.com) from the
PROJECT_ROOT directory before committing any code. This will run automatic code
formatting and check python style and type hints.

```
git add <your files>
pre-commit run
git commit -m <what you changed>
```

Alternatively you can use pre-commit (the tool) to install a git pre-commit hook
which runs the suite of linters and code formatters before every commit.

```
ls .git/hooks | grep -v .sample # just to check what is installed already
pre-commit install  # invoke the tool
ls .git/hooks | grep -v .sample # should now see a new pre-commit hook
```

At the moment, we're using:

- [`ruff` and `ruff-format`](https://docs.astral.sh/ruff/) for python code formatting,
- [`mypy`](https://mypy.readthedocs.io/en/stable/) for static type checking,
- [`docformatter`](https://github.com/PyCQA/docformatter) to format docstrings.
If you want to run them individually you can do so with:

```
pre-commit run ruff-format --all
```

for example. This should be equivalent to just running the tool standalone:

```
ruff-format api/
```

Noting that pre-commit handles some arguments for you (so it's probably better
to use that for consistency).

### Problems with pre-commit?

If the linters are flagging false positives, you can remove them or comment them
out in [the configuration](../.pre-commit-config.yaml). If you've accidentally
commited something that is failing the linting step in CI, you can fix this
with:

```
git pull # just to be sure
pre-commit run --all
git add -u
git commit -m "Making pre-commit pass."
git push
```

## Dev tips

`waveform-exporter` normally runs via cron once per 24 hours. This is not very convenient for dev!
You can either set the cron frequency to every minute (`* * * * *`) and bring up the service in
the normal way, or manually run the one-shot command below when required.

```
# make sure hasher is up first
docker compose up -d waveform-hasher
# run
docker compose run --build --entrypoint /app/exporter-scripts/scheduled-script.sh waveform-exporter
```

## Testing

Even though we are largely running in docker, you may wish to let your IDE have access to a venv for running tests in.

Create the venv in the parent of the repo root and activate it (example for macOS/Linux shown, Windows can differ).
```
uv venv --python=3.13
source .venv/bin/activate
```

From the repo root, install the software and its deps:
```
uv pip install -e '.[dev]'
```

Some tests run in Docker and require the hasher to be configured with dev key vault credentials, which
it likely already is if you've followed the steps in [azure and hasher setup](azure_hashing.md) .

The tests bring up temporary containers as needed, so you don't need to manually pre-start
any containers to make the tests work, and they shouldn't interfere with anything you might already have running.

When these tests run on GitHub Actions, they use GitHub Secrets to get the creds for the dev key vault.

Run tests with:
```
pytest
```

## Manual hash lookup

Use `docker ps` to find the ephemeral port of the hasher you are running locally. It should only be listening on
127.0.0.1.

Use curl to send it HTTP requests as below. Don't forget the prefix "csn:" that indicates what type of value you
want to hash.

```bash
# example port 32801
curl 'http://localhost:32801/hash?project_slug=waveform-exporter&message=csn:SECRET_CSN_1235'
ea2fda353f54926ae9d43fbc0ff4253912c250a137e9bd38bed860abacfe03ef
```
