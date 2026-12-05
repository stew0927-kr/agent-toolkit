"""Harness-owned pytest guard plugin (PLAN §7.5, N3′).

The plugin is the only source of L3 evidence for pytest runs.  It receives the
nonce through an inherited descriptor and writes ``report.json`` at
``pytest_sessionfinish``.  A test process that forges junit and exits with
``os._exit(0)`` never reaches that hook, so the harness sees "no report".

The report also carries the *module resolution table*: every module whose
``__file__`` lives inside the work tree, with its repository-relative path and
SHA-256.  That is the only place where the interpreter's real resolution order
(``sys.path`` precedence, ``__init__`` execution, dynamic imports) is visible,
so the harness can tell "the frozen test ran the frozen module" from "the frozen
test ran a stand-in that happened to have the same name" (PLAN §11.8
``V_TEST_SUBSTITUTED``).

The plugin never writes a report when ``--ec-report`` is absent, which is how
the ``--collect-only`` helper run avoids overwriting the real report.
"""

import hashlib
import json
import os
import re
import time

REPORT_SCHEMA = "exec-critic.report/1"
GUARD_VERSION = "2"

_LOCATION = re.compile(r"^(?P<file>[^\s:][^:]*\.py):(?P<line>\d+):")
_STATE = {}


def _config():
    return _STATE.get("config")


def pytest_addoption(parser):
    group = parser.getgroup("exec-critic")
    group.addoption("--ec-report", action="store", default=None,
                    help="exec-critic guard report path")
    group.addoption("--ec-work", action="store", default=None,
                    help="work tree root used to build the module resolution table")
    group.addoption("--ec-nonce-fd", action="store", default=None,
                    help="inherited descriptor carrying the run nonce")
    group.addoption("--ec-nonce-handle", action="store", default=None,
                    help="inherited handle carrying the run nonce (Windows)")
    group.addoption("--ec-nonce-path", action="store", default=None,
                    help="fallback: nonce passed in argv")


def _read_nonce(config):
    fd = config.getoption("--ec-nonce-fd")
    handle = config.getoption("--ec-nonce-handle")
    if fd:
        try:
            data = os.read(int(fd), 256)
        finally:
            try:
                os.close(int(fd))
            except OSError:
                pass
        return data.decode("ascii", "replace").strip(), "fd"
    if handle:
        if os.name == "nt":  # pragma: no cover - Windows
            import msvcrt

            descriptor = msvcrt.open_osfhandle(int(handle), os.O_RDONLY)
        else:
            # POSIX: the inherited handle is a plain descriptor number.  This is
            # what lets the handle path be exercised on a non-Windows CI host.
            descriptor = int(handle)
        try:
            data = os.read(descriptor, 256)
        finally:
            try:
                os.close(descriptor)
            except OSError:
                pass
        return data.decode("ascii", "replace").strip(), "handle"
    supplied = config.getoption("--ec-nonce-path")
    if supplied:
        return supplied, "path"
    return None, None


def _work_root(config):
    explicit = config.getoption("--ec-work")
    if explicit:
        return os.path.realpath(explicit)
    try:
        return os.path.realpath(str(config.rootdir))
    except (AttributeError, TypeError, ValueError):
        return os.path.realpath(os.getcwd())


def module_table(root):
    """``{module name: {path, sha256}}`` for modules loaded from ``root`` (§11.8)."""
    root = os.path.realpath(root)
    table = {}
    for name, module in list(sys_modules().items()):
        filename = getattr(module, "__file__", None)
        if not filename:
            continue
        try:
            absolute = os.path.realpath(filename)
        except (OSError, ValueError):
            continue
        if absolute != root and not absolute.startswith(root + os.sep):
            continue
        rel = os.path.relpath(absolute, root).replace(os.sep, "/")
        if rel.startswith(".."):
            continue
        try:
            with open(absolute, "rb") as handle:
                digest = hashlib.sha256(handle.read()).hexdigest()
        except OSError:
            digest = None
        table[name] = {"path": rel, "sha256": digest}
    return table


def sys_modules():
    import sys

    return sys.modules


def pytest_configure(config):
    config._ec_tests = {}
    config._ec_collection_errors = []
    config._ec_started = time.time()
    config._ec_nonce = None
    config._ec_nonce_source = None
    _STATE["config"] = config


def pytest_sessionstart(session):
    config = session.config
    nonce, source = _read_nonce(config)
    config._ec_nonce = nonce
    config._ec_nonce_source = source


def _frames_from_excinfo(excinfo, root):
    frames = []
    tb = getattr(excinfo, "tb", None)
    while tb is not None:
        code = tb.tb_frame.f_code
        filename = code.co_filename
        if filename and not filename.startswith("<"):
            frames.append(_frame(filename, tb.tb_lineno, code.co_name, root))
        tb = tb.tb_next
    return frames


def _frame(filename, line, function, root):
    absolute = os.path.abspath(filename)
    try:
        rel = os.path.relpath(absolute, root).replace(os.sep, "/")
    except ValueError:
        rel = filename
    return {"file": rel, "line": int(line), "function": function, "absolute": absolute}


def _frames_from_text(text, root):
    frames = []
    for line in (text or "").splitlines():
        match = _LOCATION.match(line.strip())
        if match:
            frames.append(_frame(match.group("file"), match.group("line"), "", root))
    return frames


def pytest_runtest_logreport(report):
    config = _config()
    if config is None:
        return
    store = config._ec_tests
    nodeid = report.nodeid
    entry = store.setdefault(nodeid, {
        "id": nodeid,
        "file": nodeid.split("::")[0],
        "outcome": "passed",
        "phase": "call",
        "exc_type": None,
        "exc_mro": [],
        "message": "",
        "duration_ms": 0,
        "frames": [],
        "frame_owner": None,
        "captured_tail": "",
    })
    entry["duration_ms"] += int(getattr(report, "duration", 0) * 1000)
    phase = report.when
    if report.failed:
        entry["outcome"] = "errored" if phase == "setup" else "failed"
        entry["phase"] = phase
        excinfo = getattr(report, "excinfo", None)
        if excinfo is not None:
            entry["exc_type"] = excinfo.type.__name__
            entry["exc_mro"] = [klass.__name__ for klass in excinfo.type.__mro__]
            entry["message"] = str(excinfo.value)[:2000]
            entry["frames"] = _frames_from_excinfo(excinfo, str(config.rootdir))
        else:
            longrepr = getattr(report, "longrepr", None)
            crash = getattr(longrepr, "reprcrash", None)
            if crash is not None:
                entry["message"] = str(getattr(crash, "message", ""))[:2000]
            text = getattr(report, "longreprtext", "") or ""
            if not entry["message"]:
                entry["message"] = text[-2000:]
            else:
                entry["message"] = (entry["message"] + "\n" + text)[-2000:]
            entry["frames"] = _frames_from_text(text, str(config.rootdir))
    elif report.skipped:
        wasxfail = getattr(report, "wasxfail", None)
        if wasxfail is not None:
            if entry["outcome"] not in ("failed", "errored"):
                entry["outcome"] = "xfailed"
        else:
            if entry["outcome"] not in ("failed", "errored"):
                entry["outcome"] = "skipped"
        entry["message"] = str(getattr(report, "longrepr", ""))[:500]
    elif report.passed and getattr(report, "wasxfail", None) is not None:
        entry["outcome"] = "xpassed"


def pytest_collectreport(report):
    config = _config()
    if config is None:
        return
    if report.failed:
        text = getattr(report, "longreprtext", "") or str(getattr(report, "longrepr", ""))
        config._ec_collection_errors.append({
            "id": report.nodeid,
            "message": (text or "")[-2000:],
        })


def _write_report(config, exitstatus):
    path = config.getoption("--ec-report")
    if not path:
        return
    tests = list(config._ec_tests.values())
    counts = {
        "collected": len(tests) + len(config._ec_collection_errors),
        "passed": sum(1 for t in tests if t["outcome"] == "passed"),
        "failed": sum(1 for t in tests if t["outcome"] == "failed"),
        "errors": sum(1 for t in tests if t["outcome"] == "errored"),
        "skipped": sum(1 for t in tests if t["outcome"] == "skipped"),
        "xfailed": sum(1 for t in tests if t["outcome"] == "xfailed"),
        "xpassed": sum(1 for t in tests if t["outcome"] == "xpassed"),
        "deselected": 0,
    }
    payload = {
        "schema": REPORT_SCHEMA,
        "nonce": config._ec_nonce,
        "nonce_source": config._ec_nonce_source,
        "framework": "pytest",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(config._ec_started)),
        "duration_ms": int((time.time() - config._ec_started) * 1000),
        "exit_code": int(exitstatus),
        "python": {
            "version": "%d.%d.%d" % (os.sys.version_info[0], os.sys.version_info[1],
                                     os.sys.version_info[2]),
            "implementation": "CPython" if os.sys.implementation.name == "cpython"
            else os.sys.implementation.name,
            "platform": os.sys.platform,
        },
        "summary": counts,
        "collection_errors": list(config._ec_collection_errors),
        "tests": tests,
        "modules": module_table(_work_root(config)),
        "runner": {"version": GUARD_VERSION, "errors": [], "truncated": False},
    }
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, sort_keys=True, ensure_ascii=False)
    os.replace(tmp, path)


def pytest_sessionfinish(session, exitstatus):
    _write_report(session.config, exitstatus)
