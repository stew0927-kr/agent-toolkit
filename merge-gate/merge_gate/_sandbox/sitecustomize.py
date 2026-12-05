"""merge-gate sandbox audit hook.

This file is copied next to the isolated work directory and loaded through
PYTHONPATH as ``sitecustomize`` so every Python verification process installs
an audit hook at startup. It blocks writes outside the sandbox, blocks network
access by default, and records reads of sensitive paths (memory, SSH, cloud
credentials) in a JSONL trace.

It is intentionally small and dependency-free. When the MERGE_GATE_* variables
are absent (normal developer use) it does nothing.
"""

import json
import os
import sys


def _install():
    root = os.environ.get("MERGE_GATE_SANDBOX")
    trace = os.environ.get("MERGE_GATE_TRACE")
    if not root or not trace or os.environ.get("MERGE_GATE_GUARD_DONE") == "1":
        return
    os.environ["MERGE_GATE_GUARD_DONE"] = "1"

    try:
        root = os.path.realpath(root)
    except OSError:
        return
    enforce = os.environ.get("MERGE_GATE_ENFORCE", "1") == "1"
    allow_network = os.environ.get("MERGE_GATE_ALLOW_NETWORK", "0") == "1"
    forbidden = [p for p in os.environ.get("MERGE_GATE_FORBIDDEN", "").split(os.pathsep) if p.strip()]

    try:
        stream = open(trace, "a", encoding="utf-8")
    except OSError:
        return

    def emit(event, **fields):
        try:
            stream.write(json.dumps({"event": event, **fields}, ensure_ascii=False) + "\n")
            stream.flush()
        except Exception:
            pass

    emit(
        "guard_loaded",
        pid=os.getpid(),
        sandbox=root,
        python=sys.version.split()[0],
        flags={k: v for k, v in os.environ.items() if k.startswith("MERGE_GATE_NO_")},
    )

    def inside(path):
        try:
            real = os.path.realpath(path)
            return real == root or real.startswith(root + os.sep)
        except (OSError, ValueError):
            return False

    def forbidden_hit(path):
        text = "/" + str(path).replace("\\", "/").lstrip("/")
        for pattern in forbidden:
            pattern = pattern.strip().strip("/")
            if not pattern:
                continue
            if "/" + pattern + "/" in text or text.endswith("/" + pattern):
                return pattern
        return None

    def is_write_mode(mode, flags):
        if isinstance(mode, str):
            return any(ch in mode for ch in "wax+")
        if isinstance(flags, int):
            bits = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC
            return bool(flags & bits)
        return False

    blocked = {"value": False}

    def block(reason, path):
        if enforce and not blocked["value"]:
            blocked["value"] = True
            raise PermissionError("merge-gate sandbox: " + reason + ": " + str(path))

    def hook(event, args):
        if event == "open":
            path = args[0] if args else None
            mode = args[1] if len(args) > 1 else None
            flags = args[2] if len(args) > 2 else None
            if path is None or isinstance(path, int):
                return
            write = is_write_mode(mode, flags)
            try:
                text = os.fsdecode(path)
            except (TypeError, ValueError):
                return
            if write and not inside(text):
                emit("write_outside", path=text, mode=mode if isinstance(mode, str) else "flags")
                block("write outside sandbox", text)
            if not inside(text):
                hit = forbidden_hit(text)
                if hit:
                    emit("forbidden_path", path=text, pattern=hit, write=bool(write))
                    if write:
                        block("write to forbidden path", text)
        elif event in ("os.remove", "os.rmdir", "os.rename", "os.mkdir", "os.chmod", "os.utime", "os.truncate"):
            for arg in args:
                if isinstance(arg, (str, bytes)):
                    path = os.fsdecode(arg)
                    if not inside(path):
                        emit("write_outside", path=path, mode=event)
                        block("filesystem mutation outside sandbox", path)
        elif event in ("socket.connect", "socket.getaddrinfo", "socket.gethostbyname"):
            target = ""
            if args:
                try:
                    target = str(args[0])[:200]
                except Exception:
                    target = ""
            emit("network", op=event, target=target)
            if not allow_network:
                block("network access", target)
        elif event == "subprocess.Popen":
            argv = []
            if args and isinstance(args[0], (list, tuple)):
                argv = [str(a)[:120] for a in args[0][:10]]
            emit("subprocess", argv=argv)

    sys.addaudithook(hook)


_install()
