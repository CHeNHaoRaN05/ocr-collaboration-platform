"""Atomic all-or-nothing request budgets for the current UTC minute."""
from collections import Counter
from threading import Lock
import time

# The hash is scoped to one minute. Rejected attempts contribute to monitoring
# but never exhaust another (e.g. shared team) budget.
_CONSUME = """
local k = KEYS[1]
if redis.call('HINCRBY', k, 'requests', 1) == 1 then
    redis.call('EXPIRE', k, 120)
end
local left = 1000000
for i = 1, #ARGV, 2 do
    local available = tonumber(ARGV[i+1]) - tonumber(redis.call('HGET', k, ARGV[i]) or '0')
    if available <= 0 then
        redis.call('HINCRBY', k, 'rejected', 1)
        return -1
    end
    left = math.min(left, available - 1)
end
for i = 1, #ARGV, 2 do redis.call('HINCRBY', k, ARGV[i], 1) end
return left
"""


class Unavailable(Exception):
    """Configured shared storage failed. Never silently split the budget."""


class RequestCounter:
    def __init__(self, url):
        self.backend = "redis" if url else "local"
        self._lock = Lock()
        self._minute = None
        self._counts = Counter()
        if url:
            from redis import Redis
            from redis.exceptions import RedisError
            self._redis_error = RedisError
            self._client = Redis.from_url(url, socket_connect_timeout=1, socket_timeout=1)

    def close(self):
        if self.backend == "redis":
            self._client.close()

    def _reset_local(self, minute):
        if minute != self._minute:
            self._minute = minute
            self._counts.clear()

    @staticmethod
    def _key(minute):
        return f"pdf-system:limits:v1:{minute}"

    def consume(self, budgets):
        """Return shared minimum remaining (-1 for rejection) and Retry-After."""
        if self.backend == "redis":
            try:
                args = [v for pair in budgets.items() for v in pair]
                minute, seconds = divmod(int(time.time()), 60)
                left = self._client.eval(_CONSUME, 1, self._key(minute), *args)
                return left, 60 - seconds
            except self._redis_error as exc:
                raise Unavailable from exc
        with self._lock:
            minute, seconds = divmod(int(time.time()), 60)
            self._reset_local(minute)
            self._counts["requests"] += 1
            left = min(limit - self._counts[key] for key, limit in budgets.items())
            if left <= 0:
                self._counts["rejected"] += 1
                return -1, 60 - seconds
            self._counts.update(budgets.keys())
            return left - 1, 60 - seconds

    def snapshot(self, team_ids):
        fields = ["requests", "rejected", *(f"team:{ident}" for ident in team_ids)]
        if self.backend == "redis":
            try:
                values = self._client.hmget(self._key(int(time.time()) // 60), fields)
                return {key: int(value or 0) for key, value in zip(fields, values)}
            except self._redis_error as exc:
                raise Unavailable from exc
        with self._lock:
            self._reset_local(int(time.time()) // 60)
            return {key: self._counts[key] for key in fields}
