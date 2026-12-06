"""표준 입출력을 UTF-8로 고정한다.

Windows의 기본 파이프 인코딩(cp1252/cp949 등)에서 한글 JSON을 `print`하면
`UnicodeEncodeError`로 훅이 죽는다. 훅·CLI의 출력 계약은 UTF-8 JSON이므로
스트림 인코딩을 UTF-8로 바꾸고, 되돌릴 수 없는 스트림이면 조용히 넘어간다.
"""

from __future__ import annotations

import sys


def _already_utf8(stream: object) -> bool:
    encoding = (getattr(stream, "encoding", "") or "").lower().replace("-", "")
    return encoding == "utf8"


def ensure_utf8_io() -> None:
    """stdin/stdout/stderr를 UTF-8로 재설정한다(가능한 경우에만)."""
    for name in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is None or _already_utf8(stream):
            continue
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):  # 이미 닫혔거나 되돌릴 수 없는 스트림
            pass
