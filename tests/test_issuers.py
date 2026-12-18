"""Tests for deployments that trust several token issuers, and upgrades.

FOCA namespaces subjects by issuer (`<namespace>|<sub>`; by default, the
namespace is the issuer), so that equal subjects of different issuers are
different users; since FOCA 0.23 also with a single trusted issuer, unless it
keeps them bare (`namespace: ""`). The upgrade tests start from subjects
stored bare. The tests use the issuers of the mocked identity providers
(`ISSUER`, `ISSUER2`, see `tests/conftest.py`).
"""

from pathlib import Path
from typing import Any
from urllib.parse import quote

from flask.testing import FlaskClient
import pytest

from cloud_registry.namespace_subjects import namespace_subjects
from tests.conftest import (
    ADMIN,
    ISSUER,
    ISSUER2,
    USER,
    USER_SUBJECT,
    make_headers,
    user_id,
)
from tests.test_access_control import BASE, _create_app, _service, register

ALICE = USER
# Alice of the second issuer: another user, with the same `sub` claim
ALICE2 = user_id(USER_SUBJECT, ISSUER2)
# Overlay trusting the first issuer only, keeping its subjects bare
# (`namespace: ""`), as FOCA did before 0.23 for a single trusted issuer: the
# subjects that deployments stored before
BARE: dict[str, Any] = {
    "security": {"auth": {"issuers": [{"issuer": ISSUER, "namespace": ""}]}}
}
# Overlay trusting both issuers; the first one keeps its subjects bare
# (`namespace: ""`), so that subjects stored before stay valid
TWO_ISSUERS: dict[str, Any] = {
    "security": {"auth": {"issuers": [{"issuer": ISSUER, "namespace": ""}, ISSUER2]}}
}


def _alice2() -> dict[str, str]:
    """Get request headers with an access token of Alice of `ISSUER2`.

    Returns:
        Request headers.
    """
    return make_headers(ALICE2, issuer=ISSUER2)


def _update(client: FlaskClient, service_id: str, headers: dict[str, str]) -> int:
    """Replace a service with the test service.

    Args:
        client: Test client of the app.
        service_id: Service identifier.
        headers: Request headers, with the access token of the user.

    Returns:
        Status code of the response.
    """
    response = client.put(
        f"{BASE}/services/{service_id}", json=_service(), headers=headers
    )
    return response.status_code


@pytest.fixture
def two_issuers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, app_env: None
) -> FlaskClient:
    """Test client of the app trusting both issuers."""
    return _create_app(monkeypatch, tmp_path, TWO_ISSUERS)


def test_equal_subjects_different_users(two_issuers: FlaskClient) -> None:
    """Equal subjects of different issuers are different users."""
    client = two_issuers
    service_id = register(client, ALICE)
    assert _update(client, service_id, _alice2()) == 403
    response = client.get(f"{BASE}/me", headers=_alice2())
    assert response.status_code == 200
    me = response.get_json()
    assert (me["userId"], me["services"]) == (ALICE2, [])


@pytest.mark.parametrize("encode", [False, True])
def test_namespaced_permissions(two_issuers: FlaskClient, encode: bool) -> None:
    """Namespaced users are granted and revoked roles via the API.

    Their identifiers contain slashes, encoded or not.
    """
    client = two_issuers
    service_id = register(client, ALICE)
    user = quote(ALICE2, safe="") if encode else ALICE2
    url = f"{BASE}/services/{service_id}/permissions/users/{user}"
    owner = make_headers(ALICE)
    response = client.put(url, json={"role": "maintainer"}, headers=owner)
    assert response.status_code == 200, response.get_json()
    assert response.get_json() == {"userId": ALICE2, "role": "maintainer"}
    assert _update(client, service_id, _alice2()) == 200
    listed = client.get(f"{BASE}/services/{service_id}/permissions", headers=owner)
    assert {"userId": ALICE2, "role": "maintainer"} in listed.get_json()
    assert client.delete(url, headers=owner).status_code == 200
    assert _update(client, service_id, _alice2()) == 403


@pytest.mark.parametrize(
    ("path", "group"), [("groups/team/a", "team/a"), ("groups%2Fx", "x")]
)
def test_group_permissions_routed(
    two_issuers: FlaskClient, path: str, group: str
) -> None:
    """Groups with slashes and encoded slashes are routed to roles of groups.

    Encoded slashes are decoded, so `groups%2Fx` is the group `x`.
    """
    client = two_issuers
    service_id = register(client, ALICE)
    response = client.put(
        f"{BASE}/services/{service_id}/permissions/{path}",
        json={"role": "maintainer"},
        headers=make_headers(ADMIN),
    )
    assert response.status_code == 200, response.get_json()
    assert response.get_json() == {"group": group, "role": "maintainer"}


@pytest.mark.parametrize("user", [ALICE2, "groups/a|x"])
def test_old_namespaced_paths_gone(two_issuers: FlaskClient, user: str) -> None:
    """The former paths of namespaced users' roles are not found or a group's.

    Only `groups/...` is routed, to the roles of a group of that name, which
    only members of the group and admins can be granted.
    """
    client = two_issuers
    service_id = register(client, ALICE)
    url = f"{BASE}/services/{service_id}/permissions/{user}"
    expected = 403 if user.startswith("groups/") else 404
    response = client.put(url, json={"role": "owner"}, headers=make_headers(ALICE))
    assert response.status_code == expected, response.get_json()


@pytest.mark.parametrize(
    "user", [f"{ISSUER2}../x", quote(f"{ISSUER2}../x", safe=""), "a/./b", "a%5C..%5Cb"]
)
def test_namespaced_dot_segments(two_issuers: FlaskClient, user: str) -> None:
    """User identifiers with dot segments are rejected, also with slashes."""
    client = two_issuers
    service_id = register(client, ALICE)
    response = client.put(
        f"{BASE}/services/{service_id}/permissions/users/{user}",
        json={"role": "maintainer"},
        headers=make_headers(ALICE),
    )
    assert response.status_code == 400, response.get_json()


@pytest.mark.parametrize("namespace", ["groups", "groups/a", "groups\\a", "users"])
def test_namespaces_named_like_paths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    app_env: None,
    namespace: str,
) -> None:
    """Namespaces may have any first segment, also `groups` or `users`.

    The identifiers of their users are under `users/`, whatever they contain.
    """
    overlay = {
        "security": {
            "auth": {"issuers": [{"issuer": ISSUER, "namespace": namespace}, ISSUER2]}
        }
    }
    client = _create_app(monkeypatch, tmp_path, overlay)
    service_id = register(client, ALICE)
    user = f"{namespace}|bob"
    url = f"{BASE}/services/{service_id}/permissions/users/{quote(user, safe='')}"
    owner = make_headers(ALICE)
    response = client.put(url, json={"role": "maintainer"}, headers=owner)
    assert response.status_code == 200, response.get_json()
    assert response.get_json() == {"userId": user, "role": "maintainer"}
    roles = f"{BASE}/services/{service_id}/permissions"
    role = {"userId": user, "role": "maintainer"}
    assert role in client.get(roles, headers=owner).get_json()
    assert client.delete(url, headers=owner).status_code == 200
    assert role not in client.get(roles, headers=owner).get_json()


def test_service_types_by_issuer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, app_env: None
) -> None:
    """Limits of unused service types are per user, also across issuers."""
    limit = {"custom": {"access_control": {"max_unused_service_types": 1}}}
    client = _create_app(monkeypatch, tmp_path, TWO_ISSUERS, limit)

    def add(artifact: str, headers: dict[str, str]) -> int:
        """Add a service type.

        Args:
            artifact: Artifact of the type.
            headers: Request headers, with the access token of the user.

        Returns:
            Status code of the response.
        """
        service_type = {"group": "org.example", "artifact": artifact, "version": "1"}
        response = client.post(
            f"{BASE}/services/types", json=service_type, headers=headers
        )
        return response.status_code

    assert add("first", make_headers(ALICE)) == 201
    assert add("second", _alice2()) == 201
    assert add("third", make_headers(ALICE)) == 409
    assert add("third", _alice2()) == 409


def test_upgrade_bare_namespace(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, app_env: None
) -> None:
    """Adding an issuer keeps stored users of the first one (`namespace: ""`)."""
    client = _create_app(monkeypatch, tmp_path, BARE)
    service_id = register(client, ALICE)
    client = _create_app(monkeypatch, tmp_path, TWO_ISSUERS)
    assert _update(client, service_id, make_headers(ALICE)) == 200
    assert _update(client, service_id, _alice2()) == 403


def test_upgrade_namespaced(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, app_env: None
) -> None:
    """Adding an issuer with namespaced subjects needs the migration script.

    Without it, stored users of the first issuer lose their roles; with
    it (`python -m cloud_registry.namespace_subjects`), they keep them, also
    their roles on services and the service types they added.
    """
    client = _create_app(monkeypatch, tmp_path, BARE)
    service_id = register(client, ALICE)
    namespaced = {"security": {"auth": {"issuers": [ISSUER, ISSUER2]}}}
    client = _create_app(monkeypatch, tmp_path, namespaced)
    assert _update(client, service_id, make_headers(ALICE)) == 403
    with client.application.app_context():
        counts = namespace_subjects(ISSUER)
    assert counts["rules"] == 1
    # running instances reload the rules (`mark_changed()`)
    assert _update(client, service_id, make_headers(ALICE)) == 200
    me = client.get(f"{BASE}/me", headers=make_headers(ALICE)).get_json()
    assert me["userId"] == ALICE
    assert {"serviceId": service_id, "role": "owner"} in me["services"]
    assert _update(client, service_id, _alice2()) == 403


def test_upgrade_single_issuer_bare(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, app_env: None
) -> None:
    """A single issuer with `namespace: ""` keeps the users stored before.

    Before FOCA 0.23, subjects of a single trusted issuer were bare; keeping
    them bare needs nothing else.
    """
    client = _create_app(monkeypatch, tmp_path, BARE)
    service_id = register(client, ALICE)
    client = _create_app(monkeypatch, tmp_path, BARE)
    assert _update(client, service_id, make_headers(ALICE)) == 200
    me = client.get(f"{BASE}/me", headers=make_headers(ALICE)).get_json()
    assert me["userId"] == USER_SUBJECT


def test_upgrade_single_issuer_namespaced(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, app_env: None
) -> None:
    """A single issuer namespaces its subjects, after the migration too.

    Since FOCA 0.23, subjects of a single trusted issuer are namespaced
    unless it keeps them bare: users stored bare lose their roles until the
    migration namespaces them.
    """
    client = _create_app(monkeypatch, tmp_path, BARE)
    service_id = register(client, ALICE)
    client = _create_app(monkeypatch, tmp_path)
    assert _update(client, service_id, make_headers(ALICE)) == 403
    with client.application.app_context():
        counts = namespace_subjects(ISSUER)
    assert counts["rules"] == 1
    assert _update(client, service_id, make_headers(ALICE)) == 200
    me = client.get(f"{BASE}/me", headers=make_headers(ALICE)).get_json()
    assert me["userId"] == ALICE
    assert {"serviceId": service_id, "role": "owner"} in me["services"]
