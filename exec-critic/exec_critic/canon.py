"""Canonical JSON, SHA-256 helpers and atomic file writes.

PLAN v2.1 §6.6: one hash recipe only.  Volatile fields (``created_at``,
``tool.version``, ``run_id``, ``duration_ms``, ``started_at``) never enter the
hash, so freezing twice is idempotent.
"""

import hashlib
import io
import json
import os
import tempfile
import time

VOLATILE_KEYS = frozenset({"created_at", "duration_ms", "started_at", "run_id",
                          "junit_sha256", "report_sha256", "ledger_head", "anchor_head"})

MAX_DOCUMENT_BYTES = 1024 * 1024
MAX_DOCUMENT_DEPTH = 32


def canonical_json(obj):
    """Return the canonical UTF-8 bytes of ``obj`` (sorted keys, no spaces)."""
    return json.dumps(
        obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def sha256_hex(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def sha256_tag(data):
    return "sha256:" + sha256_hex(data)


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def file_sha256_tag(path):
    return "sha256:" + file_sha256(path)


def strip_volatile(obj):
    """Deep copy of ``obj`` without the fields that must not affect the hash."""
    if isinstance(obj, dict):
        out = {}
        for key, value in obj.items():
            if key in VOLATILE_KEYS:
                continue
            if key == "tool" and isinstance(value, dict):
                tool = {k: v for k, v in value.items() if k != "version"}
                out[key] = strip_volatile(tool)
                continue
            out[key] = strip_volatile(value)
        return out
    if isinstance(obj, list):
        return [strip_volatile(item) for item in obj]
    return obj


def bundle_sha256(manifest):
    """``sha256:`` tag of a frozen manifest, excluding volatile fields."""
    body = strip_volatile(manifest)
    body.pop("bundle_sha256", None)
    return sha256_tag(canonical_json(body))


def document_depth(obj):
    """Nesting depth of a parsed JSON document (iterative: deep input must not
    raise ``RecursionError`` before the depth limit can reject it)."""
    depth = 0
    stack = [(obj, 1)]
    while stack:
        node, level = stack.pop()
        if isinstance(node, dict) and node:
            for value in node.values():
                stack.append((value, level + 1))
            continue
        if isinstance(node, list) and node:
            for item in node:
                stack.append((item, level + 1))
            continue
        if level > depth:
            depth = level
    return depth


def check_document(raw, what="document"):
    """Validate size/depth of a JSON document before trusting it.

    Returns the parsed object.  Raises ``ValueError`` on violation; callers map
    that to ``E_SCHEMA``.
    """
    if isinstance(raw, bytes):
        if len(raw) > MAX_DOCUMENT_BYTES:
            raise ValueError("%s exceeds 1MiB" % what)
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("%s is not UTF-8: %s" % (what, exc))
    else:
        text = raw
        if len(text.encode("utf-8")) > MAX_DOCUMENT_BYTES:
            raise ValueError("%s exceeds 1MiB" % what)
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("%s is not JSON: %s" % (what, exc))
    except RecursionError as exc:  # pragma: no cover - 구현별 안전망
        raise ValueError("%s is nested too deeply to parse: %s" % (what, exc))
    except ValueError as exc:
        # 4300자리 초과 정수 리터럴 등: 파서가 아니라 리터럴 해석에서 나는 오류.
        raise ValueError("%s has an unparsable literal: %s" % (what, exc))
    if document_depth(obj) > MAX_DOCUMENT_DEPTH:
        raise ValueError("%s is deeper than %d" % (what, MAX_DOCUMENT_DEPTH))
    return obj


def replace_with_retry(source, target, attempts=5, delay=0.05):
    """``os.replace`` with a bounded retry for Windows sharing violations.

    A virus scanner, editor or another harness process can hold the destination
    open on Windows; ``os.replace`` then raises ``PermissionError`` for a
    moment. About 0.2 s of retries covers it while a real permission problem
    still fails (audit X-04).
    """
    last = None
    for index in range(int(attempts)):
        try:
            os.replace(source, target)
            return
        except PermissionError as exc:  # pragma: no cover - Windows only
            last = exc
            time.sleep(delay * (index + 1))
    if last is not None:
        raise last


def atomic_write_bytes(path, data, mode=None):
    """Write ``data`` to ``path`` atomically (tmp file in the same directory)."""
    directory = os.path.dirname(os.path.abspath(path))
    if directory:
        os.makedirs(directory, exist_ok=True)
    handle, tmp = tempfile.mkstemp(prefix=".ec-tmp-", dir=directory or ".")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        replace_with_retry(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_json(path, obj, mode=None):
    atomic_write_bytes(path, canonical_json(obj) + b"\n", mode=mode)


def read_json(path, what="document"):
    with open(path, "rb") as handle:
        return check_document(handle.read(), what=what)


class BytesBuffer(io.BytesIO):
    """Small named helper so call sites read clearly."""
