"""The anchor file: chain head kept *outside* the database (F-01 / N-2).

Without it a tail truncation or a snapshot rollback is invisible, because the
chain alone validates perfectly.  The anchor is written after the commit and
only ever moves forward.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _iso(ts: float) -> str:
    return (datetime.fromtimestamp(ts, tz=timezone.utc)
            .isoformat(timespec="milliseconds").replace("+00:00", "Z"))


def _replace_with_retry(source: str, target: str, attempts: int = 5,
                        delay: float = 0.05) -> None:
    """`os.replace` with a short retry for Windows sharing violations (X-04)."""
    last: OSError | None = None
    for index in range(attempts):
        try:
            os.replace(source, target)
            return
        except PermissionError as exc:  # pragma: no cover - Windows only
            last = exc
            time.sleep(delay * (index + 1))
    if last is not None:
        raise last


@dataclass
class Anchor:
    path: Path
    db_id: str | None = None

    # -- io ---------------------------------------------------------------
    def read(self) -> dict[str, Any] | None:
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or "seq" not in data or "hash" not in data:
            return None
        return data

    def write(self, *, seq: int, hash_hex: str, at: float) -> bool:
        """Atomically replace the anchor.  Never moves backwards (N-2)."""
        current = self.read()
        if current is not None:
            try:
                current_seq = int(current.get("seq", -1))
            except (TypeError, ValueError):
                current_seq = -1
            if current_seq > int(seq):
                return False
            if current_seq == int(seq) and current.get("hash") != hash_hex:
                # 같은 길이에서 해시가 다르다 = 체인이 같은 자리에서 다시 쓰였다.
                # 앵커를 덮어쓰면 유일한 외부 증거가 사라지므로 거절한다(N-2).
                return False
        payload = {
            "schema": 1,
            "db_id": self.db_id,
            "seq": int(seq),
            "hash": hash_hex,
            "at": _iso(at),
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        directory = str(self.path.parent)
        fd, tmp = tempfile.mkstemp(prefix=self.path.name + ".", suffix=".tmp",
                                   dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(payload, handle, sort_keys=True, separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            if hasattr(os, "chmod"):
                try:
                    os.chmod(tmp, 0o600)
                except OSError:
                    pass
            _replace_with_retry(tmp, str(self.path))
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        return True

    def remove(self) -> None:
        try:
            os.unlink(str(self.path))
        except OSError:
            pass

    def matches_db(self) -> bool:
        data = self.read()
        if data is None or self.db_id is None:
            return True
        return data.get("db_id") in (None, self.db_id)
