"""원자적 부분 결과 저장소 (스키마 2: partial.json + events.jsonl + text.part, 커밋 경계 보존).

POSIX 권한은 PLAN L-17/§8.4를 따른다: 상태 디렉터리 0700, ``partial.json``·``events.jsonl``·
``text.part`` 0600(umask 무시). 체크포인트는 증분 SHA-256 상태를 써서 파일 전체를 다시 읽지
않는다(SG-A4).
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import time
from typing import Any
import uuid

from .errors import StoreError
from .models import SSEEvent, mask_url

SCHEMA_VERSION = 2
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_RESERVED_RUN_IDS = {
    ".",
    "..",
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_STALE_TMP_SECONDS = 3600.0


def default_state_dir() -> Path:
    env = os.environ.get("STREAM_GUARD_STATE_DIR")
    if env:
        return Path(env)
    return Path.home() / ".stream-guard" / "runs"


def validate_run_id(run_id: str) -> str:
    if not run_id or not _RUN_ID_RE.match(run_id):
        raise StoreError(f"올바르지 않은 run_id입니다: {run_id!r}", code="SG-S003")
    # Windows는 끝 점/공백을 잘라내 다른 디렉터리를 만들고, 장치 이름은 예약되어 있다(SG-A16).
    if run_id.endswith((".", " ")):
        raise StoreError(f"run_id는 점(.)이나 공백으로 끝날 수 없습니다: {run_id!r}", code="SG-S003")
    stem = run_id.split(".")[0].upper().rstrip(" ")
    if stem in _RESERVED_RUN_IDS or run_id.upper().rstrip(" ") in _RESERVED_RUN_IDS:
        raise StoreError(f"예약된 이름은 run_id로 쓸 수 없습니다: {run_id!r}", code="SG-S003")
    return run_id


def request_fingerprint(method: str, url: str, body: bytes | None) -> str:
    body_hash = hashlib.sha256(body or b"").hexdigest()
    payload = f"{method.upper()}\n{url}\n{body_hash}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _chmod(path: Path, mode: int) -> None:
    """POSIX에서만 권한을 강제한다(Windows는 무시, 실패도 무시)."""
    if os.name != "posix":
        return
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def atomic_write(path: Path, data: bytes) -> None:
    """임시 파일 기록 + fsync + os.replace (Windows PermissionError 6회 백오프 후 StoreError)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".tmp-{path.name}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            view = memoryview(data)
            written = 0
            while written < len(data):
                written += os.write(fd, view[written:])
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as exc:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise StoreError(f"임시 파일 쓰기 실패: {exc}", code="SG-S001") from exc

    last_exc: OSError | None = None
    delay = 0.02
    for attempt in range(6):
        try:
            os.replace(tmp, path)
            _chmod(path, 0o600)
            return
        except PermissionError as exc:
            last_exc = exc
            if attempt < 5:
                time.sleep(delay)
                delay *= 2
        except OSError as exc:
            last_exc = exc
            break
    try:
        tmp.unlink(missing_ok=True)
    except OSError:
        pass
    raise StoreError(f"원자적 파일 교체 실패: {last_exc}", code="SG-S002") from last_exc


class PartialStore:
    """체크포인트 및 부분 결과 저장소."""

    def __init__(self, state_dir: Path | None = None) -> None:
        self.state_dir = state_dir or default_state_dir()
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise StoreError(f"상태 디렉터리를 만들 수 없습니다: {exc}", code="SG-S001") from exc
        _chmod(self.state_dir, 0o700)
        # run_id -> [text_bytes, hashlib sha256 객체] (증분 해시, SG-A4)
        self._text_state: dict[str, list[Any]] = {}

    def run_dir(self, run_id: str) -> Path:
        validate_run_id(run_id)
        return self.state_dir / run_id

    def _ensure_run_dir(self, run_id: str) -> Path:
        rdir = self.run_dir(run_id)
        try:
            rdir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise StoreError(f"run 디렉터리를 만들 수 없습니다: {exc}", code="SG-S001") from exc
        _chmod(rdir, 0o700)
        # 오래된 임시 파일만 정리한다(다른 프로세스가 방금 만든 .tmp-*는 건드리지 않는다).
        now = time.time()
        for p in rdir.glob(".tmp-*"):
            try:
                if now - p.stat().st_mtime > _STALE_TMP_SECONDS:
                    p.unlink()
            except OSError:
                pass
        return rdir

    def ensure_run(
        self,
        run_id: str,
        *,
        url: str,
        fingerprint: str,
        resumed: bool = False,
    ) -> dict[str, Any]:
        """실행 디렉터리를 준비한다.

        - ``resumed=False``에서 이미 존재하는 run_id는 **거부**한다(조용한 append 금지, SG-A5).
        - ``resumed=True``에서 대상이 없으면 **거부**한다(조용한 새 실행 금지, SG-05).
        """
        rdir = self.run_dir(run_id)
        meta_path = rdir / "partial.json"
        if resumed and not meta_path.exists():
            raise StoreError(
                f"재개할 실행을 찾을 수 없습니다: {run_id}",
                code="SG-S004",
                hint="--run-id를 확인하거나, 새 실행이면 --resume을 빼고 새 id로 시작하세요",
            )
        if not resumed and meta_path.exists():
            raise StoreError(
                f"이미 존재하는 run_id입니다: {run_id}",
                code="SG-S006",
                hint="이어서 받으려면 --resume, 새로 받으려면 다른 --run-id를 쓰세요",
            )
        if not meta_path.exists() and any(
            (rdir / name).exists() for name in ("text.part", "events.jsonl")
        ):
            raise StoreError(
                f"partial.json 없이 부분 결과 파일만 남아 있습니다: {run_id}",
                code="SG-S004",
            )
        self._ensure_run_dir(run_id)

        if meta_path.exists():
            meta = self.load_meta(run_id)
            stored_fp = meta.get("fingerprint")
            if not stored_fp:
                raise StoreError("저장된 실행의 fingerprint가 없어 재개할 수 없습니다", code="SG-S005")
            if stored_fp != fingerprint:
                raise StoreError("재개 요청의 fingerprint가 기존 실행과 다릅니다", code="SG-S005")
            meta["attempts"] = int(meta.get("attempts", 0)) + 1
            self.save_meta(run_id, meta)
            return meta

        meta = {
            "schema_version": SCHEMA_VERSION,
            "run_id": run_id,
            "url": mask_url(url),
            "fingerprint": fingerprint,
            "attempts": 1,
            "events": 0,
            "next_index": 0,
            "last_event_id": None,
            "bytes_wire": 0,
            "bytes_decoded": 0,
            "text_bytes": 0,
            "text_sha256": hashlib.sha256(b"").hexdigest(),
            "text_truncated": False,
            "stop_reason": "INIT",
            "complete": False,
        }
        self.save_meta(run_id, meta)
        return meta

    def load_meta(self, run_id: str) -> dict[str, Any]:
        meta_path = self.run_dir(run_id) / "partial.json"
        if not meta_path.exists():
            raise StoreError(f"저장된 실행을 찾을 수 없습니다: {run_id}", code="SG-S004")
        try:
            data = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise StoreError(f"partial.json 손상: {exc}", code="SG-S004") from exc
        if not isinstance(data, dict):
            raise StoreError("partial.json 형식이 올바르지 않습니다", code="SG-S004")
        return data

    def save_meta(self, run_id: str, meta: dict[str, Any]) -> None:
        meta_path = self.run_dir(run_id) / "partial.json"
        payload = json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8")
        atomic_write(meta_path, payload)

    def _text_stats(self, run_id: str) -> list[Any]:
        """[text_bytes, sha256 객체]를 돌려준다. 파일은 run당 최초 1회만 읽는다."""
        cached = self._text_state.get(run_id)
        if cached is None:
            tpath = self.run_dir(run_id) / "text.part"
            try:
                raw = tpath.read_bytes() if tpath.exists() else b""
            except OSError as exc:
                raise StoreError(f"text.part 읽기 실패: {exc}", code="SG-S004") from exc
            cached = [len(raw), hashlib.sha256(raw)]
            self._text_state[run_id] = cached
        return cached

    def append_events(self, run_id: str, events: list[SSEEvent]) -> None:
        if not events:
            return
        epath = self.run_dir(run_id) / "events.jsonl"
        data = "".join(json.dumps(ev.to_dict(), ensure_ascii=False) + "\n" for ev in events).encode("utf-8")
        self._append_bytes(epath, data, label="events.jsonl")

    def append_text(self, run_id: str, chunk: str) -> None:
        if not chunk:
            return
        tpath = self.run_dir(run_id) / "text.part"
        data = chunk.encode("utf-8")
        stats = self._text_stats(run_id)
        self._append_bytes(tpath, data, label="text.part")
        # 증분 해시 갱신 (다음 checkpoint가 파일을 다시 읽지 않도록)
        stats[0] = int(stats[0]) + len(data)
        stats[1].update(data)

    @staticmethod
    def _append_bytes(path: Path, data: bytes, *, label: str) -> None:
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        except OSError as exc:
            raise StoreError(f"{label} 열기 실패: {exc}", code="SG-S001") from exc
        try:
            _chmod(path, 0o600)  # umask 무시 (PLAN L-17)
            view = memoryview(data)
            written = 0
            while written < len(data):
                written += os.write(fd, view[written:])
            os.fsync(fd)
        except OSError as exc:
            raise StoreError(f"{label} 추가 실패: {exc}", code="SG-S001") from exc
        finally:
            try:
                os.close(fd)
            except OSError:
                pass

    def checkpoint(
        self,
        run_id: str,
        *,
        events_count: int,
        next_index: int,
        last_event_id: str | None,
        bytes_wire: int,
        bytes_decoded: int,
        stop_reason: str,
        complete: bool,
    ) -> dict[str, Any]:
        """커밋 경계(M-19): text.part 현재 크기/해시로 메타데이터를 갱신해 원자 교체한다."""
        stats = self._text_stats(run_id)
        text_bytes = int(stats[0])
        text_sha = stats[1].hexdigest()
        meta = self.load_meta(run_id)
        meta.update(
            {
                "events": events_count,
                "next_index": next_index,
                "last_event_id": last_event_id,
                "bytes_wire": bytes_wire,
                "bytes_decoded": bytes_decoded,
                "text_bytes": text_bytes,
                "text_sha256": text_sha,
                "stop_reason": stop_reason,
                "complete": complete,
            }
        )
        self.save_meta(run_id, meta)
        return meta

    def resume_text(self, run_id: str) -> tuple[str, bool]:
        """커밋된 text_bytes 접두만 해시 검증하고 초과분(미커밋 꼬리)은 복구한다."""
        meta = self.load_meta(run_id)
        committed_len = int(meta.get("text_bytes", 0))
        expected_sha = str(meta.get("text_sha256", ""))
        tpath = self.run_dir(run_id) / "text.part"
        if not tpath.exists():
            if committed_len == 0:
                return "", False
            raise StoreError("text.part 파일이 누락되었습니다", code="SG-S004")
        try:
            raw = tpath.read_bytes()
        except OSError as exc:
            raise StoreError(f"text.part 읽기 실패: {exc}", code="SG-S004") from exc
        if len(raw) < committed_len:
            raise StoreError("text.part가 커밋 길이보다 짧습니다(손상)", code="SG-S004")
        prefix = raw[:committed_len]
        if expected_sha and hashlib.sha256(prefix).hexdigest() != expected_sha:
            raise StoreError("text.part 커밋 접두 해시가 일치하지 않습니다(손상)", code="SG-S004")
        try:
            prefix_text = prefix.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise StoreError(f"text.part 접두 UTF-8 손상: {exc}", code="SG-S004") from exc
        tail = raw[committed_len:]
        # 복구 결과는 이후 append의 증분 해시 기준이 되므로 캐시를 다시 세운다.
        self._text_state[run_id] = [len(raw), hashlib.sha256(raw)]
        if tail:
            tail_text = tail.decode("utf-8", errors="replace")
            return prefix_text + tail_text, True
        return prefix_text, False
