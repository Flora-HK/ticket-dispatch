import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry
from sqlmodel import Session

from app.api.deps import get_login_rate_limiter
from app.application import identity
from app.core.config import settings
from app.infrastructure.cache.login_rate_limit import LoginRateLimiter
from app.main import app
from app.schemas.identity import UserCreate


def test_login_rate_limit_ip_boundary() -> None:
    """第 30 次允许，第 31 次由 IP 桶阻断。"""

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        for index in range(30):
            response = client.post(
                f"{settings.API_V1_STR}/login/access-token",
                data={
                    "username": f"missing-ip-{index}@example.com",
                    "password": "incorrect-password",
                },
                headers={"X-Forwarded-For": "198.51.100.10"},
            )
            assert response.status_code == 401

        limited = client.post(
            f"{settings.API_V1_STR}/login/access-token",
            data={
                "username": "missing-ip-30@example.com",
                "password": "incorrect-password",
            },
            headers={"X-Forwarded-For": "198.51.100.10"},
        )

    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "RATE_LIMITED"
    assert int(limited.headers["Retry-After"]) >= 1
    assert limited.headers["X-Request-ID"] == limited.json()["error"]["request_id"]


def test_login_rate_limit_account_failure_boundary() -> None:
    """账号失败桶前 10 次允许，第 11 次阻断。"""

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        for index in range(10):
            response = client.post(
                f"{settings.API_V1_STR}/login/access-token",
                data={
                    "username": str(settings.FIRST_SUPERUSER),
                    "password": "incorrect-password",
                },
                headers={"X-Forwarded-For": f"203.0.113.{index + 1}"},
            )
            assert response.status_code == 401

        limited = client.post(
            f"{settings.API_V1_STR}/login/access-token",
            data={
                "username": str(settings.FIRST_SUPERUSER),
                "password": "incorrect-password",
            },
            headers={"X-Forwarded-For": "203.0.113.11"},
        )

    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "RATE_LIMITED"


def test_account_failure_bucket_normalizes_case_and_whitespace() -> None:
    """账号大小写和首尾空格不能创建新的失败桶。"""

    email = str(settings.FIRST_SUPERUSER)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        for index in range(10):
            username = f" {email.upper() if index % 2 else email} "
            response = client.post(
                f"{settings.API_V1_STR}/login/access-token",
                data={
                    "username": username,
                    "password": "incorrect-password",
                },
                headers={"X-Forwarded-For": f"198.20.0.{index + 1}"},
            )
            assert response.status_code == 401

        limited = client.post(
            f"{settings.API_V1_STR}/login/access-token",
            data={
                "username": email.lower(),
                "password": "incorrect-password",
            },
            headers={"X-Forwarded-For": "198.20.0.11"},
        )

    assert limited.status_code == 429


def test_login_success_clears_account_failures() -> None:
    """成功登录后，账号失败计数从零重新开始。"""

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        for index in range(9):
            response = client.post(
                f"{settings.API_V1_STR}/login/access-token",
                data={
                    "username": str(settings.FIRST_SUPERUSER),
                    "password": "incorrect-password",
                },
                headers={"X-Forwarded-For": f"198.18.0.{index + 1}"},
            )
            assert response.status_code == 401

        success = client.post(
            f"{settings.API_V1_STR}/login/access-token",
            data={
                "username": str(settings.FIRST_SUPERUSER),
                "password": settings.FIRST_SUPERUSER_PASSWORD,
            },
            headers={"X-Forwarded-For": "198.18.0.20"},
        )
        assert success.status_code == 200

        for index in range(9):
            response = client.post(
                f"{settings.API_V1_STR}/login/access-token",
                data={
                    "username": str(settings.FIRST_SUPERUSER),
                    "password": "incorrect-password",
                },
                headers={"X-Forwarded-For": f"198.18.0.{index + 21}"},
            )
            assert response.status_code == 401


def test_login_success_does_not_clear_ip_attempts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """成功登录只清账号失败桶，不清除 IP 尝试桶。"""

    monkeypatch.setattr(settings, "LOGIN_RATE_LIMIT_IP_PER_MINUTE", 2)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        failed = client.post(
            f"{settings.API_V1_STR}/login/access-token",
            data={
                "username": str(settings.FIRST_SUPERUSER),
                "password": "incorrect-password",
            },
            headers={"X-Forwarded-For": "198.51.100.70"},
        )
        assert failed.status_code == 401

        success = client.post(
            f"{settings.API_V1_STR}/login/access-token",
            data={
                "username": str(settings.FIRST_SUPERUSER),
                "password": settings.FIRST_SUPERUSER_PASSWORD,
            },
            headers={"X-Forwarded-For": "198.51.100.70"},
        )
        assert success.status_code == 200

        limited = client.post(
            f"{settings.API_V1_STR}/login/access-token",
            data={
                "username": "another@example.com",
                "password": "incorrect-password",
            },
            headers={"X-Forwarded-For": "198.51.100.70"},
        )

    assert limited.status_code == 429


def test_inactive_user_attempts_count_as_account_failures(db: Session) -> None:
    """停用账号的登录尝试进入账号失败桶。"""

    email = "inactive-rate-limit@example.com"
    password = "inactive-user-password"
    user = identity.create_user(
        session=db,
        user_create=UserCreate(email=email, password=password),
    )
    user.is_active = False
    db.add(user)
    db.commit()

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        for index in range(10):
            response = client.post(
                f"{settings.API_V1_STR}/login/access-token",
                data={"username": email, "password": password},
                headers={"X-Forwarded-For": f"198.21.0.{index + 1}"},
            )
            assert response.status_code == 403

        limited = client.post(
            f"{settings.API_V1_STR}/login/access-token",
            data={"username": email, "password": password},
            headers={"X-Forwarded-For": "198.21.0.11"},
        )

    assert limited.status_code == 429


def test_login_account_failure_limit_is_atomic_under_concurrency() -> None:
    """达到边界前的并发请求不能同时绕过账号失败阈值。"""

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        for index in range(9):
            response = client.post(
                f"{settings.API_V1_STR}/login/access-token",
                data={
                    "username": str(settings.FIRST_SUPERUSER),
                    "password": "incorrect-password",
                },
                headers={"X-Forwarded-For": f"198.19.0.{index + 1}"},
            )
            assert response.status_code == 401

        def attempt(index: int) -> int:
            return client.post(
                f"{settings.API_V1_STR}/login/access-token",
                data={
                    "username": str(settings.FIRST_SUPERUSER),
                    "password": "incorrect-password",
                },
                headers={"X-Forwarded-For": f"198.19.0.{index + 20}"},
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as executor:
            statuses = list(executor.map(attempt, range(2)))

    assert sorted(statuses) == [401, 429]


def test_trusted_proxy_uses_forwarded_client_ip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """可信代理后的不同客户端拥有独立 IP 桶。"""

    monkeypatch.setattr(settings, "LOGIN_RATE_LIMIT_IP_PER_MINUTE", 2)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        for index in range(2):
            response = client.post(
                f"{settings.API_V1_STR}/login/access-token",
                data={
                    "username": f"trusted-a-{index}@example.com",
                    "password": "incorrect-password",
                },
                headers={"X-Forwarded-For": "198.51.100.20"},
            )
            assert response.status_code == 401

        limited = client.post(
            f"{settings.API_V1_STR}/login/access-token",
            data={
                "username": "trusted-a-limited@example.com",
                "password": "incorrect-password",
            },
            headers={"X-Forwarded-For": "198.51.100.20"},
        )
        other_client = client.post(
            f"{settings.API_V1_STR}/login/access-token",
            data={
                "username": "trusted-b@example.com",
                "password": "incorrect-password",
            },
            headers={"X-Forwarded-For": "198.51.100.21"},
        )

    assert limited.status_code == 429
    assert other_client.status_code == 401


def test_untrusted_peer_cannot_spoof_forwarded_ip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """不可信直接 peer 提供的转发头不能绕过共享 IP 桶。"""

    monkeypatch.setattr(settings, "LOGIN_RATE_LIMIT_IP_PER_MINUTE", 2)
    with TestClient(app, client=("192.0.2.10", 50000)) as client:
        for index in range(2):
            response = client.post(
                f"{settings.API_V1_STR}/login/access-token",
                data={
                    "username": f"spoof-{index}@example.com",
                    "password": "incorrect-password",
                },
                headers={"X-Forwarded-For": f"198.51.100.{index + 30}"},
            )
            assert response.status_code == 401

        limited = client.post(
            f"{settings.API_V1_STR}/login/access-token",
            data={
                "username": "spoof-limited@example.com",
                "password": "incorrect-password",
            },
            headers={"X-Forwarded-For": "198.51.100.99"},
        )

    assert limited.status_code == 429


def test_login_rate_limit_window_recovers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """IP 窗口 TTL 到期后允许重新尝试。"""

    monkeypatch.setattr(settings, "LOGIN_RATE_LIMIT_IP_PER_MINUTE", 2)
    monkeypatch.setattr(settings, "LOGIN_RATE_LIMIT_IP_WINDOW_SECONDS", 1)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        for index in range(2):
            response = client.post(
                f"{settings.API_V1_STR}/login/access-token",
                data={
                    "username": f"window-{index}@example.com",
                    "password": "incorrect-password",
                },
                headers={"X-Forwarded-For": "198.51.100.40"},
            )
            assert response.status_code == 401

        limited = client.post(
            f"{settings.API_V1_STR}/login/access-token",
            data={
                "username": "window-limited@example.com",
                "password": "incorrect-password",
            },
            headers={"X-Forwarded-For": "198.51.100.40"},
        )
        assert limited.status_code == 429

        time.sleep(1.1)
        recovered = client.post(
            f"{settings.API_V1_STR}/login/access-token",
            data={
                "username": "window-recovered@example.com",
                "password": "incorrect-password",
            },
            headers={"X-Forwarded-For": "198.51.100.40"},
        )

    assert recovered.status_code == 401


def test_login_rate_limit_fails_open_when_redis_is_unavailable(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Redis 故障不能阻断正确登录，也不能泄露凭据。"""

    unavailable_client = Redis(
        host="127.0.0.1",
        port=1,
        db=15,
        socket_connect_timeout=0.1,
        socket_timeout=0.1,
        retry=Retry(NoBackoff(), 0),
    )
    limiter = LoginRateLimiter(unavailable_client)
    app.dependency_overrides[get_login_rate_limiter] = lambda: limiter
    caplog.set_level("WARNING", logger="app.request")
    try:
        with TestClient(app, client=("127.0.0.1", 50000)) as client:
            response = client.post(
                f"{settings.API_V1_STR}/login/access-token",
                data={
                    "username": str(settings.FIRST_SUPERUSER),
                    "password": settings.FIRST_SUPERUSER_PASSWORD,
                },
                headers={"X-Forwarded-For": "198.51.100.50"},
            )
    finally:
        app.dependency_overrides.pop(get_login_rate_limiter, None)
        unavailable_client.close()

    assert response.status_code == 200
    messages = "\n".join(record.getMessage() for record in caplog.records)
    record_data = "\n".join(str(record.__dict__) for record in caplog.records)
    assert "login_rate_limit_unavailable" in messages
    assert str(settings.FIRST_SUPERUSER) not in messages
    assert settings.FIRST_SUPERUSER_PASSWORD not in messages
    assert str(settings.FIRST_SUPERUSER) not in record_data
    assert settings.FIRST_SUPERUSER_PASSWORD not in record_data


def test_login_rate_limiter_write_operations_fail_open(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """账号失败写入、清桶和释放槽位在 Redis 故障时均不抛异常。"""

    unavailable_client = Redis(
        host="127.0.0.1",
        port=1,
        db=15,
        socket_connect_timeout=0.1,
        socket_timeout=0.1,
        retry=Retry(NoBackoff(), 0),
    )
    limiter = LoginRateLimiter(unavailable_client)
    caplog.set_level("WARNING", logger="app.request")
    try:
        limiter.record_failure("user@example.com", request_id="request-1")
        limiter.clear_failures("user@example.com", request_id="request-2")
        limiter.release_pending("user@example.com", request_id="request-3")
    finally:
        unavailable_client.close()

    assert len(caplog.records) == 3
    assert all(
        record.getMessage() == "login_rate_limit_unavailable"
        for record in caplog.records
    )


def test_login_rate_limit_redis_keys_are_hashed(
    redis_test_database: Redis,
) -> None:
    """Redis 不保存原始账号或客户端 IP。"""

    email = "rate-limit-sensitive@example.com"
    ip = "198.51.100.60"
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        response = client.post(
            f"{settings.API_V1_STR}/login/access-token",
            data={
                "username": email,
                "password": "incorrect-password",
            },
            headers={"X-Forwarded-For": ip},
        )

    assert response.status_code == 401
    keys = redis_test_database.keys("ticket-dispatch:login:*")
    assert any(":ip:" in key for key in keys)
    assert any(":account:" in key for key in keys)
    assert all(email not in key for key in keys)
    assert all(ip not in key for key in keys)


def test_login_rate_limit_openapi_contract() -> None:
    """仅 EP-01 暴露 429，并声明 Retry-After。"""

    spec = app.openapi()
    login_operation = spec["paths"][f"{settings.API_V1_STR}/login/access-token"]["post"]
    users_me_operation = spec["paths"][f"{settings.API_V1_STR}/users/me"]["get"]
    limited_response = login_operation["responses"]["429"]

    assert (
        limited_response["content"]["application/json"]["schema"]["$ref"]
        == "#/components/schemas/ErrorResponse"
    )
    assert "Retry-After" in limited_response["headers"]
    assert "429" not in users_me_operation["responses"]
    assert (
        len(
            [
                (path, method)
                for path, operations in spec["paths"].items()
                for method in operations
                if method in {"get", "post", "put", "patch", "delete"}
            ]
        )
        == 36
    )
