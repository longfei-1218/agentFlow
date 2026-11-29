"""对话发送令牌桶：按用户限速，不按会话。

运行中的追加消息也要经过这里，避免用户用排队绕开频率限制。
单进程内存实现；多 worker 部署时应换成 Redis 共享计数。
"""
import time
from dataclasses import dataclass

CAPACITY = 8
REFILL_PER_SECOND = 0.2  # 12 条 / 分钟


@dataclass
class _Bucket:
    tokens: float
    updated_at: float


class ChatRateLimiter:
    def __init__(self, capacity: int = CAPACITY, refill: float = REFILL_PER_SECOND) -> None:
        self.capacity = capacity
        self.refill = refill
        self._buckets: dict[str, _Bucket] = {}

    def consume(self, key: str) -> tuple[bool, int]:
        now = time.monotonic()
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = _Bucket(tokens=float(self.capacity), updated_at=now)
            self._buckets[key] = bucket
        else:
            bucket.tokens = min(
                float(self.capacity),
                bucket.tokens + (now - bucket.updated_at) * self.refill,
            )
            bucket.updated_at = now
        if bucket.tokens < 1:
            needed = (1 - bucket.tokens) / self.refill
            return False, max(1, int(needed + 0.999))
        bucket.tokens -= 1
        if len(self._buckets) > 10_000:
            self._prune(now)
        return True, 0

    def _prune(self, now: float) -> None:
        stale = [key for key, bucket in self._buckets.items() if now - bucket.updated_at > 600]
        for key in stale:
            self._buckets.pop(key, None)

    def reset(self) -> None:
        self._buckets.clear()


chat_rate_limiter = ChatRateLimiter()
