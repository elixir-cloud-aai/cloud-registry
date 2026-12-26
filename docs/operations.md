# Operations

Tasks of the admins of a deployment (see [Admins](access-control.md#admins))
and the logs that record them. Admins also [verify
services](api.md#verified-services) and resolve conflicts over [duplicate
services](api.md#duplicate-services). Before deploying, operators can
[verify the images and charts](#verifying-images-and-charts).

## Audit logs

For auditing, the app logs (at level `INFO`) who changed which roles of whom
(users or groups) on which service, who deleted services, and who verified
services or removed their verifications (also by updating their URL or API
type). Role changes are logged by FOCA's ownership helpers (logger
`foca.security.access_control.ownership`), naming the service by its path,
e.g., `Role 'maintainer' on '/ga4gh/registry/v1/services/ABC123' granted to
user '<user-id>' by user '<user-id>' (previous roles: none)`, with the
users' identifiers (namespaced by issuer, see [User
identifiers](configuration.md#user-identifiers)); deletions and
verifications by the app (loggers `cloud_registry.*`). The app also logs
who created, revoked, removed and accepted
[invitations](access-control.md#invitations)
(by invitation and service identifier, never with tokens) and which ones it
deleted because their creator was no longer an owner, or their creator's roles
were revoked, as well as
registrations refused by the [limit of services per
user](configuration.md#services-per-user) and corrections of the counters on
startup. A role granted by invitation appears in FOCA's log as granted by
the user who accepted it: the app's log line of the acceptance names the
invitation, whose creator the invitations of the service list (`createdBy`,
with `?includeAccepted=true`) until it expires.
Changes via the [permissions API](#permissions-api) are not logged by
the app itself: FOCA logs the requests (method, route and client address; the
path at `DEBUG`) and the identifiers of the added, updated or deleted policy
rules, but not who changed them, or how.

## Permissions API

FOCA also serves its permissions API at `/admin/access-control/permissions`
(not part of the registry's API specification), which lists, adds, changes and
deletes the stored policy rules directly. Only admins can use it. Use the
registry's endpoints (see [Access control](access-control.md)) to manage roles
on services: the permissions API bypasses the registry's checks, e.g., it can
remove the last owner of a service (without `409 Conflict`) and leaves the
stored names of users (see `GET /services/{serviceId}/permissions`) in place.
The configured policies (`security.access_control.policies`) are managed on
startup and can't be changed via the API. Rules must name users as `GET /me`
returns them (`user:<userId>`): rules for users named without the namespace of
a trusted issuer are refused (`400 Bad Request`, code `unknown-user`), as they
would apply to nobody
(see [User identifiers](configuration.md#user-identifiers)). Stored ones can
still be deleted.

### Making users admins

Add users to a group mapped to the role `admin` to make them admins (see
[Admins](access-control.md#admins)).

The role is opt-in ([admin mode](access-control.md#admin-mode)), so the
permissions API refuses rules that grant it (`400 Bad Request`), e.g.,
`{"policy_type": "g", "rule": {"v0": "user:<user-id>", "v1": "admin"}}`, as
users would then be admins without opting in. Requests to the API need admin
mode (header `X-Request-Roles: admin`). The API is served like the registry's
endpoints (e.g., the Helm chart's Ingress routes all paths); to keep it off
the internet, route only `/ga4gh/registry/v1/` through a reverse proxy (see
[Ingress](deployment.md#ingress) for the Helm chart).

## Verifying images and charts

Since the first release, images on Docker Hub (`elixircloud/cloud-registry`)
are built by this repository's workflows on GitHub Actions, with an SBOM and
the build provenance attached as attestations, a [GitHub artifact
attestation](https://docs.github.com/en/actions/concepts/security/artifact-attestations)
of their provenance, and a keyless [Sigstore](https://www.sigstore.dev/)
signature. To check that an image was built by the release workflow, run
(with the [GitHub CLI](https://cli.github.com/) or
[cosign](https://docs.sigstore.dev/cosign/system_config/installation/) 3 or
later, which reads the signatures in the Sigstore bundle format):

```bash
gh attestation verify oci://docker.io/elixircloud/cloud-registry:{{ version }} \
    --repo elixir-cloud-aai/cloud-registry \
    --signer-workflow elixir-cloud-aai/cloud-registry/.github/workflows/release.yml \
    --source-ref refs/tags/v{{ version }}
cosign verify docker.io/elixircloud/cloud-registry:{{ version }} \
    --certificate-oidc-issuer https://token.actions.githubusercontent.com \
    --certificate-identity https://github.com/elixir-cloud-aai/cloud-registry/.github/workflows/release.yml@refs/tags/v{{ version }}
```

These are the commands for the latest release, `{{ version }}`: replace
it with the version to verify. `--source-ref` and the ref in
`--certificate-identity` check that the workflow ran for the release tag,
not for another branch. Images of commits on `dev`
(`dev`, `sha-<commit>`) are signed and attested by the CI workflow instead:
use `--signer-workflow
elixir-cloud-aai/cloud-registry/.github/workflows/ci.yml`,
`--source-ref refs/heads/dev` and `--certificate-identity
https://github.com/elixir-cloud-aai/cloud-registry/.github/workflows/ci.yml@refs/heads/dev`.
The workflow files were renamed after 0.4.0: 0.4.0 was signed by
`release.yaml` (use it instead of `release.yml` to verify 0.4.0), and images
of commits on `dev` built before the rename by `checks.yaml` instead of
`ci.yml`.
To show an image's SBOM or
provenance, run:

```bash
docker buildx imagetools inspect docker.io/elixircloud/cloud-registry:{{ version }} \
    --format '{{ json .SBOM }}'
docker buildx imagetools inspect docker.io/elixircloud/cloud-registry:{{ version }} \
    --format '{{ json .Provenance }}'
```

The Helm chart attached to a release (`cloud-registry-{{ chart_version }}.tgz`) has a
GitHub artifact attestation of its provenance and a Sigstore bundle with its
signature (`cloud-registry-{{ chart_version }}.tgz.sigstore.json`, attached too):

```bash
gh release download v{{ version }} --repo elixir-cloud-aai/cloud-registry \
    --pattern 'cloud-registry-{{ chart_version }}.tgz*'
gh attestation verify cloud-registry-{{ chart_version }}.tgz \
    --repo elixir-cloud-aai/cloud-registry \
    --signer-workflow elixir-cloud-aai/cloud-registry/.github/workflows/release.yml \
    --source-ref refs/tags/v{{ version }}
cosign verify-blob cloud-registry-{{ chart_version }}.tgz \
    --bundle cloud-registry-{{ chart_version }}.tgz.sigstore.json \
    --certificate-oidc-issuer https://token.actions.githubusercontent.com \
    --certificate-identity https://github.com/elixir-cloud-aai/cloud-registry/.github/workflows/release.yml@refs/tags/v{{ version }}
```

Images are scanned for known vulnerabilities with [Trivy](https://trivy.dev/)
in CI and again before a release is published (both fail on fixable critical
and high vulnerabilities), and the `latest` image weekly. The repository's
code scanning alerts show the findings that have a fix, which the maintainers
can act on; findings without a fix (often OS packages of the base image)
appear there once a fix is released. The weekly scan also keeps a full report,
those findings included, as a workflow artifact of each run. Since the first
release, the published images (releases and `dev`) are the scanned ones: the
workflows push each image by digest, untagged, scan exactly that digest, and
only if the scan passes (no fixable critical or high vulnerabilities, except
accepted ones) sign and tag it.
