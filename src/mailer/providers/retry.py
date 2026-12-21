from __future__ import annotations

import random
import time
from typing import Callable, TypeVar

T = TypeVar('T')


def retry_call(
    fn: Callable[[], T],
    *,
    max_retries: int = 3,
    base_seconds: float = 1.0,
    max_seconds: float = 30.0,
    is_retryable: Callable[[Exception], bool],
    sleep: Callable[[float], None] = time.sleep,
    rand: Callable[[], float] = random.random,
) -> T:
    attempt = 0
    while True:
        try:
            return fn()
        except Exception as e:
            if attempt >= max_retries or not is_retryable(e):
                raise
            delay = min(max_seconds, base_seconds * (2 ** attempt))
            # full jitter
            delay = delay * (0.5 + rand() / 2.0)
            sleep(delay)
            attempt += 1
