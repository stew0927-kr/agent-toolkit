"""입력 파일 읽기 — 정규 파일만, BOM 허용, 인코딩·존재 오류는 BM-U007(M-9/m-1/L-2)."""

from __future__ import annotations

import os
import stat

from .errors import UsageError

#: `--from-json`/`--detail-file`이 받는 최대 크기(바이트). 무제한 read로 OOM이 나지 않게 한다.
TEXT_FILE_MAX_BYTES = 64 * 1024 * 1024


def read_text_file(path_text: str, *, max_bytes: int = TEXT_FILE_MAX_BYTES,
                   kind: str = "text") -> str:
    """`kind`는 너무 큰 파일의 오류 코드를 고른다(text|detail|vector)."""
    path = os.path.abspath(os.path.expanduser(path_text))
    try:
        info = os.stat(path)
    except FileNotFoundError as exc:
        raise UsageError(message=f"cannot read input file: {path_text}", code="BM-U007",
                         hint="check the path") from exc
    except OSError as exc:
        raise UsageError(message=f"cannot stat input file: {path_text}", code="BM-U007") from exc
    if not stat.S_ISREG(info.st_mode):
        raise UsageError(message=f"input is not a regular file: {path_text}", code="BM-U007",
                         hint="devices, FIFOs and directories are not accepted")
    if info.st_size > max_bytes:
        raise UsageError(message=f"input file is too large ({info.st_size} bytes)",
                         code={"detail": "BM-E106", "vector": "BM-U014"}.get(kind, "BM-U007"),
                         hint=f"the limit is {max_bytes} bytes")
    try:
        with open(path, "r", encoding="utf-8-sig", errors="strict") as handle:
            data = handle.read(max_bytes + 1)
    except UnicodeDecodeError as exc:
        raise UsageError(message=f"input file is not valid UTF-8: {path_text}",
                         code="BM-U007",
                         hint="save the file as UTF-8 (BOM is fine; cp949 is not)") from exc
    except OSError as exc:
        raise UsageError(message=f"cannot read input file: {path_text}",
                         code="BM-U007") from exc
    if len(data) > max_bytes:
        raise UsageError(message="input file is too large",
                         code={"detail": "BM-E106", "vector": "BM-U014"}.get(kind, "BM-U007"),
                         hint=f"the limit is {max_bytes} bytes")
    return data
