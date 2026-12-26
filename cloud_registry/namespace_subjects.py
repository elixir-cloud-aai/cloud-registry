"""Namespace the stored subjects of a token issuer.

FOCA namespaces subjects by issuer (`<namespace>|<sub>`; by default, the
namespace is the issuer), so that equal subjects of different issuers are
different users; since FOCA 0.23 also if only one issuer is trusted, unless
the issuer keeps them bare (`namespace: ""`). Subjects stored while the
issuer's subjects were bare (e.g., by versions on FOCA 0.22 or earlier, while
it was the only trusted issuer) then no longer match its users. This
migration rewrites them to the namespaced form:

- users in stored policy rules (`user:<sub>`, e.g., owners and maintainers
  of services, or roles granted via FOCA's permissions API); configured
  rules (`security.access_control.policies`) are left as they are, as the
  app replaces them with those of the config on startup, so change the
  config instead;
- the users who added service types (`createdBy` of `service_types`), for
  the limit of unused types and the visibility of pending types;
- the users who registered services (`_createdBy` of `services`), and their
  numbers of services (`service_counts`), for the limit of services per
  user;
- the users of the stored display names (`userId` of `user_names`);
- the users who created invitations to services, as whom (`createdBy`,
  `createdAs.user`), and who accepted them (`accepted.userId` of
  `invitations`), so that open invitations of owners stay valid;
- the users of failed operations (`userId` of `failures`), so that users keep
  seeing theirs, and they count for the users' limit.

Subjects that are already namespaced (with `|`) are kept, so the migration
can be run again, e.g., after an interrupted run. It then marks the stored
rules as changed, so that the cached enforcers of running app instances load
them again (FOCA's `Adapter.mark_changed()`).

Run it once the config namespaces the issuer's subjects (e.g., after the
upgrade to FOCA 0.23, or once the config trusts another issuer), with the
app's config (`FOCA_CONFIG_OVERLAY`), e.g., in a container of the app:
`python -m cloud_registry.namespace_subjects <namespace>` (add `--dry-run` to
only count the subjects, which changes nothing in the database). Until then,
the issuer's stored users lose their roles. Prefer `namespace: ""` for the
issuer trusted so far, which keeps its subjects bare (see "From 1.0.0rc2" and
"Several token issuers" in `docs/upgrading.md`).

Without `--dry-run`, it sets up the app as on startup (e.g., its indexes and
configured rules), so run it with the image of the deployed version; but it
doesn't sync services with their service info, which the app does in the
background. A dry run does none of this, so it only counts what is stored:
configured rules as the running app stored them, not those of the config. Nor
does it check the config as startup does, so it can succeed where the migration
then fails to start. Like startup, it refuses databases of versions before
1.0.0rc2.
"""

import argparse
from collections.abc import Sequence
import logging
import re
import sys
from typing import Any, cast

from flask import Flask, current_app
from foca import get_collection as get_foca_collection
from foca import get_config
from foca.config.access import set_app_config
from foca.database.register_mongodb import register_mongodb
from foca.models.config import (
    NAMESPACE_SEPARATOR,
    CollectionConfig,
    DBConfig,
    IssuerConfig,
    MongoConfig,
)
from foca.security.access_control.constants import CONFIGURED_FIELD
from pymongo.collection import Collection
from pymongo.errors import DuplicateKeyError

from cloud_registry.app import create_app, create_foca
from cloud_registry.ga4gh.registry.failures import FAILURES
from cloud_registry.ga4gh.registry.invitations import ACCEPTED, CREATED_AS
from cloud_registry.ga4gh.registry.permissions import INVITATIONS
from cloud_registry.ga4gh.registry.service import CREATED_BY as SERVICE_CREATOR
from cloud_registry.ga4gh.registry.service_limits import COUNT, SERVICE_COUNTS
from cloud_registry.ga4gh.registry.service_types import (
    CREATED_BY,
    SERVICE_SUBJECT_PREFIX,
)
from cloud_registry.utils import get_collection, refuse_old_format

logger = logging.getLogger(__name__)

# Fields of policy rules with values (`ptype` names the rule type)
RULE_FIELDS = tuple(f"v{index}" for index in range(6))


def _is_bare(subject: str) -> bool:
    """Check whether a subject is stored bare, i.e., not namespaced.

    Must be called in an app context. Subjects may contain the separator of
    namespaces (e.g., `auth0|123`), so only those that start with a
    namespace of the config and the separator are namespaced.

    Args:
        subject: Stored subject.

    Returns:
        Whether the subject doesn't start with a namespace of a trusted
        issuer and the separator.
    """
    namespaces = get_config().security.auth.get_namespaces().values()
    return not any(
        subject.startswith(f"{namespace}{NAMESPACE_SEPARATOR}")
        for namespace in namespaces
        if namespace is not None
    )


def check_namespace(namespace: str) -> None:
    """Check that a namespace is one of the trusted issuers.

    Must be called in an app context.

    Args:
        namespace: Namespace of the issuer's subjects.

    Raises:
        ValueError: The namespace is empty or invalid (cf. FOCA's
            `IssuerConfig`), no trusted issuer has it
            (`security.auth.issuers`), e.g., as the config doesn't trust the
            new issuer yet, or a trusted issuer keeps its subjects bare: the
            bare subjects are then that issuer's, also those stored later.
    """
    if not namespace:
        raise ValueError(
            "The namespace must not be empty: subjects of issuers with the "
            "namespace '' are kept bare, so there is nothing to namespace"
        )
    # Validated as FOCA validates namespaces of issuers (no separator, commas
    # or line breaks); the issuer is a placeholder
    IssuerConfig(issuer="-", namespace=namespace)
    namespaces = get_config().security.auth.get_namespaces()
    bare = sorted(issuer for issuer, value in namespaces.items() if value is None)
    if bare:
        raise ValueError(
            f"The issuers {bare} keep their subjects bare (namespace ''), "
            "so the bare subjects are theirs: nothing to namespace"
        )
    if namespace not in namespaces.values():
        known = sorted(value for value in namespaces.values() if value)
        raise ValueError(
            f"No trusted issuer has the namespace {namespace!r}: the "
            f"namespaces of the config are {known}; trust the issuer "
            "('security.auth.issuers') first"
        )


def _policy_collection() -> Collection[dict[str, Any]]:
    """Get the collection of the stored policy rules of the current app.

    Returns:
        The collection (`security.access_control.collection_name`, which
        FOCA registers as a collection of the app).
    """
    access_control = get_config().security.access_control
    return get_foca_collection(
        db=access_control.db_name, collection=access_control.collection_name
    )


def _namespace_rules(namespace: str, dry_run: bool) -> tuple[int, int]:
    """Namespace the users of the stored policy rules.

    Args:
        namespace: Namespace of the issuer's subjects.
        dry_run: Only count the rules.

    Returns:
        Number of stored rules with bare users (rewritten, unless
        `dry_run`), and of configured rules with bare users (kept).
    """
    prefix = get_config().security.access_control.subject_prefix
    collection = _policy_collection()
    users = {"$regex": f"^{re.escape(prefix)}"}
    rewritten = configured = 0
    for rule in collection.find({"$or": [{field: users} for field in RULE_FIELDS]}):
        changed = {
            field: f"{prefix}{namespace}{NAMESPACE_SEPARATOR}{value[len(prefix) :]}"
            for field in RULE_FIELDS
            if isinstance(value := rule.get(field), str)
            and value.startswith(prefix)
            and _is_bare(value[len(prefix) :])
        }
        if not changed:
            continue
        if rule.get(CONFIGURED_FIELD):
            configured += 1
            continue
        rewritten += 1
        if not dry_run:
            # rules are unique by identifier only, so equal rules (e.g., of
            # the namespaced user) are kept, which is harmless
            collection.update_one({"_id": rule["_id"]}, {"$set": changed})
    return rewritten, configured


def _namespace_service_types(namespace: str, dry_run: bool) -> int:
    """Namespace the users who added service types.

    Args:
        namespace: Namespace of the issuer's subjects.
        dry_run: Only count the types.

    Returns:
        Number of types added by bare users (rewritten, unless `dry_run`).
    """
    collection = get_collection("service_types")
    count = 0
    for service_type in collection.find({CREATED_BY: {"$type": "string"}}):
        subject = service_type[CREATED_BY]
        if not _is_bare(subject) or subject.startswith(SERVICE_SUBJECT_PREFIX):
            continue
        count += 1
        if not dry_run:
            collection.update_one(
                {"_id": service_type["_id"]},
                {"$set": {CREATED_BY: _namespaced(namespace, subject)}},
            )
    return count


def _namespace_services(namespace: str, dry_run: bool) -> int:
    """Namespace the users who registered services, and their counters.

    The counters of bare users are added to those of the namespaced users
    (e.g., who registered services since the config change), and deleted;
    the app corrects counters on startup anyway (cf.
    `cloud_registry.ga4gh.registry.service_limits`).

    Args:
        namespace: Namespace of the issuer's subjects.
        dry_run: Only count the services.

    Returns:
        Number of services registered by bare users (rewritten, unless
        `dry_run`).
    """
    services = get_collection("services")
    count = 0
    for service in services.find({SERVICE_CREATOR: {"$type": "string"}}):
        subject = service[SERVICE_CREATOR]
        if not _is_bare(subject):
            continue
        count += 1
        if not dry_run:
            services.update_one(
                {"_id": service["_id"]},
                {"$set": {SERVICE_CREATOR: _namespaced(namespace, subject)}},
            )
    counters = get_collection(SERVICE_COUNTS)
    for counter in counters.find({"_id": {"$type": "string"}}, {"_id": True}):
        if dry_run or not _is_bare(counter["_id"]):
            continue
        # deleted first, so that changes meanwhile (e.g., deletions of
        # services) aren't lost; if the app stops in between, startup
        # corrects the counter
        moved = counters.find_one_and_delete({"_id": counter["_id"]})
        if moved is not None:
            counters.update_one(
                {"_id": _namespaced(namespace, counter["_id"])},
                {"$inc": {COUNT: moved.get(COUNT, 0)}},
                upsert=True,
            )
    return count


def _namespaced(namespace: str, subject: str) -> str:
    """Get a subject in its namespaced form.

    Args:
        namespace: Namespace of the issuer's subjects.
        subject: Bare subject.

    Returns:
        The subject, with the namespace and the separator before it.
    """
    return f"{namespace}{NAMESPACE_SEPARATOR}{subject}"


def _namespace_user_names(namespace: str, dry_run: bool) -> int:
    """Namespace the users of the stored display names.

    A name that the namespaced user already has for the service (e.g., as
    they used the registry since the config change) is kept, and the bare
    one deleted.

    Args:
        namespace: Namespace of the issuer's subjects.
        dry_run: Only count the names.

    Returns:
        Number of names of bare users (rewritten, unless `dry_run`).
    """
    collection = get_collection("user_names")
    count = 0
    for name in collection.find({"userId": {"$type": "string"}}):
        if not _is_bare(name["userId"]):
            continue
        count += 1
        if dry_run:
            continue
        user_id = _namespaced(namespace, name["userId"])
        try:
            collection.update_one({"_id": name["_id"]}, {"$set": {"userId": user_id}})
        except DuplicateKeyError:
            collection.delete_one({"_id": name["_id"]})
    return count


def _namespace_invitations(namespace: str, dry_run: bool) -> int:
    """Namespace the users who created and accepted invitations.

    Only the users are rewritten (`createdBy`, `createdAs.user`,
    `accepted.userId`), not groups (`createdAs.group`); each field only if
    it is bare, so that runs can be repeated.

    Args:
        namespace: Namespace of the issuer's subjects.
        dry_run: Only count the invitations.

    Returns:
        Number of invitations with bare users: all of them if `dry_run`,
        otherwise those rewritten (not those changed meanwhile, which
        another run rewrites).
    """
    collection = get_collection(INVITATIONS)
    fields = ("createdBy", f"{CREATED_AS}.user", f"{ACCEPTED}.userId")
    count = 0
    for invitation in collection.find(
        {"$or": [{field: {"$type": "string"}} for field in fields]}
    ):
        bare = {}
        for field in fields:
            value: Any = invitation
            for key in field.split("."):
                value = value.get(key) if isinstance(value, dict) else None
            if isinstance(value, str) and _is_bare(value):
                bare[field] = value
        if not bare:
            continue
        if dry_run:
            count += 1
            continue
        # only while the values are as read, so that an acceptance released
        # meanwhile isn't recreated without its time; such invitations are
        # not counted, and rewritten by another run
        result = collection.update_one(
            {"_id": invitation["_id"], **bare},
            {
                "$set": {
                    field: _namespaced(namespace, value)
                    for field, value in bare.items()
                }
            },
        )
        count += result.matched_count
    return count


def _namespace_failures(namespace: str, dry_run: bool) -> int:
    """Namespace the users of failed operations.

    Args:
        namespace: Namespace of the issuer's subjects.
        dry_run: Only count the failures.

    Returns:
        Number of failures of bare users (rewritten, unless `dry_run`).
    """
    collection = get_collection(FAILURES)
    count = 0
    for failure in collection.find({"userId": {"$type": "string"}}, {"userId": True}):
        if not _is_bare(failure["userId"]):
            continue
        count += 1
        if not dry_run:
            collection.update_one(
                {"_id": failure["_id"], "userId": failure["userId"]},
                {"$set": {"userId": _namespaced(namespace, failure["userId"])}},
            )
    return count


def namespace_subjects(namespace: str, dry_run: bool = False) -> dict[str, int]:
    """Namespace the stored subjects of an issuer.

    Must be called in an app context. All bare subjects are taken as the
    issuer's: run it for the issuer whose subjects were stored bare, i.e.,
    the one trusted so far.

    Args:
        namespace: Namespace of the issuer's subjects, as in the config
            (by default, the issuer, e.g., `https://login.example.org/`).
        dry_run: Only count the subjects to rewrite, without changes.

    Returns:
        Numbers of stored policy rules (`rules`), service types
        (`service_types`), services (`services`; their counters are moved,
        but not counted), display names (`user_names`), invitations
        (`invitations`) and failed operations (`failures`) of bare users
        (rewritten, unless `dry_run`), and of configured rules with bare
        users (`configured_rules`; kept, cf. the module docs).

    Raises:
        ValueError: No trusted issuer has the namespace (cf.
            `check_namespace()`).
    """
    check_namespace(namespace)
    try:
        rules, configured = _namespace_rules(namespace, dry_run)
    finally:
        # running instances reload the rules, also after partial runs
        if not dry_run:
            current_app.config["casbin_adapter"].mark_changed()
    counts = {
        "rules": rules,
        "configured_rules": configured,
        "service_types": _namespace_service_types(namespace, dry_run),
        "services": _namespace_services(namespace, dry_run),
        "user_names": _namespace_user_names(namespace, dry_run),
        "invitations": _namespace_invitations(namespace, dry_run),
        "failures": _namespace_failures(namespace, dry_run),
    }
    if configured:
        logger.warning(
            "%d configured policy rules ('security.access_control.policies') "
            "name bare users: namespace them in the config (e.g., "
            "'user:%s%s<sub>').",
            configured,
            namespace,
            NAMESPACE_SEPARATOR,
        )
    return counts


def _read_only_app() -> Flask:
    """Create an app with the config and collections only, for dry runs.

    `create_app()` changes the database: FOCA creates the configured indexes and
    replaces the configured rules, and the startup tasks change others, e.g., the
    TTL index of invitations. With a newer image than the pods that use the
    database, these couldn't restart then, and owners could lose access on them.

    So the collections are registered by FOCA, but without their indexes, and
    with that of the stored rules, which FOCA adds when it sets up access control.

    Returns:
        Flask app, with the collections registered.

    Raises:
        RuntimeError: The database has data in the format of earlier versions
            (cf. `refuse_old_format()`), which a dry run would miscount.
    """
    config = create_foca().conf
    app = Flask(__name__)
    set_app_config(app, config)
    mongo_config = cast(MongoConfig, config.db)
    refuse_old_format(mongo_config)
    dbs = mongo_config.dbs if mongo_config.dbs is not None else {}
    access_control = config.security.access_control
    rules_db = dbs.setdefault(access_control.db_name, DBConfig(collections={}))
    collections = rules_db.collections if rules_db.collections is not None else {}
    collections[access_control.collection_name] = CollectionConfig()
    rules_db.collections = collections
    mongo_config.dbs = dbs
    for database in dbs.values():
        for collection in (database.collections or {}).values():
            collection.indexes = None
    register_mongodb(mongo_config)
    return app


def main(argv: Sequence[str] | None = None) -> int:
    """Namespace the stored subjects of an issuer, with the app's config.

    Args:
        argv: Command line arguments, without the program name: the
            namespace, and optionally `--dry-run`.

    Returns:
        The exit status: 0 on success, 1 if the namespace is not that of a
        trusted issuer.

    Raises:
        RuntimeError: The database has data in the format of earlier versions
            (cf. `refuse_old_format()`).
    """
    parser = argparse.ArgumentParser(
        prog="python -m cloud_registry.namespace_subjects",
        description="Namespace the stored subjects of a token issuer.",
    )
    parser.add_argument("namespace", help="namespace of the issuer's subjects")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="only count the stored subjects, without changes or config checks",
    )
    args = parser.parse_args(argv)
    app = _read_only_app() if args.dry_run else create_app(start_background=False).app
    with app.app_context():
        try:
            counts = namespace_subjects(args.namespace, dry_run=args.dry_run)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    verb = "To namespace" if args.dry_run else "Namespaced"
    print(", ".join(f"{verb} {key}: {value}" for key, value in counts.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
