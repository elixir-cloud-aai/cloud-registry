"""Tests for the GitHub Actions workflows (names, gate, release checks)."""

import hashlib
import importlib.util
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from typing import Any

from packaging.version import Version
import pytest
import yaml

ROOT = Path(__file__).parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
GATE = "passed"
# The owner of the upstream repository
UPSTREAM = "elixir-cloud-aai"
# The last release signed by the release workflow before its file was renamed
# from `release.yaml` to `release.yml`
LAST_RELEASE_YAML = Version("0.4.0")
# A chart file name as the release workflow packages it
CHART = "cloud-registry-1.2.3.tgz"
# The digest of a release run's image, and another one
DIGEST = "sha256:" + "a" * 64
OTHER_DIGEST = "sha256:" + "b" * 64
# Pubgrade's action, pinned to a commit and named by its release in a
# comment (any release, so that Dependabot can bump it)
PUBGRADE_NOTIFY = re.compile(
    r"uses: (elixir-cloud-aai/Pubgrade/actions/notify@[0-9a-f]{40}) # v\d+\.\d+\.\d+\n"
)

# `scripts/` is not a package, so the script is loaded from its file
_spec = importlib.util.spec_from_file_location(
    "citation", ROOT / "scripts" / "citation.py"
)
assert _spec and _spec.loader
citation = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(citation)


def _load(path: Path) -> dict[str, Any]:
    """Load a workflow file.

    Args:
        path: The path of the workflow file.

    Returns:
        The workflow.
    """
    workflow: dict[str, Any] = yaml.safe_load(path.read_text())
    return workflow


def _run_step(
    job_id: str,
    name: str,
    cwd: Path,
    env: dict[str, str],
    stubs: dict[str, str] | None = None,
    workflow: str = "release.yml",
) -> subprocess.CompletedProcess[str]:
    """Run the script of a step of a workflow.

    It runs with the options of GitHub's default shell for steps without
    `shell:` (`bash -e`, no `pipefail`).

    Args:
        job_id: The ID of the step's job.
        name: The name of the step.
        cwd: The working directory of the step.
        env: Environment variables, besides those of the tests.
        stubs: Bash scripts that stand in for commands, by command name.
        workflow: The file name of the workflow.

    Returns:
        The finished process, with its output.
    """
    bash = shutil.which("bash")
    assert bash
    steps = _load(WORKFLOWS / workflow)["jobs"][job_id]["steps"]
    script = {step.get("name"): step for step in steps}[name]["run"]
    bin_dir = cwd / "bin"
    bin_dir.mkdir()
    for command, body in (stubs or {}).items():
        stub = bin_dir / command
        stub.write_text(f"#!{bash}\n{body}\n")
        stub.chmod(0o755)
    return subprocess.run(  # noqa: S603 (fixed arguments, no shell)
        [bash, "--noprofile", "--norc", "-e", "-c", script],
        capture_output=True,
        text=True,
        cwd=cwd,
        env={
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            **env,
        },
        check=False,
    )


def test_workflow_files() -> None:
    """The workflows are `ci.yml`, `release.yml` and `scan.yml`."""
    names = {path.name: _load(path)["name"] for path in WORKFLOWS.iterdir()}
    assert names == {"ci.yml": "CI", "release.yml": "Release", "scan.yml": "Scan"}


def test_job_names_unique() -> None:
    """Job names are unique across all workflows (they name the checks)."""
    names = [
        job["name"]
        for path in sorted(WORKFLOWS.glob("*.yml"))
        for job in _load(path)["jobs"].values()
    ]
    assert len(names) == len(set(names))


def test_gate_needs_all_jobs() -> None:
    """The gate of `ci.yml` (the required check) needs every other job."""
    jobs = _load(WORKFLOWS / "ci.yml")["jobs"]
    gate = jobs[GATE]
    assert gate["name"] == "CI passed"
    assert gate["if"] == "always()"
    assert sorted(gate["needs"]) == sorted(set(jobs) - {GATE})


def test_smoke_tls_fetch() -> None:
    """The smoke test runs the TLS fetch checks in the app's container."""
    steps = _load(WORKFLOWS / "ci.yml")["jobs"]["smoke"]["steps"]
    runs = [step.get("run", "").strip() for step in steps]
    command = "docker compose exec -T cloud-registry python - < scripts/smoke_tls.py"
    # after the app is up
    start = runs.index("docker compose up -d --build --wait --wait-timeout 300")
    assert command in runs[start + 1 :]


def test_ci_concurrency() -> None:
    """Only a new head commit of a pull request cancels its CI runs.

    A run cancelled by a newer run on the same commit (e.g. for an edit of
    the description) leaves a failed gate as the newest result on the
    commit, which blocks the merge. So only the first attempt of a run for
    `synchronize` cancels runs in progress, and runs for pushes get a group
    of their own (see "Cancelled runs" in `actions/gate/README.md` of
    `elixir-cloud-aai/.github`).
    """
    concurrency = _load(WORKFLOWS / "ci.yml")["concurrency"]
    cancel = " ".join(concurrency["cancel-in-progress"].split())
    assert cancel == (
        "${{ github.event_name == 'pull_request'"
        " && github.event.action == 'synchronize'"
        " && github.run_attempt == 1 }}"
    )
    # The whole expression, so that no other branch can give pushes a shared
    # group (pushes first, by commit; edits that keep the title; the ref)
    group = " ".join(concurrency["group"].split())
    assert group == (
        "${{ github.workflow }}-${{ github.event_name == 'push' && github.sha"
        " || github.event.action == 'edited' && !github.event.changes.title"
        " && format('{0}-edited', github.ref) || github.ref }}"
    )


def test_shared_actions_pinned() -> None:
    """The shared actions of `elixir-cloud-aai/.github` are pinned to a commit.

    All pins name the same full commit SHA (bumped together), and no
    workflow uses a local copy of an action. The YAML drops comments, so the
    test below checks the release comments (`# vX.Y.Z`) in the files' text.
    """
    pinned = re.compile(r"elixir-cloud-aai/\.github/actions/[a-z-]+@([0-9a-f]{40})")
    shas: set[str] = set()
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for job in _load(path)["jobs"].values():
            for step in job.get("steps", []):
                uses = step.get("uses", "")
                assert not uses.startswith("./"), (path.name, uses)
                if uses.startswith("elixir-cloud-aai/.github/"):
                    match = pinned.fullmatch(uses)
                    assert match, (path.name, uses)
                    shas.add(match.group(1))
    assert len(shas) == 1


def test_shared_actions_release_comments() -> None:
    """Every pin of a shared action names its release in a comment.

    Dependabot bumps a pin `@<sha> # vX.Y.Z` to new releases only if the
    pinned commit carries a version tag, and updates the comment; all pins
    name the same release. Whether the commit is the release's commit isn't
    checked here (no network in the tests).
    """
    pin = re.compile(r"uses: elixir-cloud-aai/\.github/actions/[a-z-]+@\S+(.*)$")
    comment = re.compile(r" # (v\d+\.\d+\.\d+)")
    versions: set[str] = set()
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if match := pin.search(line):
                version = comment.fullmatch(match.group(1))
                assert version, (path.name, line.strip())
                versions.add(version.group(1))
    assert len(versions) == 1, versions


def test_gate_uses_shared_action() -> None:
    """The gate of `ci.yml` uses the shared `gate` action.

    It passes the results of all needed jobs and allows `title` to be
    skipped, and `push` and `publish` only where `PUBLISH` is "false".
    """
    (step,) = _load(WORKFLOWS / "ci.yml")["jobs"][GATE]["steps"]
    assert step["uses"].startswith("elixir-cloud-aai/.github/actions/gate@")
    assert step["with"]["needs"] == "${{ toJSON(needs) }}"
    assert step["with"]["allow-skipped"] == (
        "${{ env.PUBLISH == 'false' && 'title push publish' || 'title' }}"
    )


def _holds(expression: str, contexts: dict[str, str]) -> bool:
    """Evaluate a condition of a workflow with Bash.

    For comparisons of strings, combined with `&&`, `||` and parentheses,
    GitHub's expressions read like those of Bash's `[[ ]]`. Both compare
    without regard to case (in Bash with `nocasematch`).

    Args:
        expression: The expression, with its `${{ }}`.
        contexts: The values of the contexts (e.g., `github.event_name`) that
            the expression uses.

    Returns:
        Whether the condition holds.
    """
    bash = shutil.which("bash")
    assert bash
    condition = expression.removeprefix("${{").removesuffix("}}")
    names = sorted(contexts, key=len, reverse=True)
    condition = re.sub(
        "|".join(re.escape(name) for name in names),
        lambda match: shlex.quote(contexts[match.group()]),
        condition,
    )
    # No context is left without a value
    assert not re.search(r"\b(github|vars|env|needs)\.", condition), condition
    result = subprocess.run(  # noqa: S603 (fixed arguments, no shell)
        [bash, "-c", f"shopt -s nocasematch; [[ {condition} ]]"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode in (0, 1), result.stderr
    return result.returncode == 0


@pytest.mark.parametrize(
    ("event", "owner", "org", "publishes"),
    [
        pytest.param("push", UPSTREAM, "", True, id="upstream"),
        pytest.param("push", UPSTREAM, "elixircloud", True, id="upstream-set"),
        pytest.param("push", "someone", "", False, id="fork-unset"),
        pytest.param("push", "someone", "elixircloud", False, id="fork-upstream-org"),
        pytest.param("push", "someone", "ElixirCloud", False, id="fork-org-case"),
        pytest.param("push", "someone", "someone", True, id="fork"),
        pytest.param("pull_request", UPSTREAM, "", False, id="pull-request"),
        pytest.param("pull_request", "someone", "someone", False, id="fork-pr"),
    ],
)
def test_publish_condition(event: str, owner: str, org: str, publishes: bool) -> None:
    """Images of `dev` are published upstream, or to a fork's own organization.

    Args:
        event: The event of the run.
        owner: The owner of the repository.
        org: The repository variable `DOCKERHUB_ORG` (empty if not set).
        publishes: Whether the run publishes the image.
    """
    contexts = {
        "github.event_name": event,
        "github.repository_owner": owner,
        "vars.DOCKERHUB_ORG": org,
    }
    publish = _load(WORKFLOWS / "ci.yml")["env"]["PUBLISH"]
    assert _holds(publish, contexts) == publishes


def test_publish_jobs() -> None:
    """`push` and `publish` run exactly where `PUBLISH` of `ci.yml` is "true".

    The gate allows them to be skipped only where `PUBLISH` is "false"
    (`test_gate_uses_shared_action`), and `scan` builds the image itself
    there, so they must agree.
    """
    workflow = _load(WORKFLOWS / "ci.yml")
    publish = workflow["env"]["PUBLISH"]
    jobs = workflow["jobs"]
    assert jobs["push"]["if"] == publish
    assert jobs["publish"]["if"] == publish
    scan = jobs["scan"]
    # Runs if `push` was skipped, not if it failed
    assert scan["if"] == (
        "${{ !cancelled() && "
        'contains(fromJSON(\'["success", "skipped"]\'), needs.push.result) }}'
    )
    steps = {step["name"]: step for step in scan["steps"]}
    assert steps["Set up Docker Buildx"]["if"] == "${{ env.PUBLISH != 'true' }}"
    assert steps["Build image"]["if"] == "${{ env.PUBLISH != 'true' }}"


@pytest.mark.parametrize(
    ("publish", "digest", "image"),
    [
        pytest.param("true", DIGEST, f"@{DIGEST}", id="pushed"),
        pytest.param("true", "", None, id="no-digest"),
        pytest.param("false", "", ":scan", id="local"),
    ],
)
def test_scan_image_runs(
    tmp_path: Path, publish: str, digest: str, image: str | None
) -> None:
    """CI scans the pushed digest, or the local build if none is pushed.

    Args:
        tmp_path: The working directory of the step.
        publish: `PUBLISH` of the run.
        digest: The digest that `push` pushed (empty if it was skipped).
        image: The end of the image's reference, or `None` if the step fails.
    """
    output = tmp_path / "output"
    output.touch()
    name = "docker.io/someone/cloud-registry"
    result = _run_step(
        "scan",
        "Determine image",
        tmp_path,
        {
            "PUBLISH": publish,
            "DIGEST": digest,
            "IMAGE_NAME": name,
            "GITHUB_OUTPUT": str(output),
        },
        workflow="ci.yml",
    )
    assert (result.returncode == 0) == (image is not None), result.stdout
    assert output.read_text() == (f"image={name}{image}\n" if image else "")


@pytest.mark.parametrize(
    ("event", "owner", "head", "codecov", "code_scanning"),
    [
        pytest.param("push", UPSTREAM, "", True, True, id="upstream"),
        pytest.param("push", "someone", "", False, False, id="fork"),
        pytest.param("pull_request", UPSTREAM, UPSTREAM, False, True, id="pr"),
        pytest.param("pull_request", UPSTREAM, "someone", False, False, id="pr-fork"),
        pytest.param("pull_request", "someone", "someone", False, False, id="fork-pr"),
    ],
)
def test_upstream_uploads(
    event: str, owner: str, head: str, codecov: bool, code_scanning: bool
) -> None:
    """Forks need no Codecov token and no code scanning.

    Args:
        event: The event of the run.
        owner: The owner of the repository.
        head: The owner of the head repository of a pull request.
        codecov: Whether Codecov errors fail the run.
        code_scanning: Whether findings are uploaded to code scanning.
    """
    jobs = _load(WORKFLOWS / "ci.yml")["jobs"]
    contexts = {
        "github.event_name": event,
        "github.repository_owner": owner,
        "github.repository": f"{owner}/cloud-registry",
        "github.event.pull_request.head.repo.full_name": f"{head}/cloud-registry",
    }
    steps = {step["name"]: step for step in jobs["test"]["steps"]}
    fail = steps["Submit Report to Codecov"]["with"]["fail_ci_if_error"]
    assert _holds(fail, contexts) == codecov
    steps = {step["name"]: step for step in jobs["scan"]["steps"]}
    assert _holds(steps["Scan image"]["with"]["upload"], contexts) == code_scanning


def test_title_job() -> None:
    """The `title` job checks pull request titles with the shared action.

    It runs only on pull requests, needs no permissions, and `ci.yml` also
    runs when a pull request is edited.
    """
    workflow = _load(WORKFLOWS / "ci.yml")
    # PyYAML parses the key `on` as `True`
    events = {str(key): value for key, value in workflow.items()}.get("True")
    events = events or workflow["on"]
    assert "edited" in events["pull_request"]["types"]
    job = workflow["jobs"]["title"]
    assert job["name"] == "PR title"
    assert job["permissions"] == {}
    assert "github.event_name == 'pull_request'" in job["if"]
    (step,) = job["steps"]
    assert step["uses"].startswith("elixir-cloud-aai/.github/actions/pr-title@")


def test_verification_signer_workflow() -> None:
    """The verification commands name the workflow that signed the release.

    They are for the version in `CITATION.cff` (`{{ version }}`): releases up
    to 0.4.0 were signed by `release.yaml`, later ones by `release.yml`. So
    when the version is bumped past 0.4.0, the commands must name
    `release.yml`, and the note below them that 0.4.0 was signed by
    `release.yaml` (whitespace-insensitive, as the note is wrapped).
    """
    # As read by the docs (`docs/hooks.py`)
    version = citation.release_version(citation.CITATION.read_text(encoding="utf-8"))
    assert version
    text = (ROOT / "docs" / "operations.md").read_text(encoding="utf-8")
    signers = re.findall(r"cloud-registry/\.github/workflows/(release\.ya?ml)", text)
    # `--signer-workflow` and `--certificate-identity` of the image and the
    # chart (`gh attestation verify`, `cosign verify`, `cosign verify-blob`)
    assert len(signers) == 4
    if Version(version) <= LAST_RELEASE_YAML:
        assert set(signers) == {"release.yaml"}
    else:
        assert set(signers) == {"release.yml"}
        assert "0.4.0 was signed by `release.yaml`" in " ".join(text.split())


def test_release_chart_checked() -> None:
    """The release workflow checks the chart before attesting and signing it.

    `release-image` downloads the chart artifact, which any job of the run
    could replace, so it checks that `dist/` holds exactly the file that
    `prepare` packaged (its name and SHA-256, as outputs of `prepare`) before
    the chart is attested and signed. The wiring and order of the steps are
    checked here, the script itself by `test_release_chart_check_runs`.
    """
    release = _load(WORKFLOWS / "release.yml")["jobs"]
    prepare = release["prepare"]
    assert prepare["outputs"]["chart_file"] == "${{ steps.chart.outputs.file }}"
    assert prepare["outputs"]["chart_sha256"] == "${{ steps.chart.outputs.sha256 }}"
    packaging = {step["name"]: step for step in prepare["steps"]}
    assert packaging["Package chart"]["id"] == "chart"
    # Re-runs of all jobs replace the chart, so its checksum is the new one
    assert packaging["Upload chart"]["with"]["overwrite"] is True
    steps = {step["name"]: step for step in release["release-image"]["steps"]}
    check = steps["Check chart"]
    assert check["env"]["FILE"] == "${{ needs.prepare.outputs.chart_file }}"
    assert check["env"]["SHA256"] == "${{ needs.prepare.outputs.chart_sha256 }}"
    # What the script accepts is tested by `test_release_chart_check_runs`
    # Only the checked file is attested and signed
    chart = "dist/${{ needs.prepare.outputs.chart_file }}"
    assert steps["Attest chart provenance"]["with"]["subject-path"] == chart
    assert steps["Sign chart"]["env"]["CHART"] == chart
    assert "*" not in steps["Sign chart"]["run"]
    names = list(steps)
    assert names.index("Download chart") < names.index("Check chart")
    # A rejected chart leaves the image (pushed untagged by `push`) without
    # GitHub attestation, signature and tags too
    assert names.index("Check chart") < names.index("Attest build provenance")
    assert names.index("Check chart") < names.index("Sign image")
    assert names.index("Check chart") < names.index("Tag image")
    assert names.index("Check chart") < names.index("Attest chart provenance")
    assert names.index("Check chart") < names.index("Sign chart")
    # A failure to sign the chart leaves no tagged image without a release
    assert names.index("Sign chart") < names.index("Tag image")


def test_release_namespace_checked_first() -> None:
    """Releases of forks stop before anything else runs.

    The image name falls back to upstream's Docker Hub organization, so the
    first step of the first job checks the organization
    (`test_release_namespace_check_runs`), and all other jobs need that job.
    """
    release = _load(WORKFLOWS / "release.yml")
    jobs = release["jobs"]
    step = jobs["prepare"]["steps"][0]
    assert step["name"] == "Check image namespace"
    assert "if" not in step
    assert "continue-on-error" not in step
    assert step["env"] == {
        "UPSTREAM": "${{ github.repository_owner == 'elixir-cloud-aai' }}",
        "DOCKERHUB_ORG": "${{ vars.DOCKERHUB_ORG }}",
    }
    # The fallback that the check is about
    assert "vars.DOCKERHUB_ORG || 'elixircloud'" in release["env"]["IMAGE_NAME"]
    # A variable of an environment would override the checked one
    assert "environment" not in jobs["prepare"]
    for job_id, job in jobs.items():
        if job_id != "prepare":
            assert "prepare" in job["needs"], job_id


@pytest.mark.parametrize(
    ("upstream", "org", "passes"),
    [
        pytest.param("true", "", True, id="upstream"),
        pytest.param("true", "elixircloud", True, id="upstream-set"),
        pytest.param("false", "", False, id="fork-unset"),
        pytest.param("false", "elixircloud", False, id="fork-upstream-org"),
        pytest.param("false", "ElixirCloud", False, id="fork-upstream-org-case"),
        pytest.param("false", "someone", True, id="fork"),
        pytest.param("", "", False, id="unknown"),
    ],
)
def test_release_namespace_check_runs(
    tmp_path: Path, upstream: str, org: str, passes: bool
) -> None:
    """Forks may only release to a Docker Hub organization of their own.

    Args:
        tmp_path: The working directory of the step.
        upstream: Whether the repository is upstream's, as the expression
            of the step yields it.
        org: The repository variable `DOCKERHUB_ORG` (empty if not set).
        passes: Whether the check passes.
    """
    result = _run_step(
        "prepare",
        "Check image namespace",
        tmp_path,
        {"UPSTREAM": upstream, "DOCKERHUB_ORG": org},
    )
    assert (result.returncode == 0) == passes, result.stdout + result.stderr
    assert ("::error::" in result.stdout) != passes


def test_release_tag_checked_first() -> None:
    """The release tag is checked before any script of the tagged commit runs.

    The shared action `check-release` checks the tag (annotated, signature
    verified by GitHub), the commit (on `main`, CI passed) and the citation
    metadata, all read from the GitHub API; the scripts of the commit run in
    later steps, without a token.
    """
    prepare = _load(WORKFLOWS / "release.yml")["jobs"]["prepare"]
    steps = {step["name"]: step for step in prepare["steps"]}
    # From the list, so that a second step of the same name is seen
    names = [step["name"] for step in prepare["steps"]]
    assert len(names) == len(steps)
    # Only the image namespace, the checkout and Python come first; Python
    # with a fixed version only (no `python-version-file` or cache, which
    # read files of the commit)
    assert names[:4] == [
        "Check image namespace",
        "Check out repository",
        "Set up Python",
        "Check release tag and commit",
    ]
    assert set(steps["Set up Python"]["with"]) == {"python-version"}
    check = steps["Check release tag and commit"]
    assert check["id"] == "release"
    assert check["uses"].startswith("elixir-cloud-aai/.github/actions/check-release@")
    # The action's defaults: tag and commit of the run, `main`, a run of
    # `ci.yml` for a push to `dev`, `CITATION.cff`
    assert "with" not in check
    assert "if" not in check
    assert "continue-on-error" not in check
    assert prepare["outputs"]["sha"] == "${{ steps.release.outputs.sha }}"
    derive = steps["Derive release version"]
    assert derive["id"] == "version"
    assert "scripts/release_version.py outputs" in derive["run"]
    # No script of the commit gets the token
    for step in prepare["steps"]:
        assert "github.token" not in yaml.safe_dump(step), step["name"]
        assert "secrets." not in yaml.safe_dump(step), step["name"]
    assert "env" not in prepare


def test_release_checked_before_build() -> None:
    """The notes and the release are checked before anything is built.

    `prepare` runs the shared action `publish-release` with `check-only`,
    so that a missing or unfinished file of notes, or a release of the tag
    that exists already (a re-run of all jobs), stops the run before an
    image is pushed. `publish` creates the release with the same inputs.
    """
    jobs = _load(WORKFLOWS / "release.yml")["jobs"]
    prepare = {step["name"]: step for step in jobs["prepare"]["steps"]}
    names = list(prepare)
    check = prepare["Check release"]
    action = "elixir-cloud-aai/.github/actions/publish-release@"
    assert check["uses"].startswith(action)
    assert "if" not in check
    assert "continue-on-error" not in check
    assert check["with"] == {
        "notes": "docs/releases/${{ steps.version.outputs.version }}.md",
        "commit": "${{ steps.release.outputs.sha }}",
        "prerelease": "${{ steps.version.outputs.prerelease }}",
        "check-only": "true",
    }
    assert names.index("Derive release version") < names.index("Check release")
    assert names.index("Check release") < names.index("Package chart")
    outputs = jobs["prepare"]["outputs"]
    for name in ("version", "prerelease"):
        assert outputs[name] == f"${{{{ steps.version.outputs.{name} }}}}"

    create = jobs["publish"]["steps"][-1]
    assert create["name"] == "Create release"
    assert create["uses"] == check["uses"]
    assert "if" not in create
    chart = "dist/${{ needs.prepare.outputs.chart_file }}"
    assert create["with"] == {
        "notes": "docs/releases/${{ needs.prepare.outputs.version }}.md",
        "commit": "${{ needs.prepare.outputs.sha }}",
        "prerelease": "${{ needs.prepare.outputs.prerelease }}",
        "assets": f"{chart}\n{chart}.sigstore.json\n",
    }


@pytest.mark.parametrize(
    ("notes", "message"),
    [
        pytest.param("Intro.\n\n## Fixes\n\n- Fix (#1)\n", None, id="good"),
        pytest.param(None, "Can't read the notes", id="missing"),
        pytest.param("Intro.\n\nTODO: more\n", "Unfinished notes", id="todo"),
        pytest.param("Intro.\n\nFIXME: more\n", "Unfinished notes", id="fixme"),
        pytest.param("## Fixes\n\n- Fix (#1)\n", "No intro", id="format"),
        pytest.param(
            "See https://cloud-registry.readthedocs.io/en/latest/.\n",
            "::error file=",
            id="moving-link",
        ),
    ],
)
def test_release_notes_check_runs(
    tmp_path: Path, notes: str | None, message: str | None
) -> None:
    """Only finished notes in the agreed format pass `prepare`.

    Args:
        tmp_path: The working directory of the step.
        notes: The curated notes of the release, if any.
        message: Part of the error, or `None` if the notes pass.
    """
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts" / "release_notes.py", tmp_path / "scripts")
    releases = tmp_path / "docs" / "releases"
    releases.mkdir(parents=True)
    if notes is not None:
        (releases / "1.2.3.md").write_text(notes, encoding="utf-8")
    result = _run_step(
        "prepare",
        "Check release notes",
        tmp_path,
        {"VERSION": "1.2.3"},
        {"python": f'exec "{sys.executable}" "$@"'},
    )
    output = result.stdout + result.stderr
    assert (result.returncode == 0) == (message is None), output
    if message is not None:
        assert message in output


@pytest.mark.parametrize(
    ("event", "upstream", "fails"),
    [
        pytest.param("push", "true", True, id="push"),
        pytest.param("push", "false", False, id="push-fork"),
        pytest.param("pull_request", "true", False, id="pull-request"),
    ],
)
@pytest.mark.parametrize(
    ("notes", "message"),
    [
        pytest.param("Intro.\n\n## Fixes\n\n- Fix (#1)\n", None, id="good"),
        pytest.param(None, "is missing", id="missing"),
        pytest.param("Intro.\n\nFIXME: more\n", "Unfinished notes", id="fixme"),
        pytest.param("## Fixes\n\n- Fix (#1)\n", "No intro", id="format"),
    ],
)
def test_readiness_notes_check_runs(
    tmp_path: Path,
    event: str,
    upstream: str,
    fails: bool,
    notes: str | None,
    message: str | None,
) -> None:
    """CI finds notes that the release would reject, before the tag exists.

    Findings are errors on pushes upstream, and warnings on pull requests and
    in forks.

    Args:
        tmp_path: The working directory of the step.
        event: The event of the run.
        upstream: Whether the repository is upstream's, as the expression
            of the step yields it.
        fails: Whether findings fail the run.
        notes: The curated notes of the version in `CITATION.cff`, if any.
        message: Part of the finding, or `None` if the notes pass.
    """
    (tmp_path / "CITATION.cff").write_text("version: 1.2.3\n")
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts" / "release_notes.py", tmp_path / "scripts")
    (tmp_path / "scripts" / "check_release_pins.py").write_text("")
    releases = tmp_path / "docs" / "releases"
    releases.mkdir(parents=True)
    if notes is not None:
        (releases / "1.2.3.md").write_text(notes, encoding="utf-8")
    result = _run_step(
        "readiness",
        "Check pins and release notes",
        tmp_path,
        {"EVENT": event, "SHA": "a" * 40, "UPSTREAM": upstream},
        # No tag of the version (`git ls-remote`)
        {"python": f'exec "{sys.executable}" "$@"', "git": "true"},
        workflow="ci.yml",
    )
    output = result.stdout + result.stderr
    assert (result.returncode == 0) == (message is None or not fails), output
    findings = [line for line in output.splitlines() if line.startswith("::")]
    if message is None:
        assert findings == []
    else:
        (finding,) = findings
        assert finding.startswith("::error" if fails else "::warning")
        assert message in finding


def test_readiness_upstream() -> None:
    """The readiness check tells upstream and forks apart by the owner."""
    steps = _load(WORKFLOWS / "ci.yml")["jobs"]["readiness"]["steps"]
    env = {step["name"]: step for step in steps}["Check pins and release notes"]["env"]
    assert env["UPSTREAM"] == "${{ github.repository_owner == 'elixir-cloud-aai' }}"


def test_release_jobs_order() -> None:
    """Jobs run in order, each only if the ones before it passed.

    The image is pushed by digest, scanned, then attested, signed and
    tagged, and the GitHub release comes last. No job has a condition that
    would let it run after a failure (`notify` only adds one that skips it).
    """
    jobs = _load(WORKFLOWS / "release.yml")["jobs"]
    assert {job_id: job.get("needs") for job_id, job in jobs.items()} == {
        "prepare": None,
        "push": "prepare",
        "scan": ["prepare", "push"],
        "release-image": ["prepare", "push", "scan"],
        "notify": ["prepare", "release-image"],
        "publish": ["prepare", "release-image"],
    }
    assert [job_id for job_id, job in jobs.items() if "if" in job] == ["notify"]
    for job_id, job in jobs.items():
        assert "continue-on-error" not in job, job_id


def test_release_permissions() -> None:
    """Every job of the release has only the permissions that it needs.

    No job holds both the signing identity (and the Docker Hub secrets) and
    the permission to create releases, and the scan holds none of them.
    """
    release = _load(WORKFLOWS / "release.yml")
    assert release["permissions"] == {"contents": "read"}
    jobs = release["jobs"]
    assert {job_id: job["permissions"] for job_id, job in jobs.items()} == {
        "prepare": {"contents": "read", "actions": "read"},
        "push": {"contents": "read"},
        "scan": {"contents": "read"},
        "release-image": {
            "contents": "read",
            "id-token": "write",
            "attestations": "write",
        },
        "notify": {},
        "publish": {"contents": "write"},
    }
    # Secrets are those of the `release` environment (required reviewer)
    environments = {
        job_id: environment["name"] if isinstance(environment, dict) else environment
        for job_id, job in jobs.items()
        if (environment := job.get("environment"))
    }
    assert environments == {
        "push": "release",
        "release-image": "release",
        "notify": "release",
    }
    with_secrets = {
        job_id for job_id, job in jobs.items() if "secrets." in yaml.safe_dump(job)
    }
    assert with_secrets == set(environments)


def test_release_publish_one_at_a_time() -> None:
    """GitHub releases are created one at a time.

    The shared action decides from the published releases whether a release
    is the latest one, so two runs must not do that at the same time; a
    waiting run isn't cancelled by GitHub unless a third one queues.
    """
    publish = _load(WORKFLOWS / "release.yml")["jobs"]["publish"]
    assert publish["concurrency"] == {
        "group": "${{ github.workflow }}-publish-release",
        "cancel-in-progress": False,
    }


def test_release_chart_default_image() -> None:
    """Released charts default to the fully qualified published image.

    The default image in `values.yaml` is fully qualified, like MongoDB's,
    as runtimes that enforce short names (e.g., CRI-O, Podman) may refuse
    short ones. The release workflow sets the published image (`IMAGE_NAME`,
    by default that of `values.yaml`) in the packaged chart as it is, so
    that it doesn't turn the default into a short name.
    """
    release = _load(WORKFLOWS / "release.yml")
    image = release["env"]["IMAGE_NAME"].replace(
        "${{ vars.DOCKERHUB_ORG || 'elixircloud' }}", "elixircloud"
    )
    values = yaml.safe_load((ROOT / "deployment" / "values.yaml").read_text())
    assert values["cloudRegistry"]["image"] == image
    assert image == "docker.io/elixircloud/cloud-registry"
    steps = {step["name"]: step for step in release["jobs"]["prepare"]["steps"]}
    script = steps["Package chart"]["run"]
    assert 'image="${IMAGE_NAME}"' in script
    assert "${IMAGE_NAME#" not in script


def test_release_notifies_pubgrade() -> None:
    """The release registers the tagged image at Pubgrade, if configured.

    `notify` runs after `release-image` (which tags the image `X.Y.Z`), only if
    both `PUBGRADE_URL` and `PUBGRADE_REPOSITORY_ID` are set (job-level, so
    that releases of repositories not registered at Pubgrade wait for no
    approval), in the `release` environment, without permissions, and its
    failures show (no `continue-on-error`). It registers the image
    that `release-image` tags, without `docker.io/`. Nothing waits for it.
    """
    release = _load(WORKFLOWS / "release.yml")
    jobs = release["jobs"]
    job = jobs["notify"]
    assert job["name"] == "Notify Pubgrade"
    assert sorted(job["needs"]) == ["prepare", "release-image"]
    assert job["if"] == "vars.PUBGRADE_URL != '' && vars.PUBGRADE_REPOSITORY_ID != ''"
    assert job["runs-on"] == "ubuntu-latest"
    assert job["timeout-minutes"] == 10
    assert job["environment"] == "release"
    assert job["permissions"] == {}
    assert "continue-on-error" not in job
    (step,) = job["steps"]
    (pin,) = PUBGRADE_NOTIFY.findall((WORKFLOWS / "release.yml").read_text())
    assert step["uses"] == pin
    assert "if" not in step
    assert "continue-on-error" not in step
    # The image and tag that `release-image` tags: `${IMAGE_NAME}:${VERSION}`
    steps = {step["name"]: step for step in jobs["release-image"]["steps"]}
    assert 'tags=("${IMAGE_NAME}:${VERSION}")' in steps["Tag image"]["run"]
    version = "${{ needs.prepare.outputs.version }}"
    assert jobs["release-image"]["env"]["VERSION"] == version
    image = release["env"]["IMAGE_NAME"].removeprefix("docker.io/")
    assert step["with"] == {
        "url": "${{ vars.PUBGRADE_URL }}",
        "repository-id": "${{ vars.PUBGRADE_REPOSITORY_ID }}",
        "token": "${{ secrets.PUBGRADE_TOKEN }}",
        "image": f"{image}:{version}",
        "git-tag": "${{ github.ref_name }}",
    }
    for job_id, other in jobs.items():
        needs = other.get("needs", [])
        assert "notify" not in ([needs] if isinstance(needs, str) else needs), job_id


@pytest.mark.parametrize("latest", [True, False])
def test_release_tag_image_runs(tmp_path: Path, latest: bool) -> None:
    """The image tag that `notify` registers is the one `release-image` creates.

    Runs the script of the step `Tag image` with a stand-in for `docker`
    that records its arguments (and reports the expected digest for each
    tag), so that the test checks the tags the script creates, not its
    text. The release tag is `${IMAGE_NAME}:${VERSION}`, which `notify`
    registers without `docker.io/` (`test_release_notifies_pubgrade`).

    Args:
        tmp_path: The working directory of the step.
        latest: Whether the release is also tagged `latest`.
    """
    assert shutil.which("jq")
    log = tmp_path / "docker.log"
    image = "docker.io/elixircloud/cloud-registry"
    result = _run_step(
        "release-image",
        "Tag image",
        tmp_path,
        {
            "IMAGE_NAME": image,
            "VERSION": "1.2.3",
            "DIGEST": DIGEST,
            "LATEST": "true" if latest else "false",
        },
        {
            "docker": f'echo "$*" >> "{log}"\n'
            '[[ "$3" == "inspect" ]] && printf \'{"digest": "%s"}\' "$DIGEST"\n'
            "exit 0"
        },
    )
    assert result.returncode == 0, result.stdout + result.stderr
    created = [
        line.split()[4]
        for line in log.read_text().splitlines()
        if line.startswith("buildx imagetools create ")
    ]
    expected = [f"{image}:1.2.3"] + ([f"{image}:latest"] if latest else [])
    assert created == expected


def test_release_notify_pin_comment() -> None:
    """The pin of Pubgrade's action names its release (`# vX.Y.Z`).

    Dependabot bumps the pin only together with that comment.
    """
    assert PUBGRADE_NOTIFY.search((WORKFLOWS / "release.yml").read_text())


@pytest.mark.parametrize(
    ("extra", "rename", "tamper", "file", "sha256", "passes"),
    [
        pytest.param(None, None, False, CHART, None, True, id="good"),
        pytest.param(None, None, True, CHART, None, False, id="wrong-hash"),
        pytest.param("other.tgz", None, False, CHART, None, False, id="extra"),
        pytest.param(".hidden.tgz", None, False, CHART, None, False, id="hidden"),
        pytest.param(
            None, "cloud-registry-9.9.9.tgz", False, CHART, None, False, id="renamed"
        ),
        pytest.param(None, None, False, "../x.tgz", None, False, id="bad-name"),
        pytest.param(None, None, False, CHART, "abc", False, id="bad-hash"),
    ],
)
def test_release_chart_check_runs(
    tmp_path: Path,
    extra: str | None,
    rename: str | None,
    tamper: bool,
    file: str,
    sha256: str | None,
    passes: bool,
) -> None:
    """The chart check of `release-image` passes only for `prepare`'s chart.

    The step's script runs in a directory whose `dist/` holds the downloaded
    artifact. It needs GNU `sha256sum`, as on the GitHub runners.

    Args:
        tmp_path: The working directory of the step.
        extra: A file added to the artifact, if any.
        rename: The name the chart is renamed to in the artifact, if any.
        tamper: Whether the chart's content is changed after packaging.
        file: The chart file name output by `prepare`.
        sha256: The checksum output by `prepare` (that of the chart if None).
        passes: Whether the check passes.
    """
    dist = tmp_path / "dist"
    dist.mkdir()
    chart = dist / CHART
    chart.write_bytes(b"chart")
    digest = hashlib.sha256(chart.read_bytes()).hexdigest()
    if tamper:
        chart.write_bytes(b"other chart")
    if rename:
        chart.rename(dist / rename)
    if extra:
        (dist / extra).write_bytes(b"extra")
    result = _run_step(
        "release-image",
        "Check chart",
        tmp_path,
        {"FILE": file, "SHA256": sha256 or digest},
    )
    assert (result.returncode == 0) == passes, result.stdout + result.stderr


def test_release_assets_checked() -> None:
    """`publish` attaches only the chart and its signature, as made earlier.

    It checks both artifacts against the outputs of the jobs that made them
    (`test_release_assets_check_runs`) before it creates the release.
    """
    jobs = _load(WORKFLOWS / "release.yml")["jobs"]
    signing = jobs["release-image"]
    assert signing["outputs"] == {
        "chart_bundle_sha256": "${{ steps.sign-chart.outputs.sha256 }}"
    }
    steps = {step["name"]: step for step in signing["steps"]}
    assert steps["Sign chart"]["id"] == "sign-chart"
    upload = steps["Upload chart signature"]["with"]
    chart = "dist/${{ needs.prepare.outputs.chart_file }}"
    assert upload["path"] == f"{chart}.sigstore.json"
    assert upload["overwrite"] is True
    names = list(steps)
    assert names.index("Upload chart signature") < names.index("Tag image")

    publish = {step["name"]: step for step in jobs["publish"]["steps"]}
    assert list(publish) == [
        "Check out repository",
        "Download chart",
        "Download chart signature",
        "Check chart and signature",
        "Create release",
    ]
    assert publish["Download chart signature"]["with"]["name"] == upload["name"]
    assert publish["Check chart and signature"]["env"] == {
        "FILE": "${{ needs.prepare.outputs.chart_file }}",
        "SHA256": "${{ needs.prepare.outputs.chart_sha256 }}",
        "BUNDLE_SHA256": "${{ needs.release-image.outputs.chart_bundle_sha256 }}",
    }


def test_release_sign_chart_runs(tmp_path: Path) -> None:
    """Signing the chart records the SHA-256 of the signature's bundle.

    Args:
        tmp_path: The working directory of the step.
    """
    output = tmp_path / "output"
    result = _run_step(
        "release-image",
        "Sign chart",
        tmp_path,
        {"CHART": "chart.tgz", "GITHUB_OUTPUT": str(output)},
        # `cosign sign-blob --yes --bundle <bundle> <chart>`
        {"cosign": '[[ "$1 $5" == "sign-blob chart.tgz" ]] && printf bundle > "$4"'},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "chart.tgz.sigstore.json").read_bytes() == b"bundle"
    assert output.read_text() == f"sha256={hashlib.sha256(b'bundle').hexdigest()}\n"


@pytest.mark.parametrize(
    ("changes", "env", "passes"),
    [
        pytest.param({}, {}, True, id="good"),
        pytest.param({CHART: b"other"}, {}, False, id="chart"),
        pytest.param({f"{CHART}.sigstore.json": b"other"}, {}, False, id="bundle"),
        pytest.param({f"{CHART}.sigstore.json": None}, {}, False, id="no-bundle"),
        pytest.param({CHART: None}, {}, False, id="no-chart"),
        pytest.param({"other.tgz": b"x"}, {}, False, id="extra"),
        pytest.param({".hidden": b"x"}, {}, False, id="hidden"),
        pytest.param(
            {f"{CHART}.sigstore.json": None, "x.json": b"bundle"},
            {},
            False,
            id="renamed-bundle",
        ),
        pytest.param({}, {"FILE": "../x.tgz"}, False, id="bad-name"),
        pytest.param({}, {"SHA256": ""}, False, id="bad-hash"),
        pytest.param({}, {"BUNDLE_SHA256": ""}, False, id="bad-bundle-hash"),
    ],
)
def test_release_assets_check_runs(
    tmp_path: Path,
    changes: dict[str, bytes | None],
    env: dict[str, str],
    passes: bool,
) -> None:
    """Only the packaged chart and its signature pass `publish`.

    Args:
        tmp_path: The working directory of the step, whose `dist/` holds the
            downloaded artifacts.
        changes: Files changed in the artifacts: their content, or `None`
            for a missing file.
        env: Changed outputs of the jobs that made the artifacts.
        passes: Whether the check passes.
    """
    files: dict[str, bytes] = {CHART: b"chart", f"{CHART}.sigstore.json": b"bundle"}
    outputs = {
        "FILE": CHART,
        "SHA256": hashlib.sha256(files[CHART]).hexdigest(),
        "BUNDLE_SHA256": hashlib.sha256(files[f"{CHART}.sigstore.json"]).hexdigest(),
    }
    dist = tmp_path / "dist"
    dist.mkdir()
    for name, content in {**files, **changes}.items():
        if content is not None:
            (dist / name).write_bytes(content)
    result = _run_step(
        "publish", "Check chart and signature", tmp_path, {**outputs, **env}
    )
    assert (result.returncode == 0) == passes, result.stdout + result.stderr


def test_release_version_tag_checked_first() -> None:
    """An image tag `X.Y.Z` of another digest stops the run before it signs.

    A re-run of all jobs builds a new digest. `release-image` checks the
    version tag right after the chart, before it logs in to Docker Hub,
    attests, signs or tags anything. The script itself is tested by
    `test_release_version_tag_check_runs`.
    """
    job = _load(WORKFLOWS / "release.yml")["jobs"]["release-image"]
    steps = {step["name"]: step for step in job["steps"]}
    names = [step["name"] for step in job["steps"]]
    assert len(names) == len(steps)
    check = steps["Check version tag"]
    assert "if" not in check
    assert "continue-on-error" not in check
    assert names.index("Check chart") < names.index("Check version tag")
    for later in (
        "Log in to Docker Hub",
        "Attest build provenance",
        "Sign image",
        "Attest chart provenance",
        "Sign chart",
        "Tag image",
    ):
        assert names.index("Check version tag") < names.index(later), later


@pytest.mark.parametrize(
    ("docker", "message"),
    [
        pytest.param('echo "ERROR: $4: not found" >&2; exit 1', None, id="no-tag"),
        pytest.param(
            'echo "ERROR: manifest unknown" >&2; exit 1', None, id="manifest-unknown"
        ),
        pytest.param(f'echo \'{{"digest": "{DIGEST}"}}\'', None, id="same-digest"),
        pytest.param(
            f'echo warning >&2; echo \'{{"digest": "{DIGEST}"}}\'',
            None,
            id="same-digest-with-warning",
        ),
        pytest.param(
            f'echo \'{{"digest": "{OTHER_DIGEST}"}}\'',
            f"points to {OTHER_DIGEST}",
            id="other-digest",
        ),
        pytest.param("echo '{}'", "points to null", id="no-digest"),
        pytest.param("true", "Can't check whether", id="no-output"),
        # Errors of the registry or the network aren't a missing tag
        pytest.param(
            'echo "ERROR: 429 Too Many Requests" >&2; exit 1',
            "Can't check whether",
            id="rate-limit",
        ),
        pytest.param(
            'echo "ERROR: lookup registry-1.docker.io: host not found" >&2; exit 1',
            "Can't check whether",
            id="network",
        ),
    ],
)
def test_release_version_tag_check_runs(
    tmp_path: Path, docker: str, message: str | None
) -> None:
    """Only no version tag, or one of this run's digest, passes.

    Args:
        tmp_path: The working directory of the step.
        docker: Stand-in for `docker buildx imagetools inspect <image>`.
        message: Part of the error, or `None` if the check passes.
    """
    assert shutil.which("jq")
    arguments = "buildx imagetools inspect docker.io/o/i:1.2.3 --format"
    result = _run_step(
        "release-image",
        "Check version tag",
        tmp_path,
        {"IMAGE_NAME": "docker.io/o/i", "VERSION": "1.2.3", "DIGEST": DIGEST},
        {"docker": f'[[ "$*" == "{arguments} "* ]] || exit 9\n{docker}'},
    )
    output = result.stdout + result.stderr
    assert (result.returncode == 0) == (message is None), output
    if message is not None:
        assert message in output


def _credential_jobs() -> list[tuple[str, str, dict[str, Any]]]:
    """List the jobs that hold publishing credentials.

    These are the jobs of all workflows that run in an environment
    (`environment:`, which holds the Docker Hub secrets), use a Docker Hub
    secret directly, or may sign or write (`id-token`, `contents`,
    `packages` or `attestations` permission `write`, or `write-all`, also
    inherited from the workflow's permissions). No workflow passes a
    secret to all its jobs (workflow-level `env:`).

    Returns:
        The workflow file name, job ID and job of each such job.
    """
    jobs = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        workflow = _load(path)
        assert "secrets." not in yaml.safe_dump(workflow.get("env", {})), path
        for job_id, job in workflow["jobs"].items():
            # Jobs without permissions of their own inherit the workflow's
            permissions = job.get("permissions", workflow.get("permissions", {}))
            writes = permissions == "write-all" or (
                isinstance(permissions, dict)
                and any(
                    permissions.get(scope) == "write"
                    for scope in ("id-token", "contents", "packages", "attestations")
                )
            )
            if (
                "environment" in job
                or "secrets.DOCKERHUB" in yaml.safe_dump(job)
                or writes
            ):
                jobs.append((path.name, job_id, job))
    return jobs


def _commands(step: dict[str, Any]) -> list[str]:
    """Split the script of a step into commands.

    Args:
        step: A step of a job.

    Returns:
        The commands of the step's `run` script: its lines, with
        continuation lines joined, split at `;`, `&&`, `||` and `|`, with
        whitespace normalised.
    """
    lines = step.get("run", "").replace("\\\n", " ").splitlines()
    return [
        " ".join(command.split())
        for line in lines
        for command in re.split(r"&&|\|\||;|\|", line)
        if command.strip()
    ]


# pip (also `pip3`, `pip3.13`, `"<venv>/bin/pip"`, with global options and
# their values) commands that install or build packages; the latter runs
# their build backends
PIP = re.compile(r"\bpip[0-9.]*[\"']?(\s+\S+)*?\s+(install|wheel|download)\b")
# The only options of an install in a job with credentials, besides `-r`
HASH_CHECKED = ["--require-hashes", "--only-binary", ":all:", "--no-deps"]
# Other installers, and builds that install build requirements
INSTALLERS = re.compile(
    r"\b(pipx|pipenv|easy_install|uvx|pip-sync|poetry|pdm|hatch|conda|mamba|micromamba"
    r"|uv\s+(pip|tool|sync|run|add|build|venv)|python[0-9.]*\s+-m\s+build)\b"
)


def test_credential_jobs_found() -> None:
    """The jobs that publish images are found as credential jobs."""
    found = {(name, job_id) for name, job_id, _ in _credential_jobs()}
    assert {
        ("ci.yml", "push"),
        ("ci.yml", "publish"),
        ("release.yml", "push"),
        ("release.yml", "release-image"),
        ("release.yml", "publish"),
    } <= found


@pytest.mark.parametrize(
    ("command", "found"),
    [
        pytest.param("pip install foo", True, id="pip"),
        pytest.param("pip3.13 install foo", True, id="versioned"),
        pytest.param('"${VENV}/bin/pip" install foo', True, id="venv"),
        pytest.param("python -m pip wheel .", True, id="wheel"),
        pytest.param("pip download foo", True, id="download"),
        pytest.param("pip -q install foo", True, id="global-option"),
        pytest.param("pip --log pip.log install foo", True, id="option-value"),
        pytest.param(
            "python -m pip --disable-pip-version-check install foo",
            True,
            id="global-options",
        ),
        pytest.param("pip list", False, id="list"),
        pytest.param("echo pipeline install", False, id="other-word"),
    ],
)
def test_pip_pattern(command: str, found: bool) -> None:
    """The pattern finds pip commands that install or build packages.

    Args:
        command: A command.
        found: Whether the pattern finds it.
    """
    assert bool(PIP.search(command)) == found


@pytest.mark.parametrize(
    "command",
    [
        "pipx run foo",
        "pipenv install",
        "uv sync",
        "uv build",
        "python -m build",
        "poetry install",
        "conda install foo",
        "micromamba install foo",
    ],
)
def test_installers_pattern(command: str) -> None:
    """The pattern finds other installers and builds.

    Args:
        command: A command.
    """
    assert INSTALLERS.search(command)


def test_commands_split() -> None:
    """Commands chained on one line are checked one by one."""
    step = {"run": "pip install -r r.txt && pip install foo; echo a | tee b\n"}
    assert _commands(step) == [
        "pip install -r r.txt",
        "pip install foo",
        "echo a",
        "tee b",
    ]


def test_credential_jobs_install_hash_checked() -> None:
    """Jobs with publishing credentials install Python packages hash-checked.

    A compromised release of a package installed unpinned would run code in
    a job that holds registry credentials. So every pip command there that
    installs or builds packages is a `pip install` of exported locked
    requirements (`-r`) with hash checks, as wheels only and without
    resolving anything else, and no other installer is used. Actions
    (`uses:`) are pinned by commit and not checked here.
    """
    for name, job_id, job in _credential_jobs():
        for step in job["steps"]:
            for command in _commands(step):
                where = (name, job_id, step.get("name"), command)
                assert not INSTALLERS.search(command), where
                if match := PIP.search(command):
                    assert match.group(2) == "install", where
                    # Exactly these options and one requirements file (no
                    # other files, packages or options)
                    options = shlex.split(command[match.end() :])
                    assert options.count("-r") == 1, where
                    file = options.index("-r")
                    assert options[file + 1].startswith("$"), where
                    rest = options[:file] + options[file + 2 :]
                    assert rest == HASH_CHECKED, where


def _derive_version() -> dict[str, Any]:
    """Get the step of the `push` job of `ci.yml` that derives the version.

    Returns:
        The step.
    """
    jobs = _load(WORKFLOWS / "ci.yml")["jobs"]
    steps = {step["name"]: step for step in jobs["push"]["steps"]}
    names = list(steps)
    # Before the job logs in to Docker Hub
    assert names.index("Derive version") < names.index("Log in to Docker Hub")
    return steps["Derive version"]


def test_dev_version_from_locked_build_requirements() -> None:
    """The `push` job of `ci.yml` derives the version with the locked tools.

    setuptools-scm and its dependencies are the `build-system` group of
    `uv.lock`, exported by the uv image of the `Dockerfile` (pinned by
    digest), as the image build installs them, and run from the virtual
    environment they are installed into (with hash checks, see
    `test_credential_jobs_install_hash_checked`).
    """
    script = " ".join(_commands(_derive_version()))
    assert '"${uv_image}" export --frozen --only-group build-system' in script
    assert "--no-emit-project" in script
    assert "--network none" in script
    # pip installs exactly the exported requirements
    assert '--project /src > "${requirements}"' in script
    assert '--no-deps -r "${requirements}"' in script
    assert re.search(r"build-env/bin/python\"? -m setuptools_scm", script)


def test_dev_version_uv_image() -> None:
    """The step finds the uv image of the `Dockerfile`, with its digest.

    The step's `sed` command runs against the `Dockerfile`, as in the step
    (GNU `sed`, as on the GitHub runners).
    """
    sed = shutil.which("sed")
    assert sed
    (command,) = [
        command
        for command in _commands(_derive_version())
        if command.startswith('uv_image="$(sed ')
    ]
    args = shlex.split(command.removeprefix('uv_image="$(').removesuffix(')"'))
    assert args[0] == "sed"
    assert args[-1] == "Dockerfile"
    result = subprocess.run(  # noqa: S603 (fixed arguments, no shell)
        [sed, *args[1:]],
        capture_output=True,
        text=True,
        cwd=ROOT,
        check=True,
    )
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    match = re.search(r"^FROM (ghcr\.io/astral-sh/uv:\S+) AS uv$", dockerfile, re.M)
    assert match
    assert re.fullmatch(r"ghcr\.io/astral-sh/uv:[^@]+@sha256:[0-9a-f]{64}", match[1])
    assert result.stdout == match[1] + "\n"


# `uv sync`, also with options before the subcommand
UV_SYNC = re.compile(r"\buv\s+(\S+\s+)*?sync\b")
# The jobs of `ci.yml` that install the app's dependencies, with their extra
LOCKED_JOBS = {"lint": "dev", "test": "dev", "chart": "dev", "docs": "docs"}


@pytest.mark.parametrize(("job_id", "extra"), LOCKED_JOBS.items())
def test_jobs_on_lock(job_id: str, extra: str) -> None:
    """The jobs that install the app's dependencies install the locked ones.

    They run on the versions of `uv.lock`, as the image does, so that pull
    requests that change only the lock (e.g., Dependabot's) are tested on
    it, with uv of a pinned `astral-sh/setup-uv`; no pip command installs
    anything.

    Args:
        job_id: The ID of the job.
        extra: The extra that the job installs.
    """
    job = _load(WORKFLOWS / "ci.yml")["jobs"][job_id]
    steps = {step.get("name"): step for step in job["steps"]}
    uv = steps["Set up uv"]
    assert re.fullmatch(r"astral-sh/setup-uv@[0-9a-f]{40}", uv["uses"])
    commands = _commands(steps["Install dependencies"])
    (sync,) = [shlex.split(command) for command in commands if UV_SYNC.search(command)]
    assert "--locked" in sync, (job_id, sync)
    assert "--frozen" not in sync, (job_id, sync)
    extras = {
        value
        for option, value in zip(sync, [*sync[1:], ""], strict=True)
        if option == "--extra"
    } | {
        token.removeprefix("--extra=") for token in sync if token.startswith("--extra=")
    }
    assert extras == {extra}, (job_id, sync)
    assert "--all-extras" not in sync, (job_id, sync)
    # Later steps run the tools of `.venv`
    assert 'echo "${PWD}/.venv/bin" >> "$GITHUB_PATH"' in commands, job_id
    names = list(steps)
    assert names.index("Set up Python") < names.index("Set up uv")
    assert names.index("Set up uv") < names.index("Install dependencies")


def _allowed_install(command: str) -> bool:
    """Check whether a command of a job without credentials may install.

    Allowed are `uv sync --locked`, `pipx run` of a pinned tool (`--spec
    <name>==<version>`, e.g., cffconvert in `lint`, in its own environment)
    and `python -m build` (the build of the distributions in `lint`, with
    build requirements from the index, as the editable install of the app).

    Args:
        command: A command.

    Returns:
        Whether the command is allowed.
    """
    tokens = shlex.split(command)
    if UV_SYNC.search(command):
        return "--locked" in tokens
    if command.startswith("pipx run --spec "):
        return "==" in tokens[3]
    return command == "python -m build"


@pytest.mark.parametrize(
    ("command", "allowed"),
    [
        pytest.param("uv sync --locked --extra dev", True, id="sync-locked"),
        pytest.param("uv sync --extra dev", False, id="sync"),
        pytest.param("env X=1 uv sync", False, id="sync-env"),
        pytest.param("uv --quiet sync", False, id="sync-option"),
        pytest.param("pipx run --spec foo==1.0 foo", True, id="pipx-pinned"),
        pytest.param("pipx run --spec foo>=1 foo", False, id="pipx-range"),
        pytest.param("pipx run foo", False, id="pipx"),
        pytest.param("uvx ruff", False, id="uvx"),
        pytest.param("python -m build", True, id="build"),
    ],
)
def test_allowed_install(command: str, allowed: bool) -> None:
    """Only locked syncs, pinned `pipx run` and the build may install.

    Args:
        command: A command.
        allowed: Whether it is allowed.
    """
    assert _allowed_install(command) == allowed


def test_no_unlocked_installs() -> None:
    """No job installs Python packages other than from the lock.

    No pip command installs anything, except the hash-checked installs of
    jobs with credentials (`test_credential_jobs_install_hash_checked`), and
    other installers are used only as `_allowed_install` allows.
    """
    credential = {(name, job_id) for name, job_id, _ in _credential_jobs()}
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for job_id, job in _load(path)["jobs"].items():
            if (path.name, job_id) in credential:
                continue
            for step in job.get("steps", []):
                for command in _commands(step):
                    where = (path.name, job_id, step.get("name"), command)
                    assert not PIP.search(command), where
                    if INSTALLERS.search(command) or UV_SYNC.search(command):
                        assert _allowed_install(command), where


def test_uv_version_locked() -> None:
    """Every `astral-sh/setup-uv` step installs the uv locked in `uv.lock`.

    The action reads the version from the lock (`version-file`), where uv is
    a dev dependency; it fails if the lock has none. Dependabot bumps it
    with the other locked packages.
    """
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    assert [package for package in lock["package"] if package["name"] == "uv"]
    setups = [
        (path.name, job_id, step)
        for path in sorted(WORKFLOWS.glob("*.yml"))
        for job_id, job in _load(path)["jobs"].items()
        for step in job.get("steps", [])
        if step.get("uses", "").startswith("astral-sh/setup-uv@")
    ]
    assert setups
    for name, job_id, step in setups:
        assert step["with"] == {"version-file": "uv.lock"}, (name, job_id)
