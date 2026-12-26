"""Shared fixtures.

Unit tests use a bare Flask app with the test configuration from
`tests/mock_data.py`. App tests use the app created from `config.yaml` and the
test overlay (`tests/config_overlay.yaml`), with the identity provider replaced
by a mock; they have no network access, except to the test database.

The tests use an in-memory database (mongomock), or, if the environment
variable `MONGODB_TEST_URI` is set, the MongoDB at that URI (e.g.,
`mongodb://localhost:27017`), as in CI: there, database `serviceStore` (`DB`)
is dropped before each test, so use a single-node MongoDB (only the hosts of
the URI may be connected to) without other data, one per test run. The tests
refuse to start if the database exists already.
"""

from collections.abc import Iterator
import json
import os
from pathlib import Path
import socket
import time
from typing import Any

from connexion import App
from cryptography.hazmat.primitives.asymmetric import rsa
from flask import Flask
from flask.testing import FlaskClient
from foca import get_config
from foca.config.access import set_app_config
from foca.database import register_mongodb
from foca.errors.fields import INVALID_REQUEST_CODE, INVALID_REQUEST_TYPE
from foca.models.config import (
    CollectionConfig,
    Config,
    ExceptionConfig,
    MongoConfig,
)
from foca.security import auth
import jwt
import mongomock
from mongomock.collection import Collection as MockCollection
from mongomock.store import CollectionStore
from pymongo import MongoClient, uri_parser
from pymongo.collection import Collection
import pytest
from werkzeug.test import TestResponse
import yaml

from cloud_registry.app import create_app
from cloud_registry.ga4gh.registry.service import DATE_TIME_FIELDS
from cloud_registry.ga4gh.registry.service import KEY as SERVICE_KEY
from cloud_registry.service_models.custom_config import CustomConfig
from tests.mock_data import (
    CUSTOM_CONFIG,
    DB,
    ERROR_MEDIA_TYPE,
    MOCK_PUBLIC_URL,
    MONGO_CONFIG,
)

APP_DIR = Path(__file__).parents[1] / "cloud_registry"
# Config overlay with the settings each deployment must make (issuer,
# audience, group claim, admin group)
CONFIG_OVERLAY = Path(__file__).parent / "config_overlay.yaml"
AUDIENCE = "client-id"
# The trusted issuer of the test overlay, a fictitious identity provider;
# all its endpoints are mocked
ISSUER = "https://login.example.org/oidc/"
# A second fictitious identity provider, for deployments that trust several
# issuers (subjects namespaced by issuer); it releases no groups, so that its
# users can't be admins
ISSUER2 = "https://login.other.example.org/"
# Overlay trusting `ISSUER` only, keeping its subjects bare (`namespace: ""`),
# as FOCA did before 0.23 for a single trusted issuer: the subjects that
# deployments stored before, and the setting that keeps them
BARE: dict[str, Any] = {
    "security": {"auth": {"issuers": [{"issuer": ISSUER, "namespace": ""}]}}
}
# Separator of namespaced subjects (FOCA's `NAMESPACE_SEPARATOR`)
SEPARATOR = "|"


def user_id(subject: str, issuer: str = ISSUER) -> str:
    """Get the identifier of a user, namespaced by the issuer.

    FOCA namespaces the subjects (`sub` claim) of each trusted issuer by the
    issuer (`<issuer>|<sub>`), unless the issuer keeps them bare
    (`namespace: ""`).

    Args:
        subject: Subject of the user (`sub` claim).
        issuer: Issuer of the user's tokens.

    Returns:
        User identifier, as the app stores and returns it.
    """
    return f"{issuer}{SEPARATOR}{subject}"


# Subjects (`sub` claims) of alice and an admin, and their identifiers
# (namespaced by the issuer, see `user_id()`); requests are made with
# identifiers (cf. `make_headers()`)
USER_SUBJECT = "alice@example.org"
ADMIN_SUBJECT = "admin@example.org"
USER = user_id(USER_SUBJECT)
ADMIN = user_id(ADMIN_SUBJECT)
# Opt-in role of admins (admin mode; FOCA's role name, as in
# `opt_in_roles` of the base config), and the header that asks for it
ADMIN_ROLE = "admin"
ROLES_HEADER = "X-Request-Roles"
# Claim with the group memberships of users (`claim_groups` of the test
# overlay)
GROUP_CLAIM = "groups"
# Group mapped to the role `admin` in the test overlay; URN-style, so that
# colons and `#` in groups are covered (`test_group_with_slash`: slashes)
ADMIN_GROUP = "urn:example:group:registry-admins#login.example.org"
# Group of a team, whose members are users (for roles granted to groups)
TEAM_GROUP = "urn:example:group:registry-team#login.example.org"
# Group memberships and display names the identity provider returns as user
# info, not in access tokens (`userinfo_claims` of the test overlay), by the
# users' identifiers namespaced by `ISSUER` (whose user info has them)
GROUPS = {
    USER: [TEAM_GROUP],
    ADMIN: [ADMIN_GROUP],
    user_id("erin@example.org"): [TEAM_GROUP],
    user_id("bob@example.org"): ["urn:example:group:registry#login.example.org"],
}
NAMES = {
    USER: "Alice Example",
    ADMIN: "Admin Example",
    user_id("bob@example.org"): "Bob Example",
    # blank names are not stored
    user_id("dave@example.org"): " ",
}
# Signing key of the mocked identity providers (3072 bits, the minimum the
# shared semgrep rules accept)
KEY = rsa.generate_private_key(public_exponent=65537, key_size=3072)
# URI of a MongoDB to test against instead of mongomock (see above)
MONGODB_TEST_URI = os.environ.get("MONGODB_TEST_URI", "")
# Class of the collections that the tests use, e.g., to patch their methods
COLLECTION_CLASS: type[Collection[Any]] | type[MockCollection] = (
    Collection if MONGODB_TEST_URI else MockCollection
)
_CONNECT = socket.socket.connect
_EXPIRE_DOCUMENTS = CollectionStore._expire_documents


def _expire_documents(store: CollectionStore, index: dict[str, Any]) -> None:
    """Expire documents of a mongomock collection, as MongoDB does.

    mongomock ignores the filter of partial TTL indexes, and would delete all
    documents that have the date; tests of what partial TTL indexes delete need
    MongoDB (`MONGODB_TEST_URI`), so they don't delete any here.

    Args:
        store: Store of the collection.
        index: TTL index.
    """
    if "partialFilterExpression" not in index:
        _EXPIRE_DOCUMENTS(store, index)


CollectionStore._expire_documents = _expire_documents  # type: ignore[method-assign]


def invalid_fields(response: TestResponse, *values: str) -> list[tuple[str, str]]:
    """Get the invalid fields of a response to an invalid request.

    Asserts that the response is a `400` with FOCA's problem details of
    invalid requests (problem type and code `invalid-request`) and a
    `detail`, and that the invalid fields don't quote the rejected values.
    `detail` is the reason of the rejection (`exceptions.validation_reasons`
    in `config.yaml`), which may quote them for the schema validation, so it
    isn't checked here (cf. `tests/test_validation_reasons.py`).

    Args:
        response: Response.
        *values: Rejected values, which the invalid fields (`errors`) must
            not contain.

    Returns:
        The invalid fields, by location (`pointer` or `parameter`) and code,
        in the order of the response.
    """
    assert response.status_code == 400, response.get_json()
    problem = response.get_json()
    assert problem["status"] == 400
    assert problem["title"] == "Bad request"
    assert problem["type"] == INVALID_REQUEST_TYPE
    assert problem["code"] == INVALID_REQUEST_CODE
    assert problem["detail"]
    errors = json.dumps(problem["errors"], ensure_ascii=False)
    for value in values:
        assert value not in errors
    fields = []
    for error in problem["errors"]:
        assert error["detail"]
        fields.append((error.get("pointer", error.get("parameter")), error["code"]))
    return fields


def without_timestamps(service: dict[str, Any]) -> dict[str, Any]:
    """Get a service without the timestamps that the registry sets.

    Args:
        service: Service, as served.

    Returns:
        The service without `createdAt` and `updatedAt`.
    """
    return {key: value for key, value in service.items() if key not in DATE_TIME_FIELDS}


def _db_addresses(uri: str) -> frozenset[tuple[str, int]]:
    """Return the socket addresses of the hosts of a MongoDB URI.

    Args:
        uri: MongoDB connection string (`mongodb://`), or an empty string.

    Returns:
        IP address and port of each host of the URI; none for an empty string.
    """
    if not uri:
        return frozenset()
    return frozenset(
        (str(info[4][0]), port)
        for host, port in uri_parser.parse_uri(uri)["nodelist"]
        for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    )


# Addresses that the tests may connect to
DB_ADDRESSES = _db_addresses(MONGODB_TEST_URI)


class MockResponse:
    """Mock response of `requests.get()`."""

    def __init__(self, data: dict[str, Any], status_code: int = 200) -> None:
        """Create a response.

        Args:
            data: JSON body.
            status_code: HTTP status code.
        """
        self.data = data
        self.status_code = status_code

    def raise_for_status(self) -> None:
        """Raise an error for error status codes, as `requests` does.

        Raises:
            requests.HTTPError: The status code is 400 or higher.
        """
        if self.status_code >= 400:
            raise auth.requests.HTTPError(str(self.status_code))

    def json(self) -> dict[str, Any]:
        """Get the JSON body.

        Returns:
            The JSON body.
        """
        return self.data


def mock_get(
    url: str, headers: dict[str, str] | None = None, **kwargs: Any
) -> MockResponse:
    """Mock `requests.get()` for the identity providers.

    Serves the discovery, JWK set and user info endpoints of `ISSUER` and
    `ISSUER2` (whose user info has no groups or names); other requests fail.

    Args:
        url: Requested URL.
        headers: Request headers; with an access token for user info.
        kwargs: Other arguments of `requests.get()`; ignored.

    Returns:
        Response of the endpoint; status `401` for user info requests with
        an invalid access token.

    Raises:
        requests.ConnectionError: The URL is not an endpoint of the identity
            provider.
    """
    for issuer in (ISSUER, ISSUER2):
        if url.rstrip("/") == f"{issuer}.well-known/openid-configuration":
            return MockResponse(
                {
                    "issuer": issuer,
                    "jwks_uri": f"{issuer}jwk",
                    "userinfo_endpoint": f"{issuer}userinfo",
                }
            )
        if url == f"{issuer}jwk":
            jwk = jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key(), as_dict=True)
            return MockResponse({"keys": [{**jwk, "kid": "rsa1", "use": "sig"}]})
        if url == f"{issuer}userinfo":
            assert headers is not None
            token = headers["Authorization"].removeprefix("Bearer ")
            try:
                claims = jwt.decode(
                    token,
                    KEY.public_key(),
                    algorithms=["RS256"],
                    audience=AUDIENCE,
                    issuer=issuer,
                )
            except jwt.InvalidTokenError:
                return MockResponse({"error": "invalid_token"}, status_code=401)
            sub = claims["sub"]
            if issuer != ISSUER:
                return MockResponse({"sub": sub, GROUP_CLAIM: []})
            user = user_id(sub)
            userinfo = {"sub": sub, GROUP_CLAIM: GROUPS.get(user, [])}
            if user in NAMES:
                userinfo["name"] = NAMES[user]
            return MockResponse(userinfo)
    raise auth.requests.ConnectionError(f"Unexpected request in tests: {url}")


def make_headers(
    user: str = USER,
    key: rsa.RSAPrivateKey = KEY,
    typ: str | None = "at+jwt",
    roles: str | None = ADMIN_ROLE,
    issuer: str = ISSUER,
) -> dict[str, str]:
    """Get request headers with an access token for a user, in admin mode.

    By default, requests ask for admin mode, which only applies to admins
    (cf. `roles`).

    Args:
        user: User identifier: namespaced by `issuer` (cf. `user_id()`), whose
            subject is the `sub` claim, or else the `sub` claim itself
            (e.g., for issuers that keep their subjects bare).
        key: Key that signs the token.
        typ: Type of the token (`typ` header), `at+jwt` for access tokens
            (RFC 9068); `None` for no type.
        roles: Opt-in roles that the request asks for (header
            `X-Request-Roles`), by default admin mode, which applies to
            admins only; `None` for no header (admins act as other users).
        issuer: Issuer of the token (`iss` claim).

    Returns:
        Request headers.
    """
    now = int(time.time())
    token = jwt.encode(
        {
            "aud": AUDIENCE,
            "sub": user.removeprefix(f"{issuer}{SEPARATOR}"),
            "scope": "openid groups",
            "iss": issuer,
            "iat": now,
            "exp": now + 300,
        },
        key,
        algorithm="RS256",
        # PyJWT omits `typ` if it is `None` (and sets `JWT` if it is missing)
        headers={"kid": "rsa1", "typ": typ},
    )
    headers = {"Authorization": f"Bearer {token}"}
    if roles is not None:
        headers[ROLES_HEADER] = roles
    return headers


def _check_no_db(client: MongoClient[dict[str, Any]]) -> None:
    """Check that a MongoDB has no database `DB`, which the tests would drop.

    Args:
        client: Client of the MongoDB.

    Ends the test run (`pytest.exit()`, as a usage error) if the database
    exists, e.g., with data of a deployment, or left by an aborted test run.
    """
    if DB in client.list_database_names():
        pytest.exit(
            f"MongoDB at MONGODB_TEST_URI has a database '{DB}', which the"
            " tests would drop: use a MongoDB without it (drop it if it is"
            " left from an aborted test run)",
            returncode=pytest.ExitCode.USAGE_ERROR,
        )


@pytest.fixture(scope="session")
def _mongodb() -> Iterator[MongoClient[dict[str, Any]] | None]:
    """Client of the MongoDB at `MONGODB_TEST_URI`, if set, for all tests.

    Fails if the MongoDB has data in database `DB` before the tests.
    """
    if not MONGODB_TEST_URI:
        yield None
        return
    client: MongoClient[dict[str, Any]] = MongoClient(
        MONGODB_TEST_URI, serverSelectionTimeoutMS=5000
    )
    try:
        _check_no_db(client)
        yield client
        client.drop_database(DB)
    finally:
        client.close()


@pytest.fixture
def db_client(
    _mongodb: MongoClient[dict[str, Any]] | None,
) -> MongoClient[dict[str, Any]]:
    """MongoDB client of a test, with an empty database `DB`.

    The MongoDB at `MONGODB_TEST_URI` if set, otherwise a new in-memory one.
    """
    if _mongodb is None:
        client: MongoClient[dict[str, Any]] = mongomock.MongoClient()
        return client
    _mongodb.drop_database(DB)
    return _mongodb


@pytest.fixture
def mongo_client(
    monkeypatch: pytest.MonkeyPatch, db_client: MongoClient[dict[str, Any]]
) -> MongoClient[dict[str, Any]]:
    """MongoDB client used by the app (see `db_client`)."""
    monkeypatch.setattr(
        register_mongodb, "MongoClient", lambda *args, **kwargs: db_client
    )
    return db_client


def _no_network(sock: socket.socket, address: object) -> None:
    """Replace `socket.socket.connect()`, to block network access.

    Connections to the test database (`DB_ADDRESSES`) are allowed.

    Args:
        sock: Socket to connect.
        address: Address to connect to.

    Raises:
        OSError: If the address is not one of the test database.
    """
    if isinstance(address, tuple) and tuple(address[:2]) in DB_ADDRESSES:
        _CONNECT(sock, address)
        return
    raise OSError(f"Network access blocked in tests: {address}")


def _clear_auth_caches() -> None:
    """Clear FOCA's caches of the identity provider's responses."""
    auth._oidc_configs.clear()
    auth._jwk_sets.clear()
    auth._userinfo_cache.clear()


@pytest.fixture
def mock_idp(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Mock identity provider."""
    monkeypatch.setattr(auth.requests, "get", mock_get)
    _clear_auth_caches()
    yield
    _clear_auth_caches()


@pytest.fixture
def app_env(
    monkeypatch: pytest.MonkeyPatch,
    mongo_client: MongoClient[dict[str, Any]],
    mock_idp: None,
) -> None:
    """Environment for creating the app, without network.

    The app is created from `config.yaml` and the test overlay.
    """
    monkeypatch.setattr(socket.socket, "connect", _no_network)
    monkeypatch.setenv("FOCA_CONFIG_OVERLAY", str(CONFIG_OVERLAY))
    # no threads per app; `tests/test_sync.py` tests the scheduler
    monkeypatch.setattr("cloud_registry.app.start_sync_scheduler", lambda app: None)


@pytest.fixture
def app(app_env: None) -> App:
    """App created from `config.yaml` and the test overlay."""
    return create_app()


@pytest.fixture
def client(app: App) -> FlaskClient:
    """Test client of the app."""
    return app.app.test_client()


@pytest.fixture
def headers() -> dict[str, str]:
    """Request headers with a valid access token."""
    return make_headers()


@pytest.fixture
def admin_headers() -> dict[str, str]:
    """Request headers with a valid access token of an admin."""
    return make_headers(user=ADMIN)


def _collections(app: Flask) -> dict[str, CollectionConfig]:
    """Get the configs of the collections of the service store of an app.

    Args:
        app: Flask app with FOCA's config.

    Returns:
        Configs of the collections, by name.
    """
    with app.app_context():
        mongo = get_config().db
    assert mongo is not None and mongo.dbs is not None
    collections = mongo.dbs[DB].collections
    assert collections is not None
    return collections


@pytest.fixture
def unit_app(db_client: MongoClient[dict[str, Any]]) -> Flask:
    """Flask app with the test configuration, for unit tests.

    Its collections are those of database `DB` of `db_client`, with the unique
    indexes from `config.yaml` (cf. `tests/mock_data.py`); error responses
    have the media type of `config.yaml`.
    """
    app = Flask(__name__)
    set_app_config(
        app,
        Config.model_validate(
            {
                "db": MongoConfig.model_validate(MONGO_CONFIG),
                "exceptions": ExceptionConfig(media_type=ERROR_MEDIA_TYPE),
                "server": {"public_url": MOCK_PUBLIC_URL},
                "custom": CustomConfig.model_validate(CUSTOM_CONFIG),
            }
        ),
    )
    db = db_client[DB]
    for name, coll_conf in _collections(app).items():
        coll_conf.client = db[name]
        for index in coll_conf.indexes or []:
            assert index.keys is not None
            coll_conf.client.create_index(index.keys, **(index.options or {}))
    db["services"].create_index(SERVICE_KEY, unique=True)
    return app


@pytest.fixture
def services(unit_app: Flask) -> Collection[dict[str, Any]]:
    """`services` collection of `unit_app`."""
    collection = _collections(unit_app)["services"].client
    assert collection is not None
    return collection


@pytest.fixture
def service_types(unit_app: Flask) -> Collection[dict[str, Any]]:
    """`service_types` collection of `unit_app`."""
    collection = _collections(unit_app)["service_types"].client
    assert collection is not None
    return collection


def _create_app(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *overlays: dict[str, Any]
) -> FlaskClient:
    """Create the app with config overlays on top of the test overlay.

    Args:
        monkeypatch: Fixture to set the environment.
        tmp_path: Directory to write the overlays to.
        overlays: Config overlays, in order.

    Returns:
        Test client of the app.
    """
    paths = [str(CONFIG_OVERLAY)]
    for index, overlay in enumerate(overlays):
        path = tmp_path / f"overlay-{index}.yaml"
        path.write_text(yaml.safe_dump(overlay))
        paths.append(str(path))
    monkeypatch.setenv("FOCA_CONFIG_OVERLAY", os.pathsep.join(paths))
    return create_app().app.test_client()


@pytest.fixture
def bare_client(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, app_env: None
) -> FlaskClient:
    """Create the app with an issuer that keeps its subjects bare.

    So that the identifiers of users can be any values (cf. `BARE`): users
    without the namespace of an issuer can't get roles otherwise.

    Returns:
        Test client of the app.
    """
    return _create_app(monkeypatch, tmp_path, BARE)
