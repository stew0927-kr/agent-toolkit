"""tests support — 임시 root·정책·후보·CLI 실행 도우미."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mem_intake import cli, gate, ledger, drift, simhash  # noqa: E402
from mem_intake.models import (  # noqa: E402
    Candidate, Neighborhood, NeighborRow, Severity, StoreError, now_utc,
)
from mem_intake.simhash import normalize_claim  # noqa: E402

NOW = "2026-12-11T00:00:00Z"


def temp_dir(tc) -> Path:
    d = Path(tempfile.mkdtemp(prefix="mi-test-"))
    tc.addCleanup(shutil.rmtree, d, True)
    return d


def make_root(tc) -> Path:
    d = temp_dir(tc)
    root = d / "root"
    root.mkdir()
    return root


def write(root: Path, rel: str, text: str, *, newline: str = "\n",
          encoding: str = "utf-8") -> Path:
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding=encoding, newline=newline) as fh:
        fh.write(text)
    return p


def write_bytes(root: Path, rel: str, data: bytes) -> Path:
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


_POLICY_CACHE = {}


def default_policy(root: Path | None = None, set_items=()):
    key = (str(root), tuple(set_items))
    if not set_items and key in _POLICY_CACHE:
        return _POLICY_CACHE[key]
    pol = gate.load_policy(path=None, root=Path(root or ROOT), set_items=set_items)
    if not set_items:
        _POLICY_CACHE[key] = pol
    return pol


def candidate(**kw) -> dict:
    base = {"subject": "deploy.fact.example", "claim": "배포는 매주 화요일이다",
            "kind": "fact", "layer": "L1"}
    base.update(kw)
    return base


def parse(obj, *, policy=None, now: str = NOW, seq: int = 1):
    return gate.parse_candidate(obj, seq=seq, now=now, policy=policy or default_policy())


def parse_all(objs, *, policy=None, now: str = NOW):
    pol = policy or default_policy()
    return tuple(parse(o, policy=pol, now=now, seq=i + 1) for i, o in enumerate(objs))


def row(*, id: str = "0123456789abcdef", subject: str = "deploy.fact.example",
        kind: str = "fact", layer: str = "L1", claim: str = "배포는 매주 화요일이다",
        verified_at: str = NOW, expires_at: str | None = None,
        retired: bool = False, simhash_value: int | None = None) -> NeighborRow:
    skey = simhash.subject_key(subject)
    cnorm = normalize_claim(claim)
    sh = ("%016x" % simhash_value) if simhash_value is not None else \
        ("%016x" % simhash.simhash64(simhash.normalize_for_sim(cnorm), n=5))
    return NeighborRow(
        id=id, subject=subject, subject_key=skey, kind=kind, layer=layer,
        claim=claim, claim_sha256=hashlib.sha256(cnorm.encode("utf-8")).hexdigest(),
        simhash=sh, verified_at=verified_at, expires_at=expires_at,
        retired=retired)


def nb(**kw) -> Neighborhood:
    return Neighborhood(**kw)


def missing_reader(rel: str):
    raise StoreError("MI-S002", f"없음: {rel}", detail={"kind": "missing"})


def evaluate_objs(objs, *, policy=None, now: str = NOW, nbh=None, reader=None,
                  **kw):
    pol = policy or default_policy()
    cands = parse_all(objs, policy=pol, now=now)
    report = gate.evaluate(
        cands, policy=pol, now=now,
        neighborhood_fn=lambda key, kind: (nbh if nbh is not None else Neighborhood()),
        reader=reader or missing_reader, batch_id="b-00000000", form="jsonl", **kw)
    return report


def content_digest(cands):
    digest = hashlib.sha256()
    for c in cands:
        digest.update(c.raw_json.encode("utf-8"))
        digest.update(b"\n")
    sha = digest.hexdigest()
    return sha, "b-" + sha[:8]


def codes(verdicts) -> list[str]:
    out = []
    for v in verdicts:
        out.extend(f.code for f in v.findings)
    return out


def run_cli(args, *, stdin_text: str | None = None):
    argv = [str(a) for a in args]
    old_argv = sys.argv
    old_stdin = sys.stdin
    out, err = io.StringIO(), io.StringIO()
    sys.argv = argv
    if stdin_text is not None:
        sys.stdin = io.StringIO(stdin_text)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(argv)
    finally:
        sys.argv = old_argv
        sys.stdin = old_stdin
    return code, out.getvalue(), err.getvalue()


def json_cli(args, **kw):
    code, out, err = run_cli(list(args) + ["--json"], **kw)
    try:
        data = json.loads(out) if out.strip() else None
    except ValueError:
        data = None
    return code, data, err


class Env:
    """임시 root + 원장 + 기본 정책."""

    def __init__(self, tc, *, now: str = NOW):
        self.base = temp_dir(tc)
        self.root = self.base / "root"
        self.root.mkdir()
        self.db = self.base / "mem.db"
        self.now = now
        self.policy = default_policy(self.root)
        ledger.initialize(self.db, root=self.root, policy=self.policy)

    # ---- 파일
    def source(self, rel: str, text: str, **kw) -> Path:
        return write(self.root, rel, text, **kw)

    def read(self, rel: str):
        return drift.read_source(self.root, rel,
                                 max_bytes=self.policy.drift.max_file_bytes)

    # ---- 라이브러리 경로
    def evaluate(self, objs, *, now: str | None = None, policy=None, **kw):
        pol = policy or self.policy
        now = now or self.now
        cands = parse_all(objs, policy=pol, now=now)
        content, batch_id = content_digest(cands)
        read = {}
        subs = {simhash.make_key(c, pol).fact_id: c.supersedes for c in cands}
        subjects = {simhash.make_key(c, pol).fact_id: c.subject for c in cands}

        def reader(rel):
            src = self.read(rel)
            read[src.path] = src
            return src

        with ledger.connect(self.db, mode="ro") as con:
            def nbhfn(key, kind):
                return ledger.neighborhood(con, key, subject=subjects.get(key.fact_id, ""),
                                           kind=kind, now=now, policy=pol,
                                           explicit_id=subs.get(key.fact_id))
            report = gate.evaluate(cands, policy=pol, now=now,
                                   neighborhood_fn=nbhfn, reader=reader,
                                   batch_id=batch_id, form="jsonl", **kw)
        return report, read

    def intake(self, objs, *, now: str | None = None, policy=None, **kw):
        from dataclasses import replace
        pol = policy or self.policy
        now = now or self.now
        report, read = self.evaluate(objs, now=now, policy=pol, **kw)
        cands = parse_all(objs, policy=pol, now=now)
        content, _ = content_digest(cands)
        keys = [simhash.make_key(c, pol) for c in cands]
        sources = [ledger.SourceMeta(path=p, sha256=s.sha256, bytes_=s.bytes_,
                                     line_count=s.line_count, read=True)
                   for p, s in read.items()]
        result = ledger.record_batch(
            self.db, report=report, policy=pol, candidates=cands,
            verdicts=report.verdicts, source_rows=sources,
            args={"content_sha256": content}, elapsed_ms=0, keys=keys)
        return replace(report, recorded=result.recorded,
                       chain_head=result.chain_head or None,
                       audit_seq=result.audit_seq or None,
                       warnings=result.warnings)

    # ---- CLI
    def cli(self, args, *, stdin_text: str | None = None, now: str | None = None):
        extra = ["--root", str(self.root), "--db", str(self.db)]
        if now is not None:
            extra += ["--now", now]
        return run_cli(list(args) + extra, stdin_text=stdin_text)

    def json_cli(self, args, *, now: str | None = None):
        code, out, err = self.cli(list(args) + ["--json"], now=now)
        try:
            data = json.loads(out) if out.strip() else None
        except ValueError:
            data = None
        return code, data, err

    # ---- 조회
    def with_db(self, fn):
        with ledger.connect(self.db, mode="ro") as con:
            return fn(con)

    def scalar(self, sql: str, params=()):
        return self.with_db(lambda con: con.execute(sql, params).fetchone()[0])

    def count(self, table: str) -> int:
        return int(self.scalar(f"SELECT COUNT(*) FROM {table}"))


def insert_fact(env, *, id: str, subject: str, claim: str, kind: str = "fact",
                layer: str = "L1", verified_at: str = NOW,
                expires_at: str | None = None, ttl_days: int | None = None,
                origin: str = "promote", retired: bool = False,
                source_path: str | None = None, source_quote: str | None = None,
                source_sha256: str | None = None):
    """원장에 사실 1행을 직접 넣는다(불변식 시험용)."""
    pid = env.scalar("SELECT policy_id FROM mem_policies LIMIT 1")
    cnorm = normalize_claim(claim)
    sha = hashlib.sha256(cnorm.encode("utf-8")).hexdigest()
    sh = "%016x" % simhash.simhash64(simhash.normalize_for_sim(cnorm), n=5)
    with ledger.connect(env.db, mode="rw") as con:
        with ledger.transaction(con) as tx:
            tx.execute(
                "INSERT INTO mem_accepted(id, candidate_id, origin, subject, subject_key, "
                "claim, claim_norm, claim_sha256, kind, layer, confidence, ttl_days, "
                "expires_at, verified_at, created_at, source_id, source_path, source_quote, "
                "source_line, source_sha256, simhash, tags_json, unknowns, note, "
                "findings_json, waivers_json, policy_id, tool_version, schema_version) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (id, None, origin, subject, simhash.subject_key(subject), claim, cnorm,
                 sha, kind, layer, "verified", ttl_days, expires_at, verified_at,
                 now_utc(), None, source_path, source_quote, None, source_sha256, sh,
                 "[]", None, None, "[]", "[]", pid, "0.1.0", 1))
            if retired:
                tx.execute(
                    "INSERT INTO mem_supersedes(old_id, new_id, relation, reason_code, "
                    "reason, at, audit_seq) VALUES (?,?,?,?,?,?,?)",
                    (id, None, "retire", "MANUAL", "test", verified_at, None))
