# Development

See [Contributing](contributing/index.md) for how to contribute, including the
Python guidelines; this page describes the development setup, the checks, the
documentation and the releases.

Development needs Python 3.13 or later and [uv](https://docs.astral.sh/uv/),
and [Helm](https://helm.sh/) for the tests of the chart (skipped without
it). To set up a development environment with the versions of the lock
(`uv.lock`, see [Dependencies](#dependencies)), as CI does, and run the
checks that CI runs:

```bash
uv sync --locked --extra dev  # the app, with the dev dependencies, in `.venv`
source .venv/bin/activate  # or `activate.fish` etc.
pre-commit install  # run the checks on every commit
pre-commit run --all-files  # ruff, mypy, semgrep, ast-grep, actionlint
pre-commit run --all-files --hook-stage manual gitleaks-all  # secrets
helm dependency build deployment  # the library chart, for the chart tests
pytest
```

Instead of activating `.venv`, commands can be run with `uv run` (e.g.,
`uv run pytest`). `pip install -e ".[dev]"` also works, but installs the
newest versions
in the ranges of `pyproject.toml` instead of the locked ones, so its results
can differ from CI's.

The tests need no database: they use an in-memory one
([mongomock](https://github.com/mongomock/mongomock)). CI also runs them
against MongoDB 7.0; to do so locally, set `MONGODB_TEST_URI` to a
single-node MongoDB without other data, one per test run (the tests drop its
database `serviceStore` before each test, and refuse to start if it exists),
e.g.:

```bash
docker run -d --rm --name mongodb-test -p 127.0.0.1:27017:27017 mongo:7.0
MONGODB_TEST_URI=mongodb://localhost:27017 pytest
docker stop mongodb-test
```

CI's smoke test runs the app with Docker Compose and checks it as deployed
(job `smoke` of `.github/workflows/ci.yml`). Among others, it checks that
fetches of service info work in the image: `scripts/smoke_tls.py` checks that
their TLS settings have the system's CA certificates, and fetches from a TLS
server of its own, with a test CA, over a verified connection; without the
test CA, or for another host name, the settings must refuse the server's
certificate. `pytest` runs
it on the host, with the host's CA certificates. To run it in a running app
(`docker compose up -d`):

```bash
docker compose exec -T cloud-registry python - < scripts/smoke_tls.py
```

To try changes in the running app, rebuild it with
`docker compose up --build -d` (see [Getting started](getting-started.md)).
`python -m cloud_registry.app` runs the app with Flask's development server
instead of Gunicorn (see [Server](configuration.md#server)); it needs a
MongoDB at `db.host` of the config.

Run `pre-commit` in the environment with the dev dependencies: the mypy and
ast-grep hooks use the installed packages. The first run sets up the other
hooks, which takes a few minutes.

The checks are configured in
[`.pre-commit-config.yaml`](https://github.com/elixir-cloud-aai/cloud-registry/blob/dev/.pre-commit-config.yaml)
and
[`pyproject.toml`](https://github.com/elixir-cloud-aai/cloud-registry/blob/dev/pyproject.toml).
Project-specific rules are in `.semgrep/` (security, shared with FOCA and
the other FOCA apps) and `.ast-grep/` (anti-patterns such as HTTP status
codes as strings or calls of the root logger), each with tests.
[actionlint](https://github.com/rhysd/actionlint) checks the workflows in
`.github/workflows/`, and their shell scripts with
[ShellCheck](https://www.shellcheck.net/) if it is installed (as on
GitHub-hosted runners, so CI may find more than a local run without it). To
suppress a false positive, add a comment with the reason to the line:
`# noqa: <code>` (ruff), `# type: ignore[<code>]` (mypy),
`# nosemgrep: <rule-id>`, `# ast-grep-ignore: <rule-id>` or
`# gitleaks:allow`.

## Dependencies

The dependencies are declared, with version ranges, in `pyproject.toml`
(which installs of the package, e.g., the development environment, use) and
locked in `uv.lock`, with exact versions and hashes, by
[uv](https://docs.astral.sh/uv/) (also a dev dependency, so that the lock
pins the version of uv that CI uses). CI's lint, test, chart and docs jobs
install the locked versions, checked against their hashes
(`uv sync --locked`, with uv of a pinned `astral-sh/setup-uv`, at the
version of the lock), so that Dependabot's pull requests, which change only
the lock, are tested on the versions they lock. The app itself is installed
editable there, built with build requirements from the package index (not
the lock), as `pip install -e` does; those jobs hold no publishing
credentials.
The image build installs the locked runtime dependencies only
(`uv export --frozen --no-dev --no-emit-project`, which leaves out the
extras, then `uv pip install --system --require-hashes --only-binary :all:
--no-deps`, see the `Dockerfile`), so
two builds of the same commit get the same packages, and a new release of a
dependency gets into the image only through a reviewed change of the lock.
The build requirements of the app (`build-system.requires`), with which the
image build builds the app's wheel, are locked the same way, as the
dependency group `build-system`, and installed from the lock with hash
checks, too; the wheel is built without network, so the image build
downloads nothing that isn't hash-checked. The image contains no pip and no
uv: the FOCA base image has no pip, and uv is mounted from a stage pinned by
digest into the steps that use it, which the smoke test of CI checks (step
"Check that image has no installer"). CI derives the version of dev images
with them, installed the same way (exported by the uv image of the
`Dockerfile`, pinned by digest), so that no job that holds publishing
credentials installs a package without hash checks (the tests check
this). Keep the group and `build-system.requires` the same (the tests
fail if they differ).
After adding, removing or changing a dependency in `pyproject.toml`, update
the lock and commit both:

```bash
uv lock  # the versions that satisfy the new ranges, others are kept
uv lock --upgrade-package <name>  # a newer version of one package
uv lock --check  # what CI checks: the lock matches `pyproject.toml`
```

Dependabot updates `pyproject.toml` and `uv.lock` together, including the
`build-system` group (`uv` entry of `.github/dependabot.yml`), and the image
of uv that the `Dockerfile` and CI use (`docker` entry). The lock also pins
FOCA, and the image build fails unless the base image has exactly the
locked FOCA, so FOCA is updated by hand, in the base image and the lock
together (`uv lock --upgrade-package foca`); Dependabot ignores FOCA in both
entries.

## Documentation

This documentation is built with [MkDocs](https://www.mkdocs.org/) and
[Material for MkDocs](https://squidfunk.github.io/mkdocs-material/), from
`docs/` and
[`mkdocs.yml`](https://github.com/elixir-cloud-aai/cloud-registry/blob/dev/mkdocs.yml),
by Read the Docs (configured in
[`.readthedocs.yaml`](https://github.com/elixir-cloud-aai/cloud-registry/blob/dev/.readthedocs.yaml))
and in CI; warnings, e.g., of broken links, fail the build. The [API
reference](reference.md) is generated from the docstrings with
[mkdocstrings](https://mkdocstrings.github.io/). To build it locally, or serve
it with live reloading, in the dev environment set up as above, with the
locked docs dependencies too (as CI does; `uv sync` removes the extras
that it isn't given, so `dev` stays in the command; Read the Docs installs
the `docs` extra with pip, from the ranges of `pyproject.toml`):

```bash
uv sync --locked --extra dev --extra docs
mkdocs build --strict  # into `site/`, ignored by Git
mkdocs serve
```

Parts of the docs are kept elsewhere, so that they are written only once: the
introduction and the quick start of the home and getting started pages are
sections of `README.md` (between `--8<-- [start:<name>]` and
`--8<-- [end:<name>]` comments), and the [deployment page](deployment.md) is
the README of the Helm chart (`deployment/README.md`), which `docs/hooks.py`
includes, with its links to pages of the docs (`../docs/<page>.md`) and other
files of the repository adapted.

## Versioning and releases

The project adopts the [semantic versioning](https://semver.org/) scheme for
versioning. Currently the service is in beta stage, so the API may change
without further notice.

The version is only stored in Git tags (`vX.Y.Z`): the package version is
derived from them (via
[setuptools-scm](https://setuptools-scm.readthedocs.io/)), and the service
info reports it. Builds without Git metadata, such as local Docker builds
(e.g., with Docker Compose), report `0.0.0.dev0`; the workflows pass the
version to the image build. Images on Docker Hub
(`elixircloud/cloud-registry`) are tagged:

- `X.Y.Z`: release `X.Y.Z`; `latest`: the highest stable release (not an
  alpha, beta or release candidate) on `main`;
- `dev`: the latest commit on `dev`; `sha-<commit>`: commit `<commit>` on
  `dev` (full SHA), to deploy a fixed commit.

The current release version is taken from one source, so that a release
doesn't need to bump it in many places: the release tag and, on `dev`, the
`version` in `CITATION.cff` (set before tagging, see below; from then on, the
latest docs show the upcoming version). The docs and the chart's README
(`deployment/README.md`) write it as a placeholder, `version` in double curly
braces with a space inside each pair, and the chart version (e.g.,
`1.2.3-rc1` for `1.2.3rc1`, as in the names of the packaged charts) as
`chart_version` in the same braces (`VARIABLE` and `CHART_VARIABLE` in
`scripts/chart_readme.py`; this page can't show them, as they would be
replaced), also in commands and links. The docs hooks (`docs/hooks.py`)
replace them with the version of `CITATION.cff`, and
`scripts/chart_readme.py` with the release version when the chart is
packaged; files read on GitHub (e.g., `deployment/README.md`) show the
placeholders, and sections of `README.md` included as snippets can't use
them. Comments, templates and tests use placeholders (e.g., `1.2.3`) and
refer to sections by anchor (e.g., `deployment/README.md#to-app-version-040`).
`tests/test_version_mentions.py` fails if the current release version is
mentioned as a release of the app (as a tag, image or chart, or as "release"
or "version" in prose; not, e.g., as the version of a dependency) anywhere
else than in `CITATION.cff`, `docs/releases/`, the tests of the release
tooling, links to the notes and assets of a release, and migration headings
(e.g., "From versions before X"), which are about that release itself.

Features and fixes are merged into `dev`. Branch `main` only ever moves
forward to commits on `dev` that are released. First, shortly before the
release, set its version and date in the citation metadata, which Zenodo
archives with each release, and merge the change into `dev` together with
the release's curated notes (`docs/releases/X.Y.Z.md`, see below; the CI job
"Release readiness" fails on `dev` without them); each version, also each
pre-release (e.g., `X.Y.Zrc1`), needs its own such change:

```bash
python scripts/citation.py set X.Y.Z  # date: today (UTC), or --date YYYY-MM-DD
```

Then, to release version `X.Y.Z` from commit `<sha>` on `dev` (with that
change), after CI passed for it:

```bash
git switch --detach <sha>
# The release workflow's checks that need no tag
python scripts/release_version.py outputs vX.Y.Z
python scripts/citation.py check X.Y.Z
python scripts/check_release_pins.py
python scripts/release_notes.py check docs/releases/X.Y.Z.md
readme="$(mktemp -d)/README.md" && cp deployment/README.md "${readme}"
python scripts/chart_readme.py "${readme}" vX.Y.Z  # links of the chart
git push origin <sha>:main  # fails unless it is a fast-forward
git tag -s vX.Y.Z <sha> -m "vX.Y.Z"
git push origin vX.Y.Z
```

Tags can't be moved or deleted (see the repository settings below), and the
release workflow checks the tagged commit, so a check that fails after the
tag is pushed fails again on re-runs: the release then needs a new patch
version, with its own citation metadata and notes. Run these checks before
tagging, therefore. The CI job "Release readiness" runs the pin and
the notes checks, too, for the version in `CITATION.cff` while it has no
tag (or its tag is on the checked commit): on pull requests and in
forks (which often lack upstream's later tags) as warnings, on pushes to
`dev` as errors, which fail the CI run that the release workflow requires
for the release commit. The image scan of the release workflow can still fail
after the tag, for example, on a vulnerability published since CI last scanned
the image; the remedy is the same.

The tag must be annotated and signed (`git tag -s`), with a key that GitHub can
verify (added to the tagger's GitHub account). The [release
workflow](https://github.com/elixir-cloud-aai/cloud-registry/blob/dev/.github/workflows/release.yml),
triggered by the tag, checks the release with the shared action
[`check-release`](https://github.com/elixir-cloud-aai/.github/tree/main/actions/check-release)
of the organization: that GitHub verified the tag's signature, that the
tag's commit is on `main` and its `CITATION.cff` has the release version and
a date that is not in the future, and that the [CI
workflow](https://github.com/elixir-cloud-aai/cloud-registry/blob/dev/.github/workflows/ci.yml)
passed for it (a run for the push of the commit to `dev`; if CI hasn't
finished or failed, re-run the release workflow once it passed). It also
checks the curated notes (see below) and that the tag has no GitHub release
yet, all before it builds anything. It packages
the Helm chart with the release version as `version` and `appVersion` (the
default image tag). In the packaged README, links to the latest docs and to
files on branch `dev` point to the release (`/en/vX.Y.Z/`, `blob/vX.Y.Z/`);
the release fails if any link to a version that moves is left
(`scripts/chart_readme.py`). The README in the repository is unchanged.
After approval in the `release` environment, it builds
the image and pushes it by digest (untagged, with SBOM and provenance
attestations) and checks that the app reports the release version; it then
scans exactly that digest for vulnerabilities, in a job without credentials.
After a second approval in the `release` environment (once the scan passed),
the job "Release image" checks that the chart it downloads is the one it
packaged (a single file with the name and SHA-256 recorded when packaging)
and that the image tag `X.Y.Z` doesn't exist yet or points to the same digest
(for example, when failed jobs are re-run). It then attests the build
provenance of the scanned digest and signs it (see
[Verifying images and charts](operations.md#verifying-images-and-charts)),
attests and signs the chart, and tags exactly that image `X.Y.Z` (and
`latest`, if it is the highest stable release on `main`).

Last, the job "Publish release" creates the GitHub release with the chart
(`.tgz`), its Sigstore bundle (`.tgz.sigstore.json`), both checked against
the SHA-256 recorded when they were made, and the release notes (see below).
It uses the organization's shared action
[`publish-release`](https://github.com/elixir-cloud-aai/.github/tree/main/actions/publish-release),
needs no approval, and has neither secrets nor the signing identity, only the
permission to write to the repository. Releases are immutable (see the
repository settings below): once published, their assets can't be added,
replaced or deleted. The action therefore creates the release as a draft,
uploads the assets and publishes it last.

If a job fails for a passing reason (for example, a registry that doesn't
answer), re-run the failed jobs: they reuse the image digest and the chart. If
"Publish release" reports a draft that an earlier attempt left, delete the
draft first; if the release exists already, the job passes only if it has the
same notes, flags and assets. Re-running all jobs builds a new image, so it
works only until the image is tagged; after that, only a new patch version
helps.

Add curated notes to the [changelog](changelog.md) in `mkdocs.yml` (`nav`;
the docs build fails otherwise), and refer to pages of the docs by name
rather than by relative links, which don't work in GitHub releases. No
packages are published to PyPI. Tags of alpha, beta and release candidate versions (e.g., `vX.Y.Zrc1`,
also `aN` and `bN`) get chart version `X.Y.Z-rc1` (or `-aN`, `-bN`) and never
update the `latest` image. These and, until 1.0.0, all other releases are
GitHub pre-releases (never marked as the latest release). Images of commits
on `dev` are published by the CI workflow (environment `dev-images`).

After tagging the image (once the job "Release image" has passed; it doesn't
wait for the GitHub release), the workflow registers the image `X.Y.Z`, with
the release tag, at [Pubgrade](https://github.com/elixir-cloud-aai/Pubgrade)
(`POST /repositories/{id}/builds`, through Pubgrade's action
[`actions/notify`](https://github.com/elixir-cloud-aai/Pubgrade/tree/344a58adc1c871135f86c404eb33ed91011886ad/actions/notify)),
which notifies the deployments that subscribed to upgrades. Pre-releases
(e.g., `X.Y.Zrc1`) and patch releases of older versions are registered
too, and a subscription to all tags (`*`) gets them: deployments filter
them with the options of their
[Pubgrade-Sidecar](https://github.com/elixir-cloud-aai/Pubgrade-Sidecar)
(allowed tags, refusing downgrades). The action
masks the token and retries a request only if it never reached Pubgrade, so
that one run registers the build at most once; re-running the job registers
it again. This needs Pubgrade's publish mode
([#33](https://github.com/elixir-cloud-aai/Pubgrade/issues/33)) and these
settings:

| Setting | Kind | Where | Meaning |
| --- | --- | --- | --- |
| `PUBGRADE_URL` | Variable | Organization (or repository) | Base URL of the Pubgrade API, with `https://` |
| `PUBGRADE_REPOSITORY_ID` | Variable | Repository | The identifier from registering the repository in Pubgrade. Switches the notification on, together with `PUBGRADE_URL`. |
| `PUBGRADE_TOKEN` | Secret | The `release` environment | The access token from registering the repository in Pubgrade |

`PUBGRADE_URL` is usually an organization variable, so every repository of
the organization sees it. The job `Notify Pubgrade` is skipped unless both
`PUBGRADE_URL` and `PUBGRADE_REPOSITORY_ID` are set, i.e. until the
repository is registered at Pubgrade (and in forks, which have neither), so
releases don't wait for its approval. Set `PUBGRADE_URL` as an organization
or repository variable and `PUBGRADE_REPOSITORY_ID` as a repository variable
(never for the organization, which would switch the job on in every
repository), and neither in the `release` environment: a job's condition is
evaluated before the job enters its environment, so a variable there doesn't
switch the job on (and one of the same name there would override the
organization or repository value within the job). Once both are set, the job
waits for an approval in the `release` environment, like the jobs that push
and release the image, and fails if the token is missing or a setting is
invalid: the identifier and the token may only hold letters, digits, `.`, `~` and `-` (as
Pubgrade issues them).

If only this job fails or is rejected, the release is published all the
same: don't release a new version for it. Re-running the job notifies the
subscribed deployments again; before you re-run it, check how it failed
(messages of the action as of v0.3.0; check them again when its pin is
bumped):

- On an invalid or missing setting, nothing was sent: fix the setting and
  re-run the job.
- With "Could not reach Pubgrade (curl exit status 6)" or "(… 7)" (no
  connection), nothing reached Pubgrade: re-run the job.
- Otherwise, Pubgrade may have registered the build all the same: check the
  repository's builds (`GET /repositories/{id}/builds`) first, and re-run
  the job only if the build is missing.

The release workflow derives the version, the chart version, the kind of
release (stable, GitHub pre-release) and whether the image is tagged `latest`
from the tag with `scripts/release_version.py`, which is tested over a table
of tags (`tests/test_release_version.py`) and checked like the app (ruff,
mypy, coverage); change these rules there, not in the workflow.

To test unreleased changes of FOCA, `pyproject.toml` may pin a FOCA commit
(`foca @ git+https://github.com/elixir-cloud-aai/foca@<sha>`), with FOCA's
development image of that commit as the base image (tagged by date, e.g.,
`elixircloud/foca:20261022-py3.13`, pinned by digest, as the tag moves with
later commits of that day; the `Dockerfile` records the commit as
`## FOCA commit: <sha>`, which the tests check, and the image build doesn't
reinstall FOCA, but fails unless the base image has FOCA of that commit,
`scripts/image_requirements.py`; the lock has no hash for such a pin, so the
image build leaves it out, while FOCA's dependencies stay locked).
Dependabot ignores `elixircloud/foca` (all updates, see
[Dependencies](#dependencies)), so it doesn't update the dated tag's digest
either, which would change FOCA. Such pins are temporary: the release workflow fails
while a requirement (also an optional one, a dependency group or a build
requirement) is a direct reference or names a pre-release or a local version
(`+<label>`), a FOCA base image
(in any stage) has no release tag, a chart dependency has no version,
another version than a release or no chart repository (`oci://`,
`https://`; e.g., `file://`), or a package comes from elsewhere than PyPI
(`https://pypi.org/simple`, the only package index allowed): a source of
`[tool.uv.sources]` (`git`, `url`, `path`, `workspace`, or an `index` other
than PyPI), a package index other than PyPI (`[[tool.uv.index]]`,
`index-url`, `extra-index-url`, `find-links`), or a package of `uv.lock`
(from which the image is installed; it must exist) whose source is not
PyPI, the app itself excepted (`scripts/check_release_pins.py`, tested in
`tests/test_check_release_pins.py`). So replace them by the released
versions before releasing (a FOCA commit is reported twice, in
`pyproject.toml` and in `uv.lock`). It also fails unless
`deployment/Chart.yaml` and `Chart.lock` pin the version of the library
chart that the `$comment` of `deployment/values.schema.json` names
(`foca-common X.Y.Z`): the version that the release requires, whose values
schema the chart copies. When moving to a new FOCA minor version, update
the comment with the library chart. This applies to pre-releases of the
app, too: they are built on FOCA releases.

Release notes follow the format agreed for all repositories of ELIXIR
On-Cloud:

1. An intro paragraph saying what the release brings, with a link to the
   upgrade steps (e.g., on the [Upgrading](upgrading.md) page) if there are
   any.
2. Grouped sections, with empty ones left out, in this order:
   `## Breaking changes`, `## Features`, `## Security`, `## Fixes`,
   `## Documentation`, `## Maintenance`. They hold bullets only, and each
   bullet ends with its issue and pull request numbers, e.g., `(#12, #34)`
   (several pairs separated by semicolons, e.g., `(#12, #34; #56, #78)`).
3. `## Commits`: GitHub's generated notes, verbatim (including "New
   Contributors"), without their `## What's Changed` header, as they credit
   the authors.
4. Last, GitHub's generated `**Full Changelog**: ...` line (no compare link
   of our own).

The curated notes in `docs/releases/X.Y.Z.md` (for pre-releases, e.g.,
`X.Y.Zrc1.md`) hold parts 1 and 2, without a title (the release's title is
its tag); the release workflow (the shared action `publish-release`) adds
parts 3 and 4 from GitHub's
[generate-notes](https://docs.github.com/en/rest/releases/releases#generate-release-notes-content-for-a-release)
API, for the changes since the highest lower version with a published release
(for `X.Y.Z`, not its own pre-releases), or, if there is none, since the
highest lower version tag. Generated notes in an unexpected
format (without the `**Full Changelog**` line) are kept as they are, with a
warning, as the image is published by then. Curated notes are required for
every release, pre-releases included: the release workflow and the CI job
"Release readiness" fail without them. Write each paragraph and each bullet
on one line: GitHub shows the line breaks of release notes. Curated notes are
published as written, so the release workflow fails if they contain
`TODO` or `FIXME`, are not in this format or link to versions that move (the latest
docs, `/en/latest/`, or files on branch `dev`, `blob/dev/`; link the
release's, e.g., `/en/vX.Y.Z/`, `blob/vX.Y.Z/`, as the published notes
don't change) or have relative links (see below)
(`scripts/release_notes.py check`, tested in
`tests/test_release_notes.py`, which also checks the notes in
`docs/releases/`), and so does the CI job "Release readiness" on pushes
upstream (see above). The workflow never changes the notes of an existing
release.
Relative links, e.g., `../upgrading.md#from-100rc1`, work in the docs built
from `docs/releases/`, but not in the release body: link the release's docs
with their full URL, e.g.,
`https://cloud-registry.readthedocs.io/en/vX.Y.Z/upgrading/#from-100rc1`.
Links within the page (`#...`) are rejected, too. The check reports every
link target without a scheme (such as `https:` or `mailto:`) of inline links,
images, reference definitions and the HTML attributes `href`, `src` and
`srcset` (each of its URLs), anywhere in the notes, code blocks included. It
also reports text that only looks like one, as the shared action would, but
only once the tag exists: lines that start like a definition
(`[label]: ...`, also footnotes), and `src=` or `href=` in URLs or code.
Detailed upgrade steps belong on the [Upgrading](upgrading.md) page, linked from the
intro.

Maintainers: the workflows rely on these repository settings: environment
`dev-images` limited to branch `dev`; environment `release` with a required
reviewer and a deployment tag rule `v*` (so that no workflow of another
branch can use its secrets); a tag ruleset for `v*` that restricts who may
create them and prevents moving or deleting them; immutable releases;
a ruleset for `dev` that requires the check `CI passed` (the gate job of
`ci.yml`, which needs all of its other jobs) as the only check from GitHub
Actions; `main` protected against non-fast-forward pushes; and the Docker Hub
secrets (`DOCKERHUB_LOGIN`, `DOCKERHUB_TOKEN`) only in the two
environments, not as repository secrets (and `PUBGRADE_TOKEN` only in
`release`, see above). The Docker Hub
organization is the repository variable `DOCKERHUB_ORG` (by default
`elixircloud`; forks set it to the organization they publish to), so that
the scan jobs, which have no secrets, know the image name too, and the
released chart's default image (`cloudRegistry.image`) is the published
one (the chart's README still names upstream's default).

To test the release workflow in a fork, set these up there in this order,
before you push anything to `dev` or a test tag:

- the repository variable `DOCKERHUB_ORG`, with a Docker Hub organization or
  user of your own: the release workflow stops at its first step if the variable isn't
  set or is `elixircloud`, so that nothing is pushed to upstream's
  organization, and the CI workflow then publishes no images of `dev`. The
  repository `cloud-registry` there must be public, as the scans pull the
  image without login;
- the environments `dev-images` and `release`, both with the Docker Hub
  secrets of that organization or user (see above);
- GitHub Actions, switched on: the CI workflow must pass for a push of the
  release commit to `dev` of the fork (it pushes an image, too).

The secret `CODECOV_TOKEN` isn't needed: in forks, CI passes if the coverage
can't be uploaded, reports findings of "Release readiness" as warnings, and
uploads nothing to code scanning. Forks without a `DOCKERHUB_ORG` of their own
need no secrets at all: CI builds and scans the image locally, as for pull
requests.

Then release a version as described above, from `dev` and `main` of the fork:
the same checks apply (the version in `CITATION.cff`, curated notes, and a
signed, annotated tag).

On Read the Docs, the default branch is set to `dev` explicitly, so that
`latest` shows `dev` whatever the repository's default branch is, and an
automation rule activates the versions of tags (`v*`), so that the docs
linked from packaged charts exist.

The CI workflow builds the image of every pull request and scans it with
[Trivy](https://trivy.dev/) (the shared action
[`scan-image`](https://github.com/elixir-cloud-aai/.github/tree/main/actions/scan-image)
of the organisation, pinned to the commit of a release), and a weekly
workflow (`scan.yml`) scans `latest`. For pushes to `dev` and for releases,
the workflows push the image by digest, untagged, scan exactly that digest in
a job without credentials or signing identity, and only if the scan passes
attest, sign and tag it, so that the published images are the scanned ones; a
digest that fails the scan stays untagged and unsigned. The scans fail on
critical and high vulnerabilities that have a fix, and upload the findings
that have a fix (all severities) to code scanning (Security tab; CI
not in forks or for pull requests from forks, the release workflow never);
findings without a fix appear there once a fix is released. The weekly scan
also uploads a full report, findings without a fix included, as the workflow artifact
`trivy-report-release-image` of each run (`trivy-report.json` and
`trivy-report.txt`, a table; Actions tab, workflow "Scan"); it is not
uploaded to code scanning. Accepted findings are left out of all results. To
accept a finding (e.g., if it doesn't affect the app), add it to
`.trivyignore.yaml` with the affected package versions (`purls`), the reason
(`statement`) and an expiry date (`expired_at`), after which the scans fail
again. Trivy also scans for secrets (critical and high ones fail the scans
too); accept those under `secrets:` in the same file. Dependabot updates the
actions, including the pins of the shared actions (`@<commit> # vX.Y.Z`), to
new releases of `elixir-cloud-aai/.github`; the Trivy version is the
default of the shared action's `trivy-version` input, which Dependabot
doesn't bump here: change it in the shared action, whose release then
reaches this repository as a Dependabot update of the pins.
Images of commits on `dev` are signed and attested like release images, by
the CI workflow. All of this needs no secrets beyond the Docker Hub ones:
signing uses the workflows' OIDC tokens (permission `id-token: write`). Re-running
all jobs of the release workflow builds, scans, signs and tags a new image
digest (the image build is not reproducible); an earlier digest that was
published stays signed. Re-running only the failed jobs reuses the digest
already pushed. Re-running all jobs also packages the chart again and
replaces the chart artifact; the release checks the new chart against its new
SHA-256. Once the image is tagged `X.Y.Z`, re-running all jobs fails before it
attests, signs or tags the new digest, so that `X.Y.Z` and `latest` keep
pointing to the released image: in "Prepare release" if the GitHub release
exists (step "Check release"), otherwise in "Release image" (step "Check
version tag"). Re-runs use the workflow of the tagged commit, so releases
tagged before these steps were added don't have them (check the steps' names
in the run): never re-run all jobs of their runs.

The CI workflow (which tests the chart) and the release workflow (which
packages it) install the same Helm version (`version:` of `azure/setup-helm`
in `ci.yml` and `release.yml`). Dependabot updates the action, but not
that version: bump it by hand, in both workflows together.

The chart is a thin chart over FOCA's library chart `foca-common` (see the
[library chart's
documentation](https://github.com/elixir-cloud-aai/foca/blob/chart-v0.4.0/docs/helm-chart.md)):
`deployment/Chart.yaml` pins its version, and `deployment/Chart.lock` locks
it; `helm dependency build deployment` downloads it into `deployment/charts/`
(ignored by Git), and the release workflow packages it with the chart. CI
and the release workflow check the downloaded archive against its digest in
`deployment/charts.sha256`, as OCI tags can be pushed again.
Dependabot doesn't update it: to bump it, change the version in
`Chart.yaml`, run `helm dependency update deployment` (which rewrites
`Chart.lock`), update `deployment/charts.sha256` (`cd deployment && sha256sum
charts/foca-common-X.Y.Z.tgz > charts.sha256`, after checking the archive),
copy the library's `app-values.schema.json` to
`deployment/values.schema.json` with the changes noted in its `$comment`
(which names the new version, `foca-common X.Y.Z`, as the release pin check
requires),
add values it introduces to `deployment/values.yaml`, update the links to
the library's docs in `deployment/README.md` (the tests check that they point
to the pinned version, `chart-vX.Y.Z`), and check the rendered chart with the
tests and `helm template`.
