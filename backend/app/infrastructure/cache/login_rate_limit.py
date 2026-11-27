import hashlib
import hmac
import math
from dataclasses import dataclass

from redis import Redis
from redis.exceptions import RedisError

from app.core.config import settings
from app.core.logging import request_logger
from app.infrastructure.cache.redis import redis_client

# 账号失败数加上正在认证的 pending 槽位后判断上限，避免并发请求同时穿过阈值。
_RESERVE_ATTEMPT_SCRIPT = """
local ip_count = tonumber(redis.call("GET", KEYS[1]) or "0")
local ip_ttl_ms = redis.call("PTTL", KEYS[1])
local ip_limit = tonumber(ARGV[1])
local ip_window_ms = tonumber(ARGV[2])
local user_count = tonumber(redis.call("GET", KEYS[2]) or "0")
local user_ttl_ms = redis.call("PTTL", KEYS[2])
local user_limit = tonumber(ARGV[3])
local pending_count = tonumber(redis.call("GET", KEYS[3]) or "0")
local pending_ttl_ms = redis.call("PTTL", KEYS[3])

if ip_count >= ip_limit and ip_ttl_ms > 0 then
    return {0, math.max(1, math.ceil(ip_ttl_ms / 1000))}
end
if user_count + pending_count >= user_limit then
    local retry_ms = math.max(user_ttl_ms, pending_ttl_ms)
    return {0, math.max(1, math.ceil(retry_ms / 1000))}
end

local next_count = redis.call("INCR", KEYS[1])
if next_count == 1 or ip_ttl_ms < 0 then
    redis.call("PEXPIRE", KEYS[1], ip_window_ms)
end
if next_count > ip_limit then
    local remaining_ms = redis.call("PTTL", KEYS[1])
    return {0, math.max(1, math.ceil(remaining_ms / 1000))}
end
local next_pending = redis.call("INCR", KEYS[3])
if next_pending == 1 or pending_ttl_ms < 0 then
    redis.call("PEXPIRE", KEYS[3], tonumber(ARGV[4]))
end
return {1, 0}
"""

_RECORD_FAILURE_SCRIPT = """
local pending = tonumber(redis.call("GET", KEYS[2]) or "0")
if pending > 0 then
    redis.call("DECR", KEYS[2])
end
local count = redis.call("INCR", KEYS[1])
local limit = tonumber(ARGV[2])
if count == 1 then
    redis.call("PEXPIRE", KEYS[1], tonumber(ARGV[1]))
end
if count > limit then
    redis.call("SET", KEYS[1], limit, "KEEPTTL")
    return limit
end
return count
"""

_CLEAR_FAILURE_SCRIPT = """
local pending = tonumber(redis.call("GET", KEYS[2]) or "0")
if pending > 0 then
    redis.call("DECR", KEYS[2])
end
redis.call("DEL", KEYS[1])
return 1
"""

_RELEASE_PENDING_SCRIPT = """
local pending = tonumber(redis.call("GET", KEYS[1]) or "0")
if pending > 0 then
    redis.call("DECR", KEYS[1])
end
return 1
"""


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    limited: bool
    retry_after_seconds: int = 0


class LoginRateLimiter:
    """使用 Redis 原子脚本执行登录限流的短期状态组件。"""

    def __init__(self, client: Redis) -> None:
        self._client = client
        self._reserve_attempt = client.register_script(_RESERVE_ATTEMPT_SCRIPT)
        self._record_failure = client.register_script(_RECORD_FAILURE_SCRIPT)
        self._clear_failure = client.register_script(_CLEAR_FAILURE_SCRIPT)
        self._release_pending = client.register_script(_RELEASE_PENDING_SCRIPT)

    def _key(self, kind: str, value: str) -> str:
        # HMAC 让 Redis 键可稳定去重，同时不在缓存中保存原始邮箱或 IP。
        digest = hmac.new(
            settings.SECRET_KEY.encode("utf-8"),
            f"{kind}:{value}".encode(),
            hashlib.sha256,
        ).hexdigest()
        return f"ticket-dispatch:login:{kind}:{digest}"

    def reserve_attempt(
        self,
        *,
        ip: str,
        account: str,
        request_id: str,
    ) -> RateLimitDecision:
        normalized_account = account.strip().casefold()
        try:
            allowed, retry_after = self._reserve_attempt(
                keys=[
                    self._key("ip", ip),
                    self._key("account", normalized_account),
                    self._key("account-pending", normalized_account),
                ],
                args=[
                    settings.LOGIN_RATE_LIMIT_IP_PER_MINUTE,
                    settings.LOGIN_RATE_LIMIT_IP_WINDOW_SECONDS * 1000,
                    settings.LOGIN_RATE_LIMIT_USER_FAILURES,
                    30_000,
                ],
            )
        except (RedisError, OSError, TimeoutError) as exc:
            # 限流是纵深防御；Redis 故障不能把 PostgreSQL 认证整体变成不可用。
            self._log_unavailable(request_id=request_id, exc=exc)
            return RateLimitDecision(limited=False)
        return RateLimitDecision(
            limited=not bool(allowed),
            retry_after_seconds=max(1, math.ceil(int(retry_after))),
        )

    def record_failure(self, account: str, *, request_id: str) -> None:
        try:
            self._record_failure(
                keys=[
                    self._key("account", account.strip().casefold()),
                    self._key("account-pending", account.strip().casefold()),
                ],
                args=[
                    settings.LOGIN_RATE_LIMIT_USER_WINDOW_SECONDS * 1000,
                    settings.LOGIN_RATE_LIMIT_USER_FAILURES,
                ],
            )
        except (RedisError, OSError, TimeoutError) as exc:
            self._log_unavailable(request_id=request_id, exc=exc)

    def clear_failures(self, account: str, *, request_id: str) -> None:
        try:
            self._clear_failure(
                keys=[
                    self._key("account", account.strip().casefold()),
                    self._key("account-pending", account.strip().casefold()),
                ]
            )
        except (RedisError, OSError, TimeoutError) as exc:
            self._log_unavailable(request_id=request_id, exc=exc)

    def release_pending(self, account: str, *, request_id: str) -> None:
        try:
            self._release_pending(
                keys=[self._key("account-pending", account.strip().casefold())]
            )
        except (RedisError, OSError, TimeoutError) as exc:
            self._log_unavailable(request_id=request_id, exc=exc)

    @staticmethod
    def _log_unavailable(*, request_id: str, exc: Exception) -> None:
        request_logger.warning(
            "login_rate_limit_unavailable",
            extra={
                "event": "login_rate_limit_unavailable",
                "request_id": request_id,
                "exception_type": type(exc).__name__,
            },
        )


login_rate_limiter = LoginRateLimiter(redis_client)
