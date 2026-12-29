# Upgrading

The [release notes](changelog.md) list the breaking changes of each release,
e.g., [of 0.4.0](releases/0.4.0.md#breaking-changes), and link the upgrade
steps on this page. Upgrades of Helm releases are described in
[Deployment](deployment.md#upgrades). This page describes how to upgrade, and
how existing setups and data are affected.

The steps add up: when skipping versions, apply the sections of all versions in
between, starting with the oldest, which is the lowest on this page. Where
sections advise different rollouts, follow the strictest (e.g., upgrade with the
app scaled to 0 replicas). 1.0.0rc2 starts with a fresh database (see [From
1.0.0rc1](#from-100rc1)): when upgrading to it or later, skip what the sections
below say about stored data (e.g., fixes with `mongosh` or migrations of stored
subjects). Their steps for the config, the deployment and clients still apply.

## From 1.0.0rc2

**FOCA 0.25: user identifiers.** The app now builds on FOCA 0.25 (from 0.22; see
FOCA's migration guides for
[0.23](https://foca.readthedocs.io/en/v0.25.0/migration-0.23/) and
[0.24](https://foca.readthedocs.io/en/v0.25.0/migration-0.24/); 0.25 needs no
changes). Since 0.23, it namespaces the identifiers of users by issuer also if only one issuer
is trusted (see [User identifiers](configuration.md#user-identifiers)), for
example, `https://login.example.org/oidc/|abc123` instead of `abc123`. Before, a
deployment that trusts a single issuer stored its users bare: their roles on
services, roles granted via the permissions API, the service types they
added, the services they registered (for the [limit of services per
user](configuration.md#services-per-user)), their display names, and the
[invitations](access-control.md#invitations) they created or accepted. These then
no longer match them, so without one of the following, the users lose their roles.
Back up the database and choose one before you upgrade:

- **Recommended for existing deployments:** keep the subjects of the issuer
  bare (`namespace: ""`), so that nothing needs to be migrated and user
  identifiers don't change:

    ```yaml
    security:
        auth:
            issuers:
                - issuer: https://login.example.org/oidc/
                  namespace: ""
    ```

- **Otherwise:** upgrade with the default (or a `namespace` of the issuer's
  own), then namespace the stored identifiers with the app's migration right
  after the rollout, as described for [several token
  issuers](#several-token-issuers) (`python -m
  cloud_registry.namespace_subjects <namespace>`; the argument is the
  namespace, by default the issuer). Users who gave owners their identifier
  (`userId` of `GET /me`) must give the namespaced one from then on. Before you
  upgrade, prepare for the [memory](#memory-for-the-migration) and the
  [slashes](#slashes-in-user-identifiers) that this needs (see below). Choose
  this if subjects of the issuer contain `|` (for example, `auth0|123`) and you
  may trust a second issuer later: FOCA then refuses such subjects if they are
  bare (`401 Unauthorized`).

### Memory for the migration

The migration, also with `--dry-run`, loads the app a second time in the app's
container: about 165 MiB in total with one Gunicorn worker (measured: 95 MiB for the
app alone, at most 163 MiB with the migration). It needs a memory limit of at least
256 MiB, which is the new default of the Helm chart (before, 128 MiB). If you set
`cloudRegistry.resources` yourself, or don't use the chart, raise the limit before you
upgrade; with less, the migration or the app may be stopped for lack of memory, also
in a dry run. If that happens, raise the limit and run the migration again: it keeps
what it has namespaced already.

### Slashes in user identifiers

By default, namespaced identifiers contain the URL of the issuer, and so do the paths
in which owners name users (`/services/{serviceId}/permissions/users/{userId}`). All
proxies in front of the app must pass encoded slashes (`%2F`) on unchanged and must
not merge adjacent slashes; otherwise, granting a role to these users returns `400 Bad
Request` (code `unknown-user`), and revoking one `404 Not Found`. Some proxies change
such paths by default, for example, Envoy Gateway: see [Encoded
slashes](deployment.md#encoded-slashes) for its settings. If you can't configure a
proxy accordingly, give the issuer a short `namespace` without slashes (for example,
`login`):

- It only helps if the issuer's subjects contain no slashes themselves. If they do, the
  proxies must keep them in any case, also if you keep the subjects bare: with
  `https://` merged to `https:/`, a role may even be granted to an identifier that
  belongs to nobody, without an error.
- No subject of the issuer may start with the namespace and a `|` (for example, no
  subject `login|123` with the namespace `login`): the migration would take such a stored
  user for namespaced already, and the user with the subject `123` would get their roles.
- Set it in the same rollout as the new version, not before (1.0.0rc2 applies it, too, so
  users would lose their roles until the migration), and run the migration with it. It
  must not change later.

### Startup warning of bare users

FOCA logs the warning "Stored policy rules name users without the namespace of a trusted
issuer" on startup and suggests its command `foca namespace-subjects`. **Don't use that
command:** it only rewrites the roles, not the other stored users listed above. What to
do depends on whose users these are, so look at the stored rules first (for example,
with the [permissions API](operations.md#permissions-api)):

- **Bare users** (for example, `user:abc123`), right after the upgrade of a deployment
  that trusted a single issuer without a `namespace`: these users have lost their roles.
  Run the app's migration (`python -m cloud_registry.namespace_subjects <namespace>`, see
  above), also if you ran FOCA's command already. Or, if no user has used the new version
  yet and you didn't run FOCA's command, set `namespace: ""` for the issuer and restart
  the app.
- **Users with the namespace of another issuer** (for example,
  `user:https://login.other.org/|abc123`), which the app no longer trusts, or whose
  `namespace` changed: do neither. `namespace: ""` would take the roles of the users of the
  trusted issuer, and the migration would add its namespace to the users of the other one.
  Trust the other issuer again with its former namespace, or delete the rules.

If the rules name both, don't run the migration until the second kind is resolved.

**Don't set `namespace: ""` once users have used the new version,** or after either
command: what is stored with namespaced identifiers since then no longer matches its
users, and no command turns it back. If you grant the roles again as an admin, the rest
still doesn't match: the numbers of services that count for the [limit of services per
user](configuration.md#services-per-user) (users can exceed it), added service types,
display names, invitations and failed operations. To keep the subjects bare nevertheless,
stop the app, restore a backup of the database from before the upgrade, and set
`namespace: ""` before you start the new version again; changes since the backup are
lost. If you have set it too late already, remove it again and run the migration, which
namespaces what was stored bare and keeps the rest.

### Going back

Before you go back to an earlier version after the migration, set `namespace:
https://login.example.org/oidc/` (the namespace that you migrated to) for the
issuer: earlier versions keep the subjects of a single issuer bare unless it has
a `namespace`, so that all users would lose their roles.

### Other changes of FOCA

Also check:

- Overlays whose configured rules (`security.access_control.policies`) name
  bare users (for example, `[g, "user:abc123", ...]`): the app refuses to start
  while the issuer namespaces its subjects; namespace them, or keep the
  subjects bare. The base config names no users.
- Clients and scripts of the endpoints for managing roles and of FOCA's
  [permissions API](operations.md#permissions-api) name users as `GET /me`
  returns them. Users that no trusted issuer has, for example, bare users while
  the issuer namespaces its subjects, can no longer be granted roles (since FOCA
  0.24): both return `400 Bad Request`, with the code `unknown-user` in `errors`.
  Stored roles and rules of such users stay, but apply to nobody; they can still
  be listed, revoked (except that of the only owner of a service) and deleted.
- Such users no longer count as other owners of a service: an owner can't be
  removed or downgraded (`409 Conflict`, code `last-owner`) if all others are
  such users, for example, bare owners before the migration ran.
- The permissions API rejects invalid rules, identifiers and pages with the
  invalid fields in `errors` (with `type` and `code` `invalid-request`, as
  the registry's own endpoints), instead of a plain `400 Bad Request` with
  only a `detail`.
- Logs (for example, of role changes, see [Operations](operations.md)) and
  stored fields that name users (for example, `createdBy` of invitations,
  `userId` of failed operations) carry the namespaced identifiers.
- Values with a final line break are refused (`400`, `pattern-mismatch`) by
  parameters and fields with a `pattern` ending in `$`, for example, page tokens
  (`pageToken`), whose `detail` is now FOCA's.

### Image

The image no longer has these findings of the FOCA 0.22.0 base image, all of them
fixed in its Debian packages: CVE-2026-124851 (`libzstd1`), CVE-2026-136270
(glibc), CVE-2026-107494 and CVE-2026-124709 (OpenSSL), and CVE-2026-150246
(shadow-utils). It also has wcmatch 13.0.2, which fixes CVE-2026-141598.

### Requests

The size limit of request bodies (`server.max_content_length`, 1 MiB) stays as it is.
The image now has Gunicorn 27 (from 26), which rejects some requests with `400 Bad
Request` that it accepted before:

- Paths with raw non-ASCII characters: clients must percent-encode user identifiers
  and groups in paths (for example, with `encodeURIComponent()`), as URLs require.
- Requests with a `Transfer-Encoding` that doesn't end with `chunked`, for example,
  `identity`: clients must not send it.

After a `413 Content Too Large`, the connection is often closed, although the response
doesn't announce it, so the next request of a client that reuses the connection can fail:
send it again on a new connection (see
[foca#897](https://github.com/elixir-cloud-aai/foca/issues/897)).

### Front end

The latest release of
[cloud-registry-ui](https://github.com/elixir-cloud-aai/cloud-registry-ui) at the time of
this release, 1.0.0-rc2, hasn't been tested with this version, and doesn't show [failed
operations](#failed-operations).

### Sync now

[Syncs that users start](api.md#synced-services) (`PUT
/services/{serviceId}/sync`) fetch each service at most once a minute; sooner,
they return `429 Too Many Requests` with `Retry-After`, without a fetch. Clients
that offer "sync now" should say when to try again. The time of the last one per
service is stored in the new collection `sync_requests`, which the app creates on
startup, with a TTL index that removes its documents after an hour. During a
rolling upgrade, replicas of the old version don't apply the minute yet, so to have
it hold from the start, upgrade with the app scaled to 0 replicas. The minute,
like the other limits and the claims of syncs, relies on the clocks of the
replicas being in sync (e.g., NTP, as on Kubernetes nodes).

### Failed operations

Failed imports, registrations, updates and syncs are recorded in the new collection
`failures` and listed by [`GET /failures`](api.md#failed-operations), for admins, owners
and the users who acted. The app creates the collection on startup, with a TTL index
that removes failures after 30 days
(`custom.endpoints.services.failures.keep_days`, see [Failed
operations](configuration.md#failed-operations)). They name the users who acted, so check
the default against your privacy statement.

The new rule `list-failures` lets authenticated users list failures:

- Overlays that give `security.access_control.policies` as a list replace all rules of the
  base config, so add the rule, or `GET /failures` returns `403 Forbidden` to all but
  admins:

    ```yaml
    - [p, "*", /ga4gh/registry/v1/failures, GET]
    ```

- Each instance of the app stores its configured rules when it starts, in place of those
  stored before. So if an instance of 1.0.0rc2 restarts during a rolling upgrade, it removes
  the rule for all instances, until the next one of this version starts. To rule that out,
  upgrade with the app scaled to 0 replicas, or restart the app once after the rollout.

## From 1.0.0rc1

**This version needs a fresh database: data is not kept, and there is no
migration.** The fields that the registry adds to the API and stores moved to
camelCase (see [API style](api.md#api-style)), so this version can't read what
earlier versions stored. It refuses to start if it finds such data or indexes
(also after only emptying the collections), naming the collections. This also holds for upgrades from any earlier version:

1. Scale the app to 0 replicas.
2. Point it to an empty database (e.g., a new volume), or delete the database
   `serviceStore`. Back up what you want to keep first, and register services,
   service types and roles again through the API.
3. Upgrade the app and the clients together, e.g.,
   [cloud-registry-ui](https://github.com/elixir-cloud-aai/cloud-registry-ui) to
   its 1.0.0-rc2.

Going back to 1.0.0rc1 needs its database, as it was.

**Outgoing requests:** the registry now fetches service info from public
addresses when users [import it](api.md#importing-service-info) and for
[syncs](api.md#synced-services), so it needs outgoing connections, on top of those to
the token issuers; nothing changes if they are blocked, except that imports fail and
synced services become `out-of-sync`. It adds the collections
`service_info_fetches` and `notification_dismissals`, and the policy rules
`import-service-info`, `owners-sync-services`, `maintainers-sync-services`,
`get-service-sync`, `list-syncs`, `list-notifications` and
`dismiss-notifications`, which overlays that give `policies` as a list must include.
[Sync](api.md#synced-services) is available by default, so owners can turn it on for
their services: each worker then runs a background thread, which queries the database
once a minute and fetches service info, by default every 24 hours per service (the
index it uses is created on startup); set
`custom.endpoints.services.service_info.sync: false` to [prevent
it](configuration.md#service-info-sync). The Helm chart has an optional policy
for the [app's connections](deployment.md#the-apps-connections).

**FOCA 0.21:** the app now builds on FOCA 0.21 (see [FOCA's migration
guide](https://foca.readthedocs.io/en/v0.21.0/migration-0.21/)), whose stricter
request checks change some responses, so check clients that rely on them:

- Query parameters that an operation doesn't declare now return `400 Bad Request`
  on all operations, including `GET /services`, `GET /service-info` and `POST
  /services/types`, which ignored them.
- `createdAt` and `updatedAt` that aren't date-times now return `400 Bad Request`
  for all users, instead of being ignored for users other than admins.
- Some `400 Bad Request` responses have another `detail`: URLs that aren't valid
  URIs (without scheme, or with whitespace) get FOCA's message, which quotes the
  value (and is logged at `DEBUG` since FOCA 0.22, see below), so don't send
  secrets in those fields, and unpaired surrogates in JSON bodies get one that
  doesn't name the field.
- FOCA checks the formats of responses too, so stored `date-time` and `uri` values
  must be valid, or reads of the service and `GET /services` return `500`. Requests
  can't store such values, and this version needs a fresh database, but if data got
  in around the API, the app logs an error on startup naming the services: correct
  or delete them in the database.

**FOCA 0.22:** the app now builds on FOCA 0.22 (see [FOCA's migration
guide](https://foca.readthedocs.io/en/v0.22.0/migration-0.22/)). Requests that
fail the validation of the API specification keep the validator's reason as
`detail` (`exceptions.validation_reasons`). Where the invalid fields are known,
their responses gain the members `type` (FOCA's problem type, a URL ending in
`/problems/invalid-request/`), `code` (`invalid-request`) and `errors`, which
lists them; bodies that aren't JSON or have unpaired surrogates get none of
these. The logs change, so check log checks and alerts that rely on them:

- Requests (`Incoming request`) and denials of access control (`Access
  denied`) name the route of the request (e.g.,
  `/ga4gh/registry/v1/services/{serviceId}`) instead of its path; the path is
  logged at `DEBUG`.
- Rejected requests are logged by the locations and codes of their invalid
  fields (e.g., `Request rejected: #/url (invalid-format)`) instead of the
  validator's reason (otherwise by the mapped `detail`, e.g., `The request is
  malformed.`); the reason is logged at `DEBUG` only, so rejected values are no
  longer logged at `INFO`.
- FOCA warns once per worker of what it deprecates ahead of its release on
  ASGI, e.g., of the werkzeug classes in the app's exception map.

**Invalid fields:** requests that the registry's own checks reject (e.g., URLs
with user info or schemes their field doesn't allow, environments, unregistered
types, identifiers that can't be stored in roles) now get the same `400 Bad
Request` as those that fail the schema validation: all invalid fields in
`errors`, each with a JSON Pointer (`pointer`) or parameter name
(`parameter`), a stable `code` and a message, with the problem type and `code`
`invalid-request` (see [Errors](api.md#errors)). Their `detail` lists the
locations and messages of all invalid fields (e.g., `'#/url': Must use one of
these schemes: 'https'.`) instead of describing the first one. Clients that
show or parse `detail` should show the messages of `errors` at their fields
instead.

**Service URLs:** a `url` with leading or trailing spaces now returns
`400 Bad Request` instead of being stored, so remove the spaces from what you
register again.

**API:** fields and query parameters change their names, without aliases. Keys
of the config stay `snake_case`.

| Where | Before | Now |
| --- | --- | --- |
| `GET /service-info` | `registration_rules` | `registrationRules` |
| its rules | `url_schemes` | `urlSchemes` |
| its rules | `service_types` | `serviceTypes` |
| its rules | `max_unused_service_types` | `maxUnusedServiceTypes` |
| its rules | `max_services_per_user` | `maxServicesPerUser` |
| `/service-info/listing` | `service_id` | `serviceId` |
| permissions | `user_id` | `userId` |
| `GET /me` | `user_id` | `userId` |
| `GET /me` | `admin_available` | `adminAvailable` |
| `GET /me` | `may_add_service_types` | `mayAddServiceTypes` |
| `GET /me` | `service_types_pending` | `serviceTypesPending` |
| `GET /me`, roles in `services` | `service_id` | `serviceId` |
| `GET /approvals` | `service_types` | `serviceTypes` |
| invitations | `service_id` | `serviceId` |
| invitations | `created_by` | `createdBy` |
| invitations | `created_at` | `createdAt` |
| invitations | `expires_at` | `expiresAt` |
| invitations, `accepted` | `user_id` | `userId` |
| invitations, `accepted` | `accepted_at` | `acceptedAt` |
| `POST /invitations/accept` | `service_id` | `serviceId` |
| `GET /services/<id>/invitations`, query | `include_accepted` | `includeAccepted` |
| verifications | `verified_at` | `verifiedAt` |
| `GET /verifications` | `service_id` | `serviceId` |

The paths of users' roles change too, as they collided with those of groups,
which API clients and overlays with their own policy rules must follow:

- **API:** `PUT` and `DELETE /services/<id>/permissions/<user-id>` move to
  `/services/<id>/permissions/users/<user-id>`. There is no alias: the former
  paths are not found (`404 Not Found`). `/services/<id>/permissions/groups/<group>`
  and `GET /services/<id>/permissions` stay. Users called `groups`, or whose
  identifiers start with `groups/`, were refused and can now be granted roles and
  accept invitations; the namespaces of issuers (`security.auth.issuers`) may now
  start with `groups/`.
- **Policies:** the rule `owners-change-permissions` moves from
  `/ga4gh/registry/v1/services/:id/permissions/*` to
  `.../permissions/users/*`, and no longer covers the roles of groups;
  `owners-change-group-permissions` (`.../permissions/groups/*`) keeps its path
  and is now the only rule for them. Overlays that only set rules to `null`
  need no change, but note that `owners-change-group-permissions: null` now
  stops owners from changing roles of groups, which needed a change of both
  rules before. Overlays that redefine `owners-change-permissions`, or give
  `policies` as a list, must move their rules:
    - `.../permissions/*` still lets owners change roles of users, but also of
      groups: change it to `.../permissions/users/*`. The app warns on startup
      if the rule of groups is changed or removed, but such a rule is still
      configured.
    - `.../permissions/:user` and rules per namespace (e.g.,
      `.../permissions/https:/*`) don't match the new paths, so that owners get
      `403 Forbidden`: change them to `.../permissions/users/*` (or
      `.../permissions/users/https:/*`). The app warns on startup if owners can
      create invitations, but no rule lets them grant roles to users.

**FOCA 0.20:** the app now builds on FOCA 0.20 (see [FOCA's migration
guide](https://foca.readthedocs.io/en/v0.20.0/migration-0.20/)), whose image has
no pip. Images derived from the app's image that run `pip install` must use uv
instead, mounted from a pinned stage, as the image has none either (see the
guide). The app has no gateway plugins, so the plugin store and its secret
don't apply. The Helm chart is now on foca-common 0.4.0, which checks audiences:
the chart no longer accepts an invalid global `config.security.auth.audience` if
each issuer has its own, which it used to ignore. New values are optional:
`cloudRegistry.startupProbe`, `cloudRegistry.readinessProbe` and
`cloudRegistry.livenessProbe` replace the default probes of the app's container.

**Environment of the service info:** the app now refuses to start if
`service_info.service.environment` isn't in
`custom.endpoints.services.environments` (see [Service
environments](configuration.md#service-environments)). The defaults pass
(`dev`, which the default list has), as does an empty list or a service info
without `environment`, so check this only if you changed one of the two: in
that case, add the value to the list, or set the environment to a listed value,
before upgrading. Otherwise, the pods of this version don't start, and the error
names both settings.

**Listing the registry itself:** admins can now add the registry to its own
services (see [Listing the registry
itself](api.md#listing-the-registry-itself)). Nothing changes until they do.

**Invitation labels:** invitations can have a `label`
(see [Invitations](access-control.md#invitations)). Only invitations with a
label have the field in responses, so clients that reject unknown fields of
invitations must accept `label`.

**Expired invitations:** those that weren't accepted are now kept (see
[Invitations](access-control.md#invitations)):

- `GET /services/<id>/invitations` lists them, and no longer lists accepted
  invitations unless asked (`?includeAccepted=true`). All invitations have a
  new `status` (`open`, `expired` or `accepted`). Clients that look for
  acceptances in the list must ask for them, and clients that show all listed
  invitations as open must check `status`.
- `DELETE /services/<id>/invitations/<invitation-id>` removes expired ones,
  which used to be `404 Not Found`. Their links still can't be accepted (`404`).
- The new option `custom.access_control.invitations.keep_expired_days` (default:
  30, at most 365) sets when they are removed automatically. `0` removes them
  when they expire, as before. Check the default against your privacy
  statement: until then, invitations that weren't accepted keep their labels,
  which may name people, and who created them and when (`createdBy`,
  `createdAs`, `createdAt`). With the defaults, that is up to 37 days after they
  were created (`expiry_days` + `keep_expired_days`; before, 7), and current
  owners see the creators.
- Revoking a user's roles on a service now also deletes the invitations to it
  that the user created and nobody accepted, also those that stayed valid because
  they were created as an admin or through a group, and with them `createdBy`,
  `createdAs` and `createdAt`. Accepted ones keep these fields until they expire.
- `max_per_service` still counts the same: invitations that haven't expired,
  open or accepted.
- The app sets the TTL index of the collection `invitations` when it starts and
  the value differs, so that its database user needs to be able to drop and
  create indexes (as `readWrite` can).

## From 0.6.0

Data is kept. Owners can invite users to their services by link (see
[Invitations](access-control.md#invitations)):

- The app stores invitations in the new collection `invitations`, whose
  indexes it creates on startup (among them TTL indexes, with which MongoDB
  deletes expired invitations).
- The base config has three new rules (`owners-manage-invitations`,
  `owners-revoke-invitations`, `accept-invitations` in
  `security.access_control.policies`). Overlays that give the policies as a
  list, rather than changing single rules by name, must add them, or the new
  endpoints return `403 Forbidden`.
- Deployments that stopped owners from granting roles, by removing or
  restricting `owners-change-permissions` by name (see [Requiring login for
  reads](access-control.md#requiring-login-for-reads)), inherit the rules of
  invitations, with which owners can grant `owner` and `maintainer` again:
  set `owners-manage-invitations` and `owners-revoke-invitations` to `null`
  in the same overlay. The app warns on startup if owners can create
  invitations, but no rule lets them grant roles to users.
- The new options `custom.access_control.invitations` (`expiry_days`, at
  most 3650, and `max_per_service`) have defaults (see
  [Invitations](configuration.md#invitations)).

Users other than admins may now register at most 50 services each
(`custom.access_control.max_services_per_user`; see [Services per
user](configuration.md#services-per-user)): check how many services your
users registered, and raise the limit, or set `null` to turn it off, in the
same rollout if needed. Users who registered more keep their services, but
can't register others until they are below the limit. After the upgrade,
list them, e.g., with `mongosh` (see [MongoDB](deployment.md#mongodb); with
your limit instead of 50):

```javascript
db.getSiblingDB("serviceStore").service_counts.find({count: {$gte: 50}})
```

The app counts each service for the user who registered it, stored with the
service from now on. On startup, it adds that user to the services stored
before: the only user who is `owner` of the service (services with no or
several such owners, e.g., owned by a group, count for nobody), and counts the
services per user (new collection `service_counts`, and a new index of
`services`). Restart the app once after the rollout (or upgrade with the app
scaled to 0 replicas), so that services registered, updated or deleted by
pods of 0.6.0 during the rollout are counted correctly.

Services that admins registered before the upgrade have the admin as their
only owner, so they count for the admin, unlike those that admins register
in admin mode from now on. The app can't tell admins apart on startup (they
are admins through the groups in their tokens), so if an admin registered
many services (e.g., imported them), make these count for nobody after the
upgrade (with the admin's user identifier), and restart the app, so that it
corrects the counters:

```javascript
db.getSiblingDB("serviceStore").services.updateMany(
  {_createdBy: "<admin's user identifier>"},
  {$set: {_createdBy: null}},
)
```

Registrations and updates (`POST /services`, `PUT /services/{serviceId}`)
with organization fields other than `name` and `url` are now rejected (`400
Bad Request`; see [Registrations](api.md#registrations)). Clients that send
further fields in `organization` must drop them. Services stored with such
fields are still served; the app warns of them on startup (see [Stored
services](#stored-services)).

With the Helm chart, the default `cloudRegistry.image` is now fully
qualified, `docker.io/elixircloud/cloud-registry` (see
[Image](deployment.md#image)): adapt image allow-lists, admission policies
(e.g., of Kyverno or Gatekeeper) and registry mirror rules that match the
short name `elixircloud/cloud-registry`, or pods may be rejected, or pull
past the mirror, after `helm upgrade`.

## From 0.5.0

Data is kept. The app now builds on FOCA 0.18, which provides several of
its settings and checks; change the config before upgrading:

1. **Public URL:** `custom.endpoints.service` is removed: set FOCA's
   `server.public_url` to the absolute URL of the app as clients see it,
   including any path prefix of a proxy (formerly `api_path`), e.g.,
   `https://registry.example.org/` instead of `url_prefix: https`,
   `external_host: registry.example.org` and `external_port: 443` (see
   [Public URLs](configuration.md#public-urls)). The app refuses to start
   without it, and FOCA refuses URLs with a query or fragment. With the Helm
   chart, `hostName` keeps working (`https://<hostName>/`); set `publicUrl`
   for anything else (see [Deployment](deployment.md#upgrades)).
2. **Admins required:** `custom.access_control.require_admin` moves to
   FOCA's `security.access_control.require_admin` (`true` in the base
   config, as before); the old key is rejected. The other settings of
   `custom.access_control` (`service_types`, `max_unused_service_types`)
   stay.
3. **Gunicorn:** the image loads FOCA's settings (`foca.gunicorn_config`);
   `cloud_registry.gunicorn_config` no longer exists. The settings are the
   same; custom commands that load the old module must load FOCA's.
4. **Admin mode:** admins act as admins only in requests that ask for it
   (header `X-Request-Roles: admin`; see [Admin
   mode](access-control.md#admin-mode)). Tell the maintainers of clients
   and scripts that need admin rights to send the header, or remove the
   opt-in (`security.access_control.opt_in_roles: []`); for web UIs, see
   [Admin mode](access-control.md#admin-mode). In `GET /me`, `admin` is
   now true only in admin mode; clients decide whether to offer the switch
   by the new field `admin_available`. FOCA refuses
   configured rules that grant the role `admin`
   (`security.access_control.policies`) on startup. Stored ones (e.g.,
   granted via the permissions API) still apply, without admin mode, and
   FOCA warns of them when policies are first loaded. Revoke them (`DELETE
   /admin/access-control/permissions/<rule-id>`, in admin mode), and add
   the users to an admin group instead. During a rolling update, pods of
   the previous version still grant admin rights without the header, and
   may store new admin grants via the permissions API: if admin mode must
   hold from the start, stop them before the new pods serve requests
   (e.g., scale the app to 0 replicas, then upgrade), or revoke stored
   admin grants once the rollout has finished.
5. **Owners' roles of groups:** the policy rule `owners-change-permissions`
   now covers `/ga4gh/registry/v1/services/:id/permissions/*` (before:
   `.../permissions/:user`), as user identifiers may contain slashes (with
   [several token issuers](configuration.md#several-token-issuers)), so it
   also covers the roles of groups (`.../permissions/groups/<group>`).
   Overlays that restrict owners' roles of groups (e.g.,
   `owners-change-group-permissions: null`) must now also change
   `owners-change-permissions`, or owners can grant and revoke roles of
   groups again: remove it, or redefine it for users only (see [Requiring
   login for reads](access-control.md#requiring-login-for-reads), also for
   the startup warning). Later versions move the roles of users (see [From
   1.0.0rc1](#from-100rc1)), so that the rules no longer overlap.

Noticeable, but no action needed:

- Startup checks of the group settings, of the admins and of the service
  info are FOCA's, with FOCA's log messages (other wording and loggers):
    - FOCA refuses group mappings without a group claim
      (`security.access_control.claim_groups`) and group claims with
      surrounding whitespace with a `ValueError` (before: a `RuntimeError`
      of the app), and doesn't warn if no group claim is set at all.
    - FOCA's admin check also counts configured rules
      (`security.access_control.policies`) that grant the role `admin`
      (only without admin mode, which refuses such rules), and
      its warning without admins no longer names what nobody can do in the
      mode of service types (see [Service
      types](configuration.md#service-types)).
    - FOCA warns of values of the service info in reserved example domains
      (e.g., `id`, `organization.url`, `contactUrl` and `documentationUrl`),
      and doesn't check `organization.name`.
- Requests rejected by the validation of the API specification still get
  the reason as `detail`, now from FOCA (`exceptions.validation_details`);
  the reasons are logged by FOCA. Responses that fail the validation of the
  API specification (e.g., of stored services that are invalid) are now
  logged by Connexion (`ERROR`, with the response), as FOCA only filters
  the log records of rejected requests.

## From 0.4.0

Data is kept. Before upgrading:

1. Check the environments of the stored services, e.g., with `mongosh` (see
   [MongoDB](deployment.md#mongodb) for access to the database of a Helm
   deployment):

    ```javascript
    db.getSiblingDB("serviceStore").services.distinct("environment")
    ```

    Registrations may only use the [allowed
    environments](configuration.md#service-environments) now, by default
    `prod`, `test`, `dev` and `staging`. To keep other values, allow them in
    `custom.endpoints.services.environments` in the same rollout; otherwise,
    services with other values are served, but can only be updated with an
    allowed value (see [Stored services](#stored-services)).
2. Add the rules `add-service-types` and `list-approvals` to overlays that
   give the policies as a list (see [Service types](#service-types)).
3. Tell clients that the registry sets the [timestamps](api.md#timestamps)
   now: those that users other than admins send are ignored.
4. Users other than admins may add at most 10 types that no service has
   (`custom.access_control.max_unused_service_types`; see [Service
   types](configuration.md#service-types)); change the limit in the same
   rollout if needed, and rate-limit `POST /services/types` and `POST
   /services` at the ingress (see [Rate limits](deployment.md#rate-limits)).
5. Overlays that set their own `x-bearerInfoFunc` (in
   `api.specs.registry.add_security_fields`) keep working, but tokens sent
   with a public read that the overlay's function rejects are then validated
   twice. The base config now
   uses `cloud_registry.ga4gh.registry.permissions.validate_bearer_token`, a
   thin wrapper around FOCA's `validate_token()`; drop the setting from the
   overlay, or point it to that function (see
   [Authentication](access-control.md#authentication)).

Then upgrade, and restart the app once after the rollout (or upgrade with
the app scaled to 0 replicas), so that it stores the types of the services
that pods of 0.4.0 registered during the rollout (see [Service
types](#service-types)). On startup, the app also creates its new indexes
and reconciles which services are pending; nothing needs to be done for
them. Switch to the mode `moderated` (see [Service
types](configuration.md#service-types)) only after that: while pods of 0.4.0
still register services, a user's pending type can hide another user's
service that a pod of 0.4.0 registered with the same type, until an admin
approves the type.

## From versions before 0.4.0

**Redeploy with a fresh install and an empty database; don't migrate the
data.** The previously deployed version (FOCA 0.12) accepted tokens of any
issuer and had no ownership checks, so anyone with any OpenID Connect token
could create, change or delete entries: its data can't be trusted. In the new
version, services stored before have no owner, so only admins could manage
them.

1. Optionally, export the registered services as a reference for their
   operators (`GET /ga4gh/registry/v1/services`).
2. Uninstall the release (`helm uninstall <release> -n <namespace>`; this
   deletes the MongoDB volume and data). Releases of the legacy charts can't
   be upgraded anyway: the chart renames its resources and changes the pod
   selectors.
3. Create a Secret with the MongoDB credentials (MongoDB requires
   authentication now; see [Authentication](deployment.md#authentication)).
4. Write the values file of the deployment (see
   [Configuration](deployment.md#configuration) of the Helm chart). The
   identity provider is deployment configuration now, without defaults (see
   [Deployment configuration](configuration.md#deployment-configuration)):
    - `hostName`: the public host name (required);
    - `config.security.auth.issuers`: the trusted token issuers, i.e., your
      identity provider (required; the base config trusts none);
    - `config.security.auth.audience`: the client IDs of the apps that call
      the registry, e.g., its front end (required);
    - `config.security.access_control.claim_groups`: the claim with the
      groups of users, also in `config.security.auth.userinfo_claims` if the
      identity provider releases it via user info only (required with group
      mappings);
    - `config.security.access_control.group_mapping`: the admin group mapped
      to the role `admin` (required, unless
      `config.security.access_control.require_admin` is `false`; before
      0.6.0, `config.custom.access_control.require_admin`);
    - `mongodb.auth.existingSecret`: the name of the Secret;
    - `config.service_info.service`: the service info of the deployment
      (e.g., `id`, `name`, `organization`, `contactUrl` and
      `environment: prod`; the defaults changed, see the configuration
      changes in the [release notes](releases/0.4.0.md#breaking-changes), so
      set the previous `id`, `ELIXIR_CLOUD_SERVICE_REGISTRY_1`, to keep it
      for clients), which is no longer set via the API;
    - remove `cloud_registry.appName` (use `fullnameOverride` to choose the
      resource names) and `apiServer`, and move any changes made to the
      `app-config` ConfigMap to `config`;
    - rename `host_name` to `hostName` and `cloud_registry` to
      `cloudRegistry` (rendering fails while the old keys are set), and
      `mongodb.volumeSize` to `mongodb.persistence.size` (rendering fails
      with `volumeSize`; see
      [Persistence](deployment.md#persistence));
    - optionally, enable the app's NetworkPolicy
      (`cloudRegistry.networkPolicy.enabled: true`), with
      `cloudRegistry.networkPolicy.ingressFrom` set to the pods of the
      cluster's ingress controller or Gateway (there are no default peers; see
      [Network policies](deployment.md#network-policies)). MongoDB's
      NetworkPolicy is enabled by default and only lets the app's pods
      connect (see [Network policies](deployment.md#network-policies)).
5. Install the chart attached to the release (`cloud-registry-{{ chart_version }}.tgz`):
   `helm install <release> cloud-registry-{{ chart_version }}.tgz -n <namespace> -f
   values-prod.yaml`. The chart version goes from 4.0.0 (the last chart
   version in the repository) back to the app version, which it now
   follows; that's no problem for a fresh install.
6. Ask the operators to register their services again (`POST /services`);
   they become their owners. Admins verify them (see [Verified
   services](api.md#verified-services)).

To keep the data anyway, dump and restore it as described in [From the legacy
charts](deployment.md#from-the-legacy-charts): the app then adds keys to the
stored services on startup and refuses to start while some of them have
invalid URLs or are duplicates (see [Stored services](#stored-services)), and
admins have to assign owners (`PUT
/services/{serviceId}/permissions/users/{userId}`).

Docker Compose setups keep the data in a named volume now; see [Docker Compose
data](#docker-compose-data) to keep using the former bind mount.

## Docker Compose data

Earlier versions kept the data in `../data/cloud-registry/db`. To keep using
it, bind-mount it in a `docker-compose.override.yaml`:

```yaml
services:
    mongodb:
        volumes:
            - ../data/cloud-registry/db:/data/db
```

## Public URLs

Previously, `custom.endpoints.service.api_path` held the API base path itself
(e.g., `ga4gh/registry/v1`); remove that value when upgrading (see [Public
URLs](configuration.md#public-urls)).

## Service info

Previously, service info could be set via `POST /service-info` and was stored
in the database. That endpoint is gone, and stored service info is no longer
served (the `service_info` collection can be dropped): put it in the config
when upgrading (see [Service info](configuration.md#service-info)).

## Service types

Previously, service types were not stored: `GET /services/types` listed the
types of the registered services. Now they are stored (see [Service
types](api.md#service-types)). On startup, the app stores the types of the
registered services, so `GET /services/types` lists the same types as
before; afterwards, it also lists types that no service has (yet), and types
stay registered when the services that had them change or are deleted
(admins remove them). Types of stored services that aren't objects with the
strings `group`, `artifact` and `version` are skipped. Services registered by
pods of the previous version during a rolling update don't have their types
stored until the app restarts: restart it once after the rollout (e.g.,
`kubectl rollout restart deployment/<name> -n <namespace>`).

Overlays that give the policies (`security.access_control.policies`) as a
list must add the new rules `add-service-types` and `list-approvals` (see
`config.yaml`), or users can't add types with `POST /services/types` or list
[pending approvals](api.md#pending-approvals) with `GET /approvals`.

## Several token issuers

Since FOCA 0.23 (see [From 1.0.0rc2](#from-100rc2)), the identifiers of
users are namespaced by issuer also with a single trusted issuer, so trusting
a second token issuer (see [Several token
issuers](configuration.md#several-token-issuers)) changes nothing for an
issuer trusted so far that namespaces its subjects. The identifiers of an
issuer's users change, though, when its subjects were stored bare and are
namespaced from now on: when an issuer that keeps them bare (`namespace:
""`) gets a namespace, or on the upgrade to FOCA 0.23 without `namespace:
""`. Its users' stored identifiers (their roles on services, roles granted via
the permissions API, the service types they added, the services they
registered (for the [limit of services per
user](configuration.md#services-per-user)), their display names, the
[invitations](access-control.md#invitations) they created or accepted, and
their [failed operations](api.md#failed-operations)) then no longer match
them (for example, open invitations of owners are deleted when they are
accepted, as their creators seem to be no longer owners):

- **Recommended:** keep the subjects of the issuer trusted so far bare
  (`namespace: ""`), so that nothing needs to be migrated. Its users keep
  their identifiers, and those of the new issuer are namespaced. This is only for
  subjects that are stored bare: don't set it for an issuer whose users are stored
  namespaced already (see [Startup warning of bare
  users](#startup-warning-of-bare-users)).
- **Otherwise:** after the config change, namespace the stored identifiers
  of the issuer trusted so far with the migration of the image, with the
  app's new config (e.g., in a pod of the app, whose deployment name
  depends on the release; `--dry-run` only counts them, and changes nothing in
  the database, whereas the migration itself sets up the app as on startup, so
  run it with the image of the deployed version; it doesn't sync services with
  their service info, though, which only the app's workers do). A dry run
  counts what is stored, so its numbers can differ: configured rules are those
  that the running app stored. It doesn't check the config as startup does,
  either. The migration, also with `--dry-run`, refuses to run on a database of
  a version before 1.0.0rc2, or while the config keeps the subjects of an
  issuer bare:

  ```bash
  kubectl exec deploy/cloud-registry -- \
    python -m cloud_registry.namespace_subjects https://login.example.org/oidc/
  ```

  The argument is the namespace of the issuer trusted so far (by default, the issuer).
  It must not be what the issuer's subjects start with before a `|` (for example,
  `auth0` for `auth0|123`): the migration would take these for namespaced already, and
  the user with the subject `123` would get their roles. Its users lack their roles from
  the rollout until the migration, so run it right after the rollout, while users don't
  change roles, accept invitations, or register or delete services (e.g., announce a
  short maintenance window): a role granted to a user in between is added to the user's
  stored one instead of replacing it, roles revoked during the migration may be restored
  by it, invitations accepted during it may be deleted or stay claimed although their
  role wasn't granted (create new ones then), and requests that store display names may
  fail (clients can retry them). A service deleted during the migration may still count
  for the [limit of services per user](configuration.md#services-per-user) of the user
  who registered it, until the app restarts, which corrects the numbers (`kubectl
  rollout restart deploy/cloud-registry`). Running app instances load the changed rules
  on their next request. Configured rules that name bare users
  (`security.access_control.policies`) are counted, but not changed: namespace them in
  the config. The migration can be run again (namespaced identifiers are kept).

## Stored services

This section describes services stored by versions up to 1.0.0rc1. From 1.0.0rc2,
which starts with a fresh database, the app no longer adds keys or creators to
stored services on startup, and no longer warns of invalid URLs or further
fields of organizations. It still warns of URL schemes and environments that
are not allowed, e.g., after the config changed.

Services stored before the registry set the [timestamps](api.md#timestamps)
(`createdAt`, `updatedAt`) keep those they were registered with, which
their owners could set to any value (before timestamps were checked, also
to values that aren't RFC 3339 date-times), until they are updated: then
`updatedAt` is set, and `createdAt` is kept if it is an RFC 3339 date-time
(services without one don't get one). Admins can correct them via the API
(`PUT /services/{serviceId}`); as their timestamps are checked, they send a
valid `createdAt`, or none, when they update services with invalid ones.

Services stored before the [environments were
checked](configuration.md#service-environments) may have other values (e.g.,
`production`); they are served as they are, but can only be updated with an
allowed value (or without `environment`). Allow their values in
`custom.endpoints.services.environments` to keep them.

Services stored before the [length limits](api.md#registrations) were
introduced may have longer values; they can't be updated unchanged, only
with the values shortened.

Services stored before organization fields other than `name` and `url` were
[rejected](api.md#registrations) may have further fields in `organization`,
of any size; they are still served, but can only be updated without them. The
app warns of them on startup, naming them. Have their owners (or admins)
update them via the API (`PUT /services/{serviceId}`), or remove the fields
in the database, e.g., with `mongosh` (see [MongoDB](deployment.md#mongodb)),
which keeps only `name` and `url`, and only changes the service if its
organization is an object with both:

```javascript
const services = db.getSiblingDB("serviceStore").services
const organizationValid = {
  $expr: {$eq: [{$type: "$organization"}, "object"]},
  "organization.name": {$type: "string"},
  "organization.url": {$type: "string"},
}
services.updateOne({id: "<id>", ...organizationValid}, [
  {$set: {organization: {$arrayToObject: {$filter: {
    input: {$objectToArray: "$organization"},
    cond: {$in: ["$$this.k", ["name", "url"]]},
  }}}}},
])
```

Services whose organization lacks `name` or `url` (or isn't an object, or
has values that aren't strings; only data written outside the API, which has
always required both) aren't served: with response validation on
(`validate_responses` in the base config), `GET /services/{serviceId}`
returns `500 Internal Server Error` for them, and so does the whole list,
`GET /services`, until both are set. The app doesn't warn of them on
startup, and the example above doesn't match them (`matchedCount: 0`), so
that it doesn't leave an organization of `{}`. List them, and set both
fields (or delete the services); the update only changes services that are
still broken (e.g., not fixed via the API meanwhile), and keeps the other
fields of organizations that are objects:

```javascript
const organizationBroken = {$nor: [organizationValid]}
services.find(organizationBroken, {_id: 0, id: 1, organization: 1})
services.updateOne({id: "<id>", ...organizationBroken}, [
  {$set: {organization: {$mergeObjects: [
    {$cond: [{$eq: [{$type: "$organization"}, "object"]}, "$organization", {}]},
    {name: "<name>", url: "<URL>"},
  ]}}},
])
```

Then clean up their further fields as above.

Services stored before the check of [duplicate
services](api.md#duplicate-services) get their key on startup; only services
without a key are checked again. If some of them have invalid URLs, or the same
URL and API type as another one, the app refuses to start and names all of
them. Invalid URLs include some that were accepted before: URLs with schemes
other than `http` and `https`, whitespace or control characters, malformed
percent-encodings (also in queries and fragments), characters that URLs only
allow percent-encoded (e.g., `<`, `|`, `\`), hosts with percent-encodings or
empty labels (e.g., `a..org`), IPv4 addresses not in dotted-decimal form (e.g.,
`127.1`), or port 0. Fix or delete
them in the database, e.g., with `mongosh` (see
[MongoDB](deployment.md#mongodb) for access to the database of a Helm
deployment):

```javascript
db.getSiblingDB("serviceStore").services.deleteOne({id: "<id>"})
db.getSiblingDB("serviceStore").services.updateOne({id: "<id>"}, {$set: {url: "<URL>"}})
```

Then start the app again; versions up to 1.0.0rc1 add the missing keys.

Services that already have a key (stored by `dev` images built before URLs
were checked, or before the stricter checks above) are not checked again: if
their URLs are now invalid, they are still served, but can only be updated
with a valid URL, and registrations of the same service with a validly spelled
URL may not be detected as duplicates. Versions up to 1.0.0rc1 warn of them on startup,
naming them; update or delete them as above.

Services stored with `http` URLs (accepted before `https` became the only
[allowed scheme](configuration.md#service-url-schemes) by default) are still
served, but can only be updated with an allowed scheme; the app warns of them
on startup, naming them. Have their owners (or admins) update them with an
`https` URL via the API (`PUT /services/{serviceId}`), which also updates
their keys, or delete them; or allow `http` (not recommended, as clients
would send access tokens unencrypted).
