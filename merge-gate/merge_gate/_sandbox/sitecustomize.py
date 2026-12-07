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
import shlex
import sys
import threading

#: Per-process install guard. Deliberately *not* an environment variable: a
#: variable is inherited by child processes, which would let a verification
#: script opt its children out of the audit hook simply by spawning Python.
_INSTALLED = False

_PYTHON_NAMES = {"py", "py.exe"}


def _looks_like_python(program):
    # \"/\" normalization keeps this working when a Windows path is inspected
    # on another platform (tests) or the other way round.
    base = os.path.basename(str(program).replace("\\", "/")).lower()
    return base.startswith("python") or base in _PYTHON_NAMES


def _audit_argv(args):
    """Return the command tokens carried by a ``subprocess.Popen`` audit event.

    POSIX raises the event with the list the caller passed, but Windows
    flattens a list into one command-line string (``list2cmdline``) *before*
    raising it, with ``executable`` left as ``None`` for ``shell=False``. An
    earlier version only looked at ``args[1]`` when it was a list and fell back
    to ``args[0]`` otherwise, so on Windows it saw no program at all and no
    non-Python child was ever reported (no ``ISO_GUARD_SCOPE`` note).
    """
    if len(args) < 2:
        return []
    raw = args[1]
    if isinstance(raw, (list, tuple)):
        return [str(item)[:120] for item in list(raw)[:10]]
    if isinstance(raw, bytes):
        raw = os.fsdecode(raw)
    if isinstance(raw, str):
        try:
            tokens = shlex.split(raw, posix=False)
        except ValueError:
            tokens = raw.split()
        return [token.strip('"')[:120] for token in tokens[:10]]
    return []


def _install():
    global _INSTALLED
    root = os.environ.get("MERGE_GATE_SANDBOX")
    trace = os.environ.get("MERGE_GATE_TRACE")
    if not root or not trace or _INSTALLED:
        return
    _INSTALLED = True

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

    # One gap line per reason is enough for the report; a test suite that runs
    # git a thousand times should not produce a thousand identical findings.
    gaps_emitted = set()

    def emit_gap(reason, detail="", *, blocking=False):
        key = (reason, str(detail)[:80])
        if key in gaps_emitted:
            return
        if len(gaps_emitted) >= 50 and not blocking:
            return
        if len(gaps_emitted) == 50 and blocking:
            gaps_emitted.add(("__budget__", "exhausted"))
        gaps_emitted.add(key)
        emit("guard_gap", reason=reason, detail=detail, blocking=bool(blocking))

    emit(
        "guard_loaded",
        pid=os.getpid(),
        ppid=os.getppid(),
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

    #: Re-entrancy guard for *one* hook invocation. It is released as soon as
    #: the exception leaves the hook, so a second violation is blocked again.
    #: (An older version kept a permanent "already blocked" flag, so a test
    #: could catch the first PermissionError and write freely afterwards.)
    local = threading.local()

    def block(reason, path):
        if not enforce:
            return
        if getattr(local, "inside", False):
            # Recording the violation itself must never recurse.
            return
        local.inside = True
        try:
            raise PermissionError("merge-gate sandbox: " + reason + ": " + str(path))
        finally:
            local.inside = False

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
        elif event == "os.system":
            # A shell string cannot be audited at all: the in-process hook
            # would never see what it writes. This is the deliberate bypass
            # the audit demonstrated, so it is refused (and the layer drops).
            emit_gap("os.system", str(args[0])[:200] if args else "", blocking=True)
            block("os.system is not auditable", args[0] if args else "")
        elif event.startswith(("os.exec", "os.posix_spawn", "os.spawn")):
            target = str(args[0])[:200] if args else ""
            emit_gap(event, target, blocking=True)
            block(f"{event} is not auditable", target)
        elif event.startswith("ctypes."):
            emit_gap("ctypes", event, blocking=True)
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
            argv = _audit_argv(args)
            emit("subprocess", argv=argv)
            program = os.path.basename(argv[0]) if argv else ""
            if program and not _looks_like_python(program):
                # Ordinary tools (git, echo, …) run outside the hook. They are
                # reported, but they are not a deliberate in-process bypass;
                # the README states that L4 only covers Python children.
                emit_gap("non-python child process", program, blocking=False)
            elif program and _looks_like_python(program):
                for tok in argv[1:]:
                    if tok == "--":
                        break
                    if tok.startswith("-") and not tok.startswith("--") and any(c in tok[1:] for c in ("E", "I", "S")):
                        emit_gap("python isolated child (-E/-I/-S)", " ".join(argv[:6]), blocking=True)
                        break

    sys.addaudithook(hook)


_install()
