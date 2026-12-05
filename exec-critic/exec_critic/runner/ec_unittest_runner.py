#!/usr/bin/env python3
"""Harness-owned unittest runner (PLAN §8.3) — writes a nonce-bound report.

Usage::

  ec_unittest_runner.py --report REPORT [--work DIR]
                        (--nonce-fd N | --nonce-handle N | --nonce-path NONCE)
                        [--path DIR ...] -- <name...>
  ec_unittest_runner.py ... -- discover -s DIR [-p PATTERN] [-t TOP]

The report carries, besides the per-test records, the module resolution table
(``modules``: every module imported from the work tree with its relative path and
SHA-256) so the harness can prove the frozen test imported the frozen module.

The runner never writes bytecode, removes its own directory from ``sys.path``
and puts the working directory first, so a repository ``unittest.py`` cannot
shadow the standard library.
"""

import hashlib
import json
import os
import sys
import time
import unittest

REPORT_SCHEMA = "exec-critic.report/1"
RUNNER_VERSION = "2"
_FIXTURE_FUNCTIONS = ("setUp", "tearDown", "setUpClass", "tearDownClass",
                      "setUpModule", "tearDownModule")


def _read_nonce(argv):
    nonce = None
    source = None
    fd = None
    handle = None
    remaining = []
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--nonce-fd":
            fd = int(argv[index + 1])
            source = "fd"
            index += 2
            continue
        if token == "--nonce-handle":
            handle = int(argv[index + 1])
            source = "handle"
            index += 2
            continue
        if token == "--nonce-path":
            nonce = argv[index + 1]
            source = "path"
            index += 2
            continue
        remaining.append(token)
        index += 1
    if fd is not None:
        try:
            data = os.read(fd, 256)
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
        nonce = data.decode("ascii", "replace").strip()
    elif handle is not None:
        if os.name == "nt":  # pragma: no cover - Windows
            import msvcrt

            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY)
        else:
            fd = handle
        try:
            nonce = os.read(fd, 256).decode("ascii", "replace").strip()
        finally:
            os.close(fd)
    return nonce, source, remaining


def module_table(root):
    """``{module name: {path, sha256}}`` for modules loaded from ``root``."""
    root = os.path.realpath(root)
    table = {}
    for name, module in list(sys.modules.items()):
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


def _relative(path, root):
    try:
        absolute = os.path.abspath(path)
        rel = os.path.relpath(absolute, root)
    except (OSError, ValueError):
        return path
    if rel.startswith(".."):
        return path
    return rel.replace(os.sep, "/")


def _frames(tb, root):
    frames = []
    while tb is not None:
        code = tb.tb_frame.f_code
        filename = code.co_filename
        if filename and not filename.startswith("<"):
            frames.append({
                "file": _relative(filename, root),
                "line": tb.tb_lineno,
                "function": code.co_name,
                "absolute": filename,
            })
        tb = tb.tb_next
    return frames


def _strip_internal(frames, root):
    """Keep frames below the unittest machinery (drop stdlib/runner frames)."""
    kept = []
    root_real = os.path.realpath(root)
    for frame in frames:
        absolute = os.path.realpath(frame.get("absolute", ""))
        if absolute and not absolute.startswith(root_real + os.sep) and absolute != root_real:
            continue
        if os.path.basename(absolute) == "ec_unittest_runner.py":
            continue
        frame = dict(frame)
        frame.pop("absolute", None)
        kept.append(frame)
    return kept


def _iter_tests(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            for nested in _iter_tests(item):
                yield nested
        else:
            yield item


def _is_failed_test(test):
    return type(test).__name__ == "_FailedTest"


class RecordingResult(unittest.TextTestResult):
    def __init__(self, stream, descriptions, verbosity, root):
        super(RecordingResult, self).__init__(stream, descriptions, verbosity)
        self.records = []
        self.root = root
        self._started = {}

    def startTest(self, test):
        super(RecordingResult, self).startTest(test)
        self._started[test.id()] = time.monotonic()

    def _duration(self, test):
        started = self._started.pop(test.id(), None)
        if started is None:
            return 0
        return int((time.monotonic() - started) * 1000)

    def _record(self, test, outcome, err=None, message="", phase="test"):
        module_name = getattr(test, "__module__", None) or type(test).__module__
        module = sys.modules.get(module_name)
        module_file = getattr(module, "__file__", "") if module is not None else ""
        record = {
            "id": test.id(),
            "file": _relative(module_file, self.root) if module_file else "",
            "outcome": outcome,
            "phase": phase,
            "exc_type": None,
            "exc_mro": [],
            "message": message,
            "duration_ms": self._duration(test),
            "frames": [],
            "frame_owner": None,
            "captured_tail": "",
        }
        if err is not None:
            exc_type, exc_value, tb = err
            record["exc_type"] = exc_type.__name__
            record["exc_mro"] = [klass.__name__ for klass in exc_type.__mro__]
            record["message"] = str(exc_value)[:2000]
            record["frames"] = _strip_internal(_frames(tb, self.root), self.root)
            if any(frame.get("function") in _FIXTURE_FUNCTIONS
                   for frame in record["frames"]):
                record["phase"] = "fixture"
        self.records.append(record)

    def addSuccess(self, test):
        super(RecordingResult, self).addSuccess(test)
        self._record(test, "passed")

    def addFailure(self, test, err):
        super(RecordingResult, self).addFailure(test, err)
        self._record(test, "failed", err)

    def addError(self, test, err):
        super(RecordingResult, self).addError(test, err)
        self._record(test, "errored", err)

    def addSkip(self, test, reason):
        super(RecordingResult, self).addSkip(test, reason)
        self._record(test, "skipped", None, message=str(reason))

    def addExpectedFailure(self, test, err):
        super(RecordingResult, self).addExpectedFailure(test, err)
        self._record(test, "xfailed", err)

    def addUnexpectedSuccess(self, test):
        super(RecordingResult, self).addUnexpectedSuccess(test)
        self._record(test, "xpassed")


def _load(targets, loader):
    if targets and targets[0] == "discover":
        start = "."
        pattern = "test*.py"
        top = None
        rest = targets[1:]
        index = 0
        while index < len(rest):
            token = rest[index]
            if token == "-s":
                start = rest[index + 1]
                index += 2
            elif token == "-p":
                pattern = rest[index + 1]
                index += 2
            elif token == "-t":
                top = rest[index + 1]
                index += 2
            else:
                index += 1
        return loader.discover(start, pattern=pattern, top_level_dir=top)
    suite = unittest.TestSuite()
    errors = []
    for name in targets:
        try:
            loaded = loader.loadTestsFromName(name)
        except Exception as exc:  # noqa: BLE001 - collection errors are data
            errors.append({"id": name, "message": "%s: %s" % (type(exc).__name__, exc)})
            continue
        suite.addTests(loaded)
    return suite, errors


def main(argv):
    sys.dont_write_bytecode = True
    report_path = None
    work_root = None
    path_entries = []
    remaining = list(argv)
    cleaned = []
    index = 0
    while index < len(remaining):
        token = remaining[index]
        if token == "--report":
            report_path = remaining[index + 1]
            index += 2
            continue
        if token == "--work":
            work_root = remaining[index + 1]
            index += 2
            continue
        if token == "--path":
            path_entries.append(remaining[index + 1])
            index += 2
            continue
        cleaned.append(token)
        index += 1

    nonce, nonce_source, cleaned = _read_nonce(cleaned)
    if "--" in cleaned:
        split = cleaned.index("--")
        targets = cleaned[split + 1:]
    else:
        targets = cleaned

    root = os.path.abspath(os.getcwd())
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [entry for entry in sys.path
                   if os.path.abspath(entry or ".") != here]
    sys.path.insert(0, root)
    for entry in reversed(path_entries):
        absolute = entry if os.path.isabs(entry) else os.path.join(root, entry)
        if absolute not in sys.path:
            sys.path.insert(0, absolute)

    import unittest as unittest_module  # noqa: F401 - shadowing guard above

    started = time.monotonic()
    loader = unittest.TestLoader()
    collection_errors = []
    try:
        loaded = _load(targets, loader)
    except Exception as exc:  # noqa: BLE001
        loaded = unittest.TestSuite()
        collection_errors.append({"id": targets[0] if targets else "",
                                  "message": "%s: %s" % (type(exc).__name__, exc)})
    if isinstance(loaded, tuple):
        suite, errors = loaded
        collection_errors.extend(errors)
    else:
        suite = loaded

    runnable = unittest.TestSuite()
    for test in _iter_tests(suite):
        if _is_failed_test(test):
            message = str(getattr(test, "_exception", "") or "failed to load")
            collection_errors.append({"id": test.id(), "message": message})
            continue
        runnable.addTest(test)

    stream = open(os.devnull, "w", encoding="utf-8")
    try:
        result = RecordingResult(stream, False, 0, root)
        runnable.run(result)
    finally:
        stream.close()

    records = result.records
    counts = {"collected": len(records) + len(collection_errors),
              "passed": sum(1 for r in records if r["outcome"] == "passed"),
              "failed": sum(1 for r in records if r["outcome"] == "failed"),
              "errors": sum(1 for r in records if r["outcome"] == "errored"),
              "skipped": sum(1 for r in records if r["outcome"] == "skipped"),
              "xfailed": sum(1 for r in records if r["outcome"] == "xfailed"),
              "xpassed": sum(1 for r in records if r["outcome"] == "xpassed"),
              "deselected": 0}
    report = {
        "schema": REPORT_SCHEMA,
        "nonce": nonce,
        "nonce_source": nonce_source,
        "framework": "unittest",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
        "duration_ms": int((time.monotonic() - started) * 1000),
        "exit_code": 0 if (counts["failed"] == 0 and counts["errors"] == 0
                           and not collection_errors) else 1,
        "python": {"version": "%d.%d.%d" % sys.version_info[:3],
                   "implementation": "CPython" if sys.implementation.name == "cpython"
                   else sys.implementation.name,
                   "platform": sys.platform},
        "summary": counts,
        "collection_errors": collection_errors,
        "tests": records,
        "modules": module_table(work_root or root),
        "runner": {"version": RUNNER_VERSION, "errors": [], "truncated": False},
    }
    if report_path:
        directory = os.path.dirname(os.path.abspath(report_path))
        os.makedirs(directory, exist_ok=True)
        tmp = report_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(report, handle, sort_keys=True, ensure_ascii=False)
        os.replace(tmp, report_path)
    if counts["failed"] or counts["errors"] or collection_errors:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
