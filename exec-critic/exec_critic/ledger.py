"""Round ledger, head file, anchor chain, lock and attempt tokens (§13)."""

import hashlib
import hmac
import json
import os
import socket
import time

from . import canon
from .errors import ECError

LEDGER_SCHEMA = "exec-critic.ledger/1"
ANCHOR_SCHEMA = "exec-critic.anchor/1"
TOKEN_SCHEMA = "exec-critic.token/1"
LOCK_STALE_SECONDS = 600
LOCK_RETRY_SECONDS = 5.0
# verify holds the lock across an isolated test run, so it waits for the holder
# instead of failing with E_LOCKED after five seconds (§13.4).
LONG_LOCK_SECONDS = 60.0
LOCK_RETRY_INTERVAL = 0.05
MAX_RUNS_PER_ATTEMPT = 50
GENESIS = "sha256:" + "0" * 64


def repo_key(repo):
    real = os.path.realpath(repo).casefold()
    return canon.sha256_hex(real.encode("utf-8"))[:16]


def default_state_dir(repo):
    override = os.environ.get("EXEC_CRITIC_STATE_DIR")
    if override:
        return os.path.abspath(override)
    if os.name == "nt":  # pragma: no cover - Windows
        base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"),
                                                             "AppData", "Local")
        return os.path.join(base, "exec-critic", "state", repo_key(repo))
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"),
                                                            ".local", "state")
    return os.path.join(base, "exec-critic", repo_key(repo))


def ensure_state(state_dir):
    for sub in ("objects", "bundles", "runs", "tokens"):
        os.makedirs(os.path.join(state_dir, sub), exist_ok=True)
    return state_dir


class StateLock(object):
    def __init__(self, state_dir, timeout=LOCK_RETRY_SECONDS):
        self.path = os.path.join(state_dir, "lock")
        self.timeout = timeout
        self.acquired = False
        self.warnings = []

    def __enter__(self):
        ensure_state(os.path.dirname(self.path) or ".")
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                payload = json.dumps({"pid": os.getpid(), "host": socket.gethostname(),
                                      "ts": int(time.time())}).encode("utf-8")
                os.write(fd, payload)
                os.close(fd)
                self.acquired = True
                return self
            except FileExistsError:
                if self._reclaim_stale():
                    continue
                if time.monotonic() >= deadline:
                    raise ECError("E_LOCKED", "state lock is held: %s" % self.path)
                time.sleep(LOCK_RETRY_INTERVAL)
            except OSError as exc:
                raise ECError("E_LOCKED", "cannot take state lock: %s" % exc)

    def _reclaim_stale(self):
        try:
            age = time.time() - os.path.getmtime(self.path)
        except OSError:
            return True
        if age <= LOCK_STALE_SECONDS:
            return False
        try:
            os.unlink(self.path)
        except OSError:
            return False
        self.warnings.append("W_STALE_LOCK")
        return True

    def __exit__(self, exc_type, exc, tb):
        if self.acquired:
            try:
                os.unlink(self.path)
            except OSError:
                pass
        return False


class Ledger(object):
    def __init__(self, state_dir):
        self.state_dir = ensure_state(os.path.abspath(state_dir))
        self.ledger_path = os.path.join(self.state_dir, "ledger.jsonl")
        self.head_path = os.path.join(self.state_dir, "head.json")
        self.anchor_path = os.path.join(self.state_dir, "anchor.jsonl")
        self.key_path = os.path.join(self.state_dir, "key")
        self.attempts_path = os.path.join(self.state_dir, "attempts.json")

    # -- key / signing ----------------------------------------------------
    def key(self):
        if not os.path.exists(self.key_path):
            data = os.urandom(32)
            fd = os.open(self.key_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            try:
                os.write(fd, data)
            finally:
                os.close(fd)
        with open(self.key_path, "rb") as handle:
            return handle.read()

    def sign(self, payload):
        body = canon.canonical_json(payload)
        return hmac.new(self.key(), body, hashlib.sha256).hexdigest()

    def check_signature(self, payload, signature):
        expected = self.sign(payload)
        return hmac.compare_digest(expected, str(signature or ""))

    # -- ledger -----------------------------------------------------------
    def entries(self):
        if not os.path.exists(self.ledger_path):
            return []
        out = []
        with open(self.ledger_path, "rb") as handle:
            for raw in handle:
                if not raw.strip():
                    continue
                try:
                    entry = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    raise ECError("E_LEDGER_TAMPERED", "ledger line is not JSON")
                if not isinstance(entry, dict) or "entry_sha256" not in entry:
                    raise ECError("E_LEDGER_TAMPERED", "ledger line lacks entry_sha256")
                out.append(entry)
        return out

    def head(self):
        if not os.path.exists(self.head_path):
            return None
        try:
            with open(self.head_path, "rb") as handle:
                value = canon.check_document(handle.read(), what="head")
        except ValueError as exc:
            raise ECError("E_LEDGER_TAMPERED", str(exc))
        if not isinstance(value, dict) or "seq" not in value:
            raise ECError("E_LEDGER_TAMPERED", "head.json is malformed")
        return value

    def append(self, kind, attempt_id="", issue_id="", outcome="", code="", round_number=0,
               max_rounds=5, bundle_sha256="", patch_sha256="", junit_sha256="", **extra):
        entries = self.entries()
        seq = len(entries) + 1
        prev = entries[-1]["entry_sha256"] if entries else GENESIS
        entry = {
            "schema": LEDGER_SCHEMA,
            "seq": seq,
            "ts": int(time.time()),
            "attempt_id": attempt_id,
            "issue_id": issue_id,
            "kind": kind,
            "outcome": outcome,
            "code": code,
            "round": round_number,
            "max_rounds": max_rounds,
            "bundle_sha256": bundle_sha256,
            "patch_sha256": patch_sha256,
            "junit_sha256": junit_sha256,
            "prev": prev,
        }
        entry.update(extra)
        entry["entry_sha256"] = canon.sha256_tag(canon.canonical_json(entry))
        line = canon.canonical_json(entry) + b"\n"
        fd = os.open(self.ledger_path, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
        canon.atomic_write_json(self.head_path,
                                {"seq": seq, "entry_sha256": entry["entry_sha256"]})
        return entry

    def anchor_entries(self):
        if not os.path.exists(self.anchor_path):
            return []
        out = []
        with open(self.anchor_path, "rb") as handle:
            for raw in handle:
                if not raw.strip():
                    continue
                try:
                    out.append(json.loads(raw.decode("utf-8")))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    raise ECError("E_ANCHOR_MISMATCH", "anchor line is not JSON")
        return out

    def anchor_append(self, attempt_id, seq, bundle_sha256, entry_sha256):
        anchors = self.anchor_entries()
        prev = anchors[-1]["anchor_sha256"] if anchors else GENESIS
        payload = {
            "schema": ANCHOR_SCHEMA,
            "ts": int(time.time()),
            "attempt_id": attempt_id,
            "seq": seq,
            "bundle_sha256": bundle_sha256,
            "entry_sha256": entry_sha256,
            "prev": prev,
        }
        payload["anchor_sha256"] = canon.sha256_tag(canon.canonical_json(payload))
        line = canon.canonical_json(payload) + b"\n"
        fd = os.open(self.anchor_path, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
        return payload

    # -- integrity --------------------------------------------------------
    def verify(self, attempt_id=None, bundle_sha256=None):
        entries = self.entries()
        previous = GENESIS
        for index, entry in enumerate(entries, start=1):
            if entry.get("seq") != index:
                raise ECError("E_LEDGER_TAMPERED", "ledger seq gap at %d" % index)
            if entry.get("prev") != previous:
                raise ECError("E_LEDGER_TAMPERED", "ledger prev mismatch at %d" % index)
            body = {k: v for k, v in entry.items() if k != "entry_sha256"}
            expected = canon.sha256_tag(canon.canonical_json(body))
            if entry.get("entry_sha256") != expected:
                raise ECError("E_LEDGER_TAMPERED", "ledger hash mismatch at %d" % index)
            previous = entry["entry_sha256"]
        head = self.head()
        if head is not None:
            if int(head.get("seq", 0)) > len(entries):
                raise ECError("E_LEDGER_TRUNCATED",
                              "head seq %s > %d entries" % (head.get("seq"), len(entries)))
            if entries and head.get("entry_sha256") != entries[-1]["entry_sha256"]:
                raise ECError("E_LEDGER_TAMPERED", "head does not match tail")
        anchors = self.anchor_entries()
        anchor_prev = GENESIS
        for anchor in anchors:
            if anchor.get("prev") != anchor_prev:
                raise ECError("E_ANCHOR_MISMATCH", "anchor chain broken")
            body = {k: v for k, v in anchor.items() if k != "anchor_sha256"}
            if anchor.get("anchor_sha256") != canon.sha256_tag(canon.canonical_json(body)):
                raise ECError("E_ANCHOR_MISMATCH", "anchor hash mismatch")
            seq = int(anchor.get("seq", 0))
            if seq > len(entries):
                raise ECError("E_LEDGER_TRUNCATED", "anchor points past ledger tail")
            if seq >= 1 and entries[seq - 1].get("entry_sha256") != anchor.get("entry_sha256"):
                raise ECError("E_ANCHOR_MISMATCH", "anchor entry hash mismatch at %d" % seq)
            anchor_prev = anchor["anchor_sha256"]
        if bundle_sha256:
            relevant = [a for a in anchors if a.get("attempt_id") == attempt_id]
            if relevant and relevant[-1].get("bundle_sha256") != bundle_sha256:
                raise ECError("E_ANCHOR_MISMATCH", "anchor bundle hash mismatch")
        return {"entries": len(entries), "head_seq": int((head or {}).get("seq", 0)),
                "anchor_seq": int(anchors[-1]["seq"]) if anchors else 0,
                "anchors": len(anchors)}

    # -- queries ----------------------------------------------------------
    def attempt_entries(self, attempt_id, kind=None):
        return [entry for entry in self.entries()
                if entry.get("attempt_id") == attempt_id
                and (kind is None or entry.get("kind") == kind)]

    def run_verdicts(self, attempt_id):
        """``runs/<run_id>/verdict.json`` entries that belong to ``attempt_id``."""
        out = []
        runs_dir = os.path.join(self.state_dir, "runs")
        if not os.path.isdir(runs_dir):
            return out
        for name in sorted(os.listdir(runs_dir)):
            verdict_path = os.path.join(runs_dir, name, "verdict.json")
            if not os.path.exists(verdict_path):
                continue
            try:
                verdict = canon.read_json(verdict_path, what="verdict")
            except (OSError, ValueError):
                continue
            if not isinstance(verdict, dict) or verdict.get("attempt_id") != attempt_id:
                continue
            if verdict.get("schema") != "exec-critic.verify/1":
                # ``runs/`` also holds qualification verdicts; only verify rounds
                # are comparable with ledger verify entries (§13.2).
                continue
            out.append(verdict)
        return out

    def cross_check(self, attempt_id):
        """§13.2 — more run verdicts than ledger verify entries means a rollback."""
        entries = self.attempt_entries(attempt_id, "verify")
        verdicts = self.run_verdicts(attempt_id)
        if len(verdicts) > len(entries):
            raise ECError("E_LEDGER_TRUNCATED",
                          "runs holds %d verdict(s) but the ledger holds %d verify "
                          "entr(ies)" % (len(verdicts), len(entries)))
        return {"ledger_verifies": len(entries), "run_verdicts": len(verdicts)}

    def max_round(self, attempt_id):
        """Highest round seen in the ledger and in the runs directory (§13.2)."""
        entries = self.attempt_entries(attempt_id, "verify")
        highest = len(entries)
        for entry in entries:
            highest = max(highest, int(entry.get("round") or 0))
        verdicts = self.run_verdicts(attempt_id)
        highest = max(highest, len(verdicts))
        for verdict in verdicts:
            highest = max(highest, int(verdict.get("round") or 0))
        return highest

    def next_round(self, attempt_id):
        return self.max_round(attempt_id) + 1

    def last_verdict(self, attempt_id):
        for entry in reversed(self.attempt_entries(attempt_id, "verify")):
            return entry
        return None

    # -- attempts / tokens ------------------------------------------------
    def attempts(self):
        if not os.path.exists(self.attempts_path):
            return {}
        try:
            with open(self.attempts_path, "rb") as handle:
                return canon.check_document(handle.read(), what="attempts") or {}
        except ValueError as exc:
            raise ECError("E_LEDGER_TAMPERED", str(exc))

    def record_attempt(self, issue_id, attempt_id, max_rounds):
        attempts = self.attempts()
        attempts.setdefault(issue_id, []).append({"attempt_id": attempt_id,
                                                  "max_rounds": max_rounds,
                                                  "ts": int(time.time())})
        canon.atomic_write_json(self.attempts_path, attempts)

    def issue_token(self, issue_id, attempt_id, max_rounds=5, expires_days=7, approve_new=False):
        attempts = self.attempts()
        existing = [item for item in attempts.get(issue_id, [])
                    if item.get("attempt_id") == attempt_id]
        if existing and not approve_new:
            raise ECError("E_ATTEMPT_REQUIRES_TOKEN",
                          "attempt already issued; use --approve-new")
        now = int(time.time())
        payload = {
            "schema": TOKEN_SCHEMA,
            "issue_id": issue_id,
            "attempt_id": attempt_id,
            "max_rounds": int(max_rounds),
            "ts": now,
            "expires": now + int(expires_days) * 86400,
        }
        token = dict(payload)
        token["hmac"] = self.sign(payload)
        self.record_attempt(issue_id, attempt_id, max_rounds)
        self.append(kind="issue", attempt_id=attempt_id, issue_id=issue_id,
                    outcome="ISSUED", code="", round_number=0, max_rounds=max_rounds)
        return token

    def check_token(self, token_path, issue_id, attempt_id):
        if not token_path:
            raise ECError("E_ATTEMPT_REQUIRES_TOKEN", "freeze requires --token")
        try:
            with open(token_path, "rb") as handle:
                token = canon.check_document(handle.read(), what="token")
        except (OSError, ValueError) as exc:
            raise ECError("E_TOKEN_INVALID", "cannot read token: %s" % exc)
        if token.get("schema") != TOKEN_SCHEMA:
            raise ECError("E_TOKEN_INVALID", "bad token schema")
        signature = token.pop("hmac", None)
        if not self.check_signature(token, signature):
            raise ECError("E_TOKEN_INVALID", "token signature mismatch")
        if token.get("issue_id") != issue_id or token.get("attempt_id") != attempt_id:
            raise ECError("E_TOKEN_INVALID", "token is for another attempt")
        if int(token.get("expires", 0)) < int(time.time()):
            raise ECError("E_TOKEN_INVALID", "token expired")
        return token

    # -- runs -------------------------------------------------------------
    def run_dir(self, run_id):
        path = os.path.join(self.state_dir, "runs", run_id)
        os.makedirs(path, exist_ok=True)
        return path

    def prune_runs(self, attempt_id):
        keep = []
        runs_dir = os.path.join(self.state_dir, "runs")
        if not os.path.isdir(runs_dir):
            return
        for name in sorted(os.listdir(runs_dir), reverse=True):
            verdict_path = os.path.join(runs_dir, name, "verdict.json")
            if not os.path.exists(verdict_path):
                continue
            try:
                verdict = canon.read_json(verdict_path, what="verdict")
            except (OSError, ValueError):
                continue
            if verdict.get("attempt_id") == attempt_id:
                keep.append(name)
        for name in keep[MAX_RUNS_PER_ATTEMPT:]:
            from . import paths as path_tools

            path_tools.safe_rmtree(os.path.join(runs_dir, name))
