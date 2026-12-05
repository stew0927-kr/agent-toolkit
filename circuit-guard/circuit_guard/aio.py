"""asyncio 어댑터 — 동기 `Guard.invoke`를 이벤트 루프 밖 스레드에서 돌린다.

슬롯 회수 규칙은 동기 경로와 같다: 완료 시 반납, 호출자 타임아웃 시 미반납.
"""

from __future__ import annotations

import asyncio
from functools import partial
from typing import Any, Callable, TypeVar

T = TypeVar("T")


async def invoke_async(guard: Any, fn: Callable[..., T], *args: Any, **kwargs: Any) -> Any:
    return await asyncio.to_thread(partial(guard.invoke, fn, *args, **kwargs))


__all__ = ["invoke_async"]
