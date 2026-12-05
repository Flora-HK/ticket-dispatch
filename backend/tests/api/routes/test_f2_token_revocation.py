"""F2 Token 撤销版本验收。"""

import uuid
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.application import identity
from app.core import security
from app.core.config import settings
from app.core.db import engine
from app.core.seed import (
    VS1_DEMO_PASSWORD,
    VS1_SUBMITTER_EMAIL,
    seed_vs1_demo_data,
)
from app.main import app
from app.models.identity import User


@pytest.fixture()
def f2_db(clean_db: Session) -> Generator[None]:
    with Session(engine) as setup_session:
        seed_vs1_demo_data(setup_session)
    clean_db.expunge_all()
    yield
    clean_db.rollback()
    clean_db.expunge_all()


pytestmark = pytest.mark.usefixtures("f2_db")

_MISSING = object()


def _login(client: TestClient, email: str, password: str) -> dict[str, str]:
    response = client.post(
        f"{settings.API_V1_STR}/login/access-token",
        data={"username": email, "password": password},
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _admin_headers(client: TestClient) -> dict[str, str]:
    return _login(
        client,
        str(settings.FIRST_SUPERUSER),
        settings.FIRST_SUPERUSER_PASSWORD,
    )


def _idempotency_key() -> str:
    return str(uuid.uuid4())


def _db_user(email: str) -> User:
    with Session(engine) as session:
        user = identity.get_user_by_email(session=session, email=email)
        assert user is not None
        return user


def _create_user(
    client: TestClient,
    *,
    admin_headers: dict[str, str],
    email: str,
    password: str,
    roles: list[str],
) -> dict[str, object]:
    response = client.post(
        f"{settings.API_V1_STR}/users",
        headers={**admin_headers, "Idempotency-Key": _idempotency_key()},
        json={
            "email": email,
            "password": password,
            "roles": roles,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _manual_token(*, user_id: uuid.UUID, ver: object = _MISSING) -> str:
    payload: dict[str, object] = {
        "exp": datetime.now(UTC) + timedelta(minutes=5),
        "sub": str(user_id),
    }
    if ver is not _MISSING:
        payload["ver"] = ver
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=security.ALGORITHM)


def test_f2_login_token_contains_database_auth_version(
    client: TestClient,
) -> None:
    headers = _login(client, VS1_SUBMITTER_EMAIL, VS1_DEMO_PASSWORD)
    token = headers["Authorization"].removeprefix("Bearer ")
    payload = jwt.decode(
        token,
        settings.SECRET_KEY,
        algorithms=[security.ALGORITHM],
    )

    assert set(payload) == {"exp", "sub", "ver"}
    assert payload["ver"] == 1
    assert _db_user(VS1_SUBMITTER_EMAIL).auth_version == 1


def test_f2_role_change_revokes_only_the_target_users_token(
    client: TestClient,
) -> None:
    admin_headers = _admin_headers(client)
    email = "f2-role-user@example.com"
    password = "f2-role-password"
    created = _create_user(
        client,
        admin_headers=admin_headers,
        email=email,
        password=password,
        roles=["SUBMITTER", "HANDLER"],
    )
    old_headers = _login(client, email, password)
    unrelated_headers = _login(client, VS1_SUBMITTER_EMAIL, VS1_DEMO_PASSWORD)

    replaced = client.put(
        f"{settings.API_V1_STR}/users/{created['id']}/roles",
        headers={**admin_headers, "Idempotency-Key": _idempotency_key()},
        json={"roles": ["SUBMITTER"], "expected_user_version": 1},
    )
    assert replaced.status_code == 200, replaced.text

    revoked = client.get(f"{settings.API_V1_STR}/users/me", headers=old_headers)
    assert revoked.status_code == 401
    assert revoked.json()["error"]["code"] == "INVALID_TOKEN"
    assert "ver" not in revoked.json()["error"]

    unaffected = client.get(
        f"{settings.API_V1_STR}/users/me",
        headers=unrelated_headers,
    )
    assert unaffected.status_code == 200

    new_headers = _login(client, email, password)
    me = client.get(f"{settings.API_V1_STR}/users/me", headers=new_headers)
    assert me.status_code == 200
    assert set(me.json()["roles"]) == {"SUBMITTER"}

    new_token = new_headers["Authorization"].removeprefix("Bearer ")
    payload = jwt.decode(
        new_token,
        settings.SECRET_KEY,
        algorithms=[security.ALGORITHM],
    )
    assert payload["ver"] == 2
    assert _db_user(email).auth_version == 2


def test_f2_account_status_transitions_revoke_old_tokens(
    client: TestClient,
) -> None:
    admin_headers = _admin_headers(client)
    email = "f2-status-user@example.com"
    password = "f2-status-password"
    created = _create_user(
        client,
        admin_headers=admin_headers,
        email=email,
        password=password,
        roles=["SUBMITTER"],
    )
    old_headers = _login(client, email, password)

    disabled = client.patch(
        f"{settings.API_V1_STR}/users/{created['id']}",
        headers={**admin_headers, "Idempotency-Key": _idempotency_key()},
        json={"is_active": False, "expected_user_version": 1},
    )
    assert disabled.status_code == 200, disabled.text
    assert _db_user(email).auth_version == 2

    revoked = client.get(f"{settings.API_V1_STR}/users/me", headers=old_headers)
    assert revoked.status_code == 401
    assert revoked.json()["error"]["code"] == "INVALID_TOKEN"

    inactive_login = client.post(
        f"{settings.API_V1_STR}/login/access-token",
        data={"username": email, "password": password},
    )
    assert inactive_login.status_code == 403
    assert inactive_login.json()["error"]["code"] == "INACTIVE_USER"

    enabled = client.patch(
        f"{settings.API_V1_STR}/users/{created['id']}",
        headers={**admin_headers, "Idempotency-Key": _idempotency_key()},
        json={"is_active": True, "expected_user_version": 2},
    )
    assert enabled.status_code == 200, enabled.text
    assert _db_user(email).auth_version == 3
    still_revoked = client.get(
        f"{settings.API_V1_STR}/users/me",
        headers=old_headers,
    )
    assert still_revoked.status_code == 401

    new_headers = _login(client, email, password)
    assert (
        client.get(f"{settings.API_V1_STR}/users/me", headers=new_headers).status_code
        == 200
    )


def test_f2_password_change_revokes_old_token(
    client: TestClient,
) -> None:
    admin_headers = _admin_headers(client)
    email = "f2-password-user@example.com"
    old_password = "f2-old-password"
    new_password = "f2-new-password"
    created = _create_user(
        client,
        admin_headers=admin_headers,
        email=email,
        password=old_password,
        roles=["SUBMITTER"],
    )
    old_headers = _login(client, email, old_password)

    changed = client.patch(
        f"{settings.API_V1_STR}/users/{created['id']}",
        headers={**admin_headers, "Idempotency-Key": _idempotency_key()},
        json={"password": new_password, "expected_user_version": 1},
    )
    assert changed.status_code == 200, changed.text
    assert _db_user(email).auth_version == 2

    old_token = client.get(f"{settings.API_V1_STR}/users/me", headers=old_headers)
    assert old_token.status_code == 401
    old_login = client.post(
        f"{settings.API_V1_STR}/login/access-token",
        data={"username": email, "password": old_password},
    )
    assert old_login.status_code == 401
    assert old_login.json()["error"]["code"] == "INVALID_CREDENTIALS"

    new_headers = _login(client, email, new_password)
    assert (
        client.get(f"{settings.API_V1_STR}/users/me", headers=new_headers).status_code
        == 200
    )


def test_f2_concurrent_role_replacements_increment_auth_version_once(
    client: TestClient,
) -> None:
    admin_headers = _admin_headers(client)
    email = "f2-concurrent-user@example.com"
    password = "f2-concurrent-password"
    created = _create_user(
        client,
        admin_headers=admin_headers,
        email=email,
        password=password,
        roles=["SUBMITTER"],
    )
    old_headers = _login(client, email, password)

    def replace(roles: list[str]) -> tuple[int, str | None]:
        with TestClient(app) as local_client:
            response = local_client.put(
                f"{settings.API_V1_STR}/users/{created['id']}/roles",
                headers={
                    **admin_headers,
                    "Idempotency-Key": _idempotency_key(),
                },
                json={"roles": roles, "expected_user_version": 1},
            )
            code = (
                response.json().get("error", {}).get("code")
                if "error" in response.json()
                else None
            )
            return response.status_code, code

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(replace, ["HANDLER"])
        second = executor.submit(replace, ["DISPATCHER"])
        results = [first.result(), second.result()]

    assert [status for status, _ in results].count(200) == 1
    rejected = [code for status, code in results if status != 200]
    assert rejected == ["STALE_VERSION"]
    assert _db_user(email).auth_version == 2
    assert (
        client.get(f"{settings.API_V1_STR}/users/me", headers=old_headers).status_code
        == 401
    )


def test_f2_legacy_token_without_ver_survives_only_at_version_one(
    client: TestClient,
) -> None:
    admin_headers = _admin_headers(client)
    email = "f2-legacy-user@example.com"
    password = "f2-legacy-password"
    created = _create_user(
        client,
        admin_headers=admin_headers,
        email=email,
        password=password,
        roles=["SUBMITTER", "HANDLER"],
    )
    legacy_token = _manual_token(user_id=uuid.UUID(str(created["id"])))
    legacy_headers = {"Authorization": f"Bearer {legacy_token}"}

    compatible = client.get(f"{settings.API_V1_STR}/users/me", headers=legacy_headers)
    assert compatible.status_code == 200

    replaced = client.put(
        f"{settings.API_V1_STR}/users/{created['id']}/roles",
        headers={**admin_headers, "Idempotency-Key": _idempotency_key()},
        json={"roles": ["SUBMITTER"], "expected_user_version": 1},
    )
    assert replaced.status_code == 200, replaced.text

    revoked = client.get(f"{settings.API_V1_STR}/users/me", headers=legacy_headers)
    assert revoked.status_code == 401
    assert revoked.json()["error"]["code"] == "INVALID_TOKEN"


@pytest.mark.parametrize("invalid_ver", [None, 0, -1, "1", 1.5, True])
def test_f2_invalid_version_claim_returns_invalid_token(
    client: TestClient,
    invalid_ver: object,
) -> None:
    user = _db_user(VS1_SUBMITTER_EMAIL)
    token = _manual_token(user_id=user.id, ver=invalid_ver)

    response = client.get(
        f"{settings.API_V1_STR}/users/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "INVALID_TOKEN"


def test_f2_last_admin_failure_rolls_back_auth_version(
    client: TestClient,
) -> None:
    admin_headers = _admin_headers(client)
    admin = _db_user(str(settings.FIRST_SUPERUSER))
    original_version = admin.version
    original_auth_version = admin.auth_version

    rejected = client.patch(
        f"{settings.API_V1_STR}/users/{admin.id}",
        headers={**admin_headers, "Idempotency-Key": _idempotency_key()},
        json={"is_active": False, "expected_user_version": original_version},
    )
    assert rejected.status_code == 409
    assert rejected.json()["error"]["code"] == "LAST_ADMIN_REQUIRED"

    refreshed = _db_user(str(settings.FIRST_SUPERUSER))
    assert refreshed.version == original_version
    assert refreshed.auth_version == original_auth_version
    assert (
        client.get(f"{settings.API_V1_STR}/users/me", headers=admin_headers).status_code
        == 200
    )
