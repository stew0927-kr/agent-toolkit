"""`doctor` D01~D19. 읽기 전용(예외: --fix-chain-len·--fix-policy-sha)."""
from __future__ import annotations

import tempfile
from contextlib import closing
from pathlib import Path
from typing import Sequence

from . import extractor as E
from . import ledger as L
from . import policy as P
from .models import CheckResult, CODE_EXIT, format_ts, now_utc, redact_url, sha256_hex, verdict_for


def _pass(identifier: str, detail: str = "") -> CheckResult:
    return CheckResult(identifier, "PASS", detail)


def _warn(identifier: str, detail: str) -> CheckResult:
    return CheckResult(identifier, "WARN", detail)


def _fail(identifier: str, detail: str) -> CheckResult:
    return CheckResult(identifier, "FAIL", detail)


def _skip(identifier: str, detail: str) -> CheckResult:
    return CheckResult(identifier, "SKIP", detail)


def run_doctor(db: Path, *, root: Path, fix_chain_len: bool = False,
               fix_policy_sha: bool = False, reason: str | None = None
               ) -> list[CheckResult]:
    checks: list[CheckResult] = []
    db = Path(db)
    now = format_ts(now_utc())
    present = db.exists() and db.stat().st_size > 0
    conn = None
    if not present:
        checks.append(_pass("D01", "no ledger yet — run init or check"))
        for identifier in ("D02", "D03", "D04", "D05", "D06", "D07", "D09"):
            checks.append(_skip(identifier, "ledger absent"))
        checks.extend(_independent_checks(root, fix_policy_sha=fix_policy_sha,
                                          reason=reason, db=db))
        checks.sort(key=lambda item: item.id)
        return checks
    try:
        conn = L.connect(db, readonly=True)
        row = conn.execute("PRAGMA integrity_check").fetchone()
        integrity = row[0] if row else "unknown"
    except Exception as exc:
        checks.append(_fail("D01", f"cannot open ledger: {exc}"))
        conn = None
    if conn is not None:
        checks.append(_pass("D01", str(integrity)) if str(integrity) == "ok"
                      else _fail("D01", f"integrity_check: {integrity}"))
    identity = L.identify(db)
    if identity.kind == "ours":
        checks.append(_pass("D02", f"app {identity.application_id} schema "
                                   f"{identity.schema_version} {identity.journal_mode}"))
    elif identity.kind == "future":
        checks.append(_fail("D02", "ledger schema is newer than this tool"))
    else:
        checks.append(_fail("D02", f"ledger identity: {identity.kind}"))
    if conn is not None:
        try:
            wal = Path(str(db) + "-wal")
            size = wal.stat().st_size if wal.exists() else 0
            checks.append(_pass("D03", f"wal {size} bytes") if size <= 64 * 1024 * 1024
                          else _warn("D03", f"wal is {size} bytes — checkpoint recommended"))
        except OSError:                                       # pragma: no cover
            checks.append(_warn("D03", "cannot stat -wal"))
    else:
        checks.append(_skip("D03", "ledger unreadable"))

    chain = L.verify_chain(db)
    if not chain.present:
        checks.append(_skip("D04", "no chain"))
    elif chain.ok:
        checks.append(_pass("D04", f"head {chain.head[:12]} checked {chain.checked}"))
    else:
        checks.append(_fail("D04", f"broken at {chain.broken_at} ({chain.reason})"))

    if conn is not None:
        try:
            maximum = conn.execute("SELECT MAX(seq) FROM audit_events").fetchone()[0] or 0
            meta = conn.execute("SELECT value FROM meta WHERE key='chain_len'").fetchone()
            stored = int(meta[0]) if meta else 0
            if stored == int(maximum):
                checks.append(_pass("D05", f"chain_len {stored}"))
            elif fix_chain_len:
                if not reason or len(reason.strip()) < 40:
                    checks.append(_fail("D05", "--fix-chain-len requires a 40+ char reason"))
                elif chain.reason not in (None, "chain_len"):
                    checks.append(_fail("D05", "chain has other damage — refusing to fix"))
                else:
                    L.fix_meta(db, "chain_len", str(int(maximum)), at=now,
                               reason=reason.strip())
                    checks.append(_warn("D05", f"chain_len {stored} -> {maximum} (fixed)"))
            else:
                checks.append(_fail("D05", f"chain_len {stored} != max seq {maximum}"))
        except Exception as exc:
            checks.append(_fail("D05", f"cannot read chain_len: {exc}"))
    else:
        checks.append(_skip("D05", "ledger unreadable"))

    if conn is not None:
        gaps: list[str] = []
        try:
            rows = conn.execute(
                "SELECT r.seq, r.target_id FROM fetch_runs r ORDER BY r.target_id, r.seq"
            ).fetchall()
            expected: dict[int, int] = {}
            for row in rows:
                target = int(row[1])
                expected[target] = expected.get(target, 0) + 1
                if int(row[0]) != expected[target]:
                    gaps.append(f"{target}:{row[0]}")
                    expected[target] = int(row[0])
            checks.append(_pass("D06", "seq is contiguous") if not gaps
                          else _warn("D06", "gaps: " + ", ".join(gaps[:10])))
        except Exception as excuse:                           # pragma: no cover
            checks.append(_warn("D06", f"cannot scan seq: {excuse}"))
    else:
        checks.append(_skip("D06", "ledger unreadable"))

    if conn is not None:
        problems: list[str] = []
        try:
            orphans = conn.execute(
                "SELECT COUNT(*) FROM fetch_baselines b LEFT JOIN fetch_runs r"
                " ON r.run_id = b.last_ok_run_id WHERE r.run_id IS NULL").fetchone()[0]
            if orphans:
                problems.append(f"{orphans} orphan baselines")
            future = conn.execute(
                "SELECT COUNT(*) FROM fetch_baselines WHERE last_ok_at > ?", (now,)
            ).fetchone()[0]
            if future:
                problems.append(f"{future} future last_ok_at")
            checks.append(_pass("D07", "baselines look sane") if not problems
                          else _warn("D07", ", ".join(problems)))
        except Exception:                                     # pragma: no cover
            checks.append(_warn("D07", "cannot scan baselines"))
    else:
        checks.append(_skip("D07", "ledger unreadable"))

    checks.extend(_independent_checks(root, fix_policy_sha=fix_policy_sha, reason=reason,
                                      db=db))

    if conn is not None:
        mismatches: list[str] = []
        try:
            for row in conn.execute(
                    "SELECT run_id, exit_code, verdict, primary_code FROM fetch_runs"):
                expected = verdict_for(int(row[1]))
                if row[2] != str(expected):
                    mismatches.append(f"run {row[0]} verdict {row[2]}")
                code = row[3] or ""
                if code and code not in CODE_EXIT:
                    mismatches.append(f"run {row[0]} code {code}")
                elif code and int(CODE_EXIT[code]) != int(row[1]):
                    mismatches.append(f"run {row[0]} code/exit")
                elif not code and int(row[1]) != 0:
                    mismatches.append(f"run {row[0]} missing primary")
            checks.append(_pass("D09", "verdict/exit consistent") if not mismatches
                          else _fail("D09", "; ".join(mismatches[:5])))
        except Exception:                                     # pragma: no cover
            checks.append(_fail("D09", "cannot scan runs"))
    else:
        checks.append(_skip("D09", "ledger unreadable"))

    checks.sort(key=lambda item: item.id)
    return checks


def _independent_checks(root: Path, *, fix_policy_sha: bool, reason: str | None,
                        db: Path) -> list[CheckResult]:
    checks: list[CheckResult] = []
    now = format_ts(now_utc())
    # D08 robots cross-check on four built-in fixtures
    fixtures = [
        ("allow-all", "User-agent: *\nDisallow:\n", "/anything"),
        ("disallow-price", "User-agent: *\nDisallow: /price\n", "/price/1"),
        ("longest-match", "User-agent: *\nDisallow: /p\nAllow: /p/x\n", "/p/x/1"),
        ("wildcard", "User-agent: *\nDisallow: /*.json$\n", "/a/b.json"),
    ]
    failures = 0
    disagreements = 0
    policy, _ = P.load_policy(None, [])
    for name, text, path in fixtures:
        try:
            allowed, warnings = P.crosscheck(text, "https://example.com" + path,
                                             "fetch-sentry/0.1", policy=policy)
            if "robots_disagreement" in warnings:
                disagreements += 1
            if not isinstance(allowed, bool):
                failures += 1
        except Exception:
            failures += 1
    # D08의 FAIL 조건은 "둘 다 실패"다(§11.1). 불일치 수는 **보고**한다(§9.2) —
    # 이전 구현은 불일치가 있어도 "4 fixtures agree"라고 적었다(사실과 다름).
    detail = (f"{len(fixtures)} fixtures, {disagreements} disagreement(s)"
              f" (robots.crosscheck={P.get(policy, 'robots.crosscheck', 'restrictive')})")
    checks.append(_pass("D08", detail) if not failures
                  else _fail("D08", f"{failures} robots fixtures failed"))

    # D10 snapshots
    if db.exists():
        try:
            policy, _ = P.load_policy(None, [])
            candidates = [Path(root), Path(root) / str(P.get(
                policy, "snapshot.dir", "./.fetch-sentry/snapshots"))]
            missing = []
            with closing(L.connect(db, readonly=True)) as conn:
                for row in conn.execute(
                        "SELECT snapshot_id, rel_path FROM fetch_snapshots"
                        " WHERE pruned_at IS NULL"):
                    if not any((base / row[1]).exists() for base in candidates):
                        missing.append(str(row[1]))
            checks.append(_pass("D10", "snapshot files present") if not missing
                          else _warn("D10", "missing: " + ", ".join(missing[:10])))
        except Exception:                                    # pragma: no cover
            checks.append(_warn("D10", "cannot scan snapshots"))
    else:
        checks.append(_skip("D10", "no ledger"))

    # D11 contract hashes
    if db.exists():
        try:
            bad = 0
            with closing(L.connect(db, readonly=True)) as conn:
                for row in conn.execute("SELECT contract_id, json, sha256 FROM fetch_contracts"):
                    if sha256_hex(row[1]) not in (row[2],):
                        bad += 1
            checks.append(_pass("D11", "contract hashes recompute") if not bad
                          else _fail("D11", f"{bad} contracts disagree"))
        except Exception:                                    # pragma: no cover
            checks.append(_warn("D11", "cannot scan contracts"))
    else:
        checks.append(_skip("D11", "no ledger"))

    # D12 accepted ratio
    if db.exists():
        try:
            accepted, total = L.accepted_stats(db)
            ratio = (accepted / total) if total else 0.0
            limit = float(P.get(policy, "accept.max_ratio", 0.5))
            checks.append(_pass("D12", f"accepted {accepted}/{total}") if ratio <= limit
                          else _warn("D12", f"accepted ratio {ratio:.2f} > {limit}"))
        except Exception:                                    # pragma: no cover
            checks.append(_fail("D12", "cannot read findings"))
    else:
        checks.append(_skip("D12", "no ledger"))

    # D13 policy hash
    if db.exists():
        try:
            with closing(L.connect(db, readonly=True)) as conn:
                row = conn.execute(
                    "SELECT value FROM meta WHERE key='policy_default_sha'").fetchone()
                stored = row[0] if row else ""
            current = P.policy_hash(P.default_policy())
            if stored == current:
                checks.append(_pass("D13", "default policy hash matches"))
            elif fix_policy_sha:
                if not reason or len(reason.strip()) < 20:
                    checks.append(_fail("D13", "--fix-policy-sha requires a 20+ char reason"))
                else:
                    L.fix_meta(db, "policy_default_sha", current, at=now,
                               reason=reason.strip())
                    checks.append(_warn("D13", "policy hash updated"))
            else:
                checks.append(_warn("D13", "default policy changed since init"))
        except Exception:                                    # pragma: no cover
            checks.append(_warn("D13", "cannot read policy hash"))
    else:
        checks.append(_skip("D13", "no ledger"))

    # D14 path sealing
    with tempfile.TemporaryDirectory() as tmp:
        try:
            E.sealed_path("../escape", Path(tmp), allow_outside=False)
            checks.append(_fail("D14", "path escape succeeded"))
        except Exception as exc:
            code = getattr(exc, "code", "")
            checks.append(_pass("D14", "path escape refused") if code == "FS-S005"
                          else _fail("D14", f"unexpected {code}"))

    # D15 robots cache sanity
    if db.exists():
        try:
            with closing(L.connect(db, readonly=True)) as conn:
                future = conn.execute(
                    "SELECT COUNT(*) FROM fetch_robots WHERE last_fetch_at > ?",
                    (now,)).fetchone()[0]
            checks.append(_pass("D15", "robots cache sane") if not future
                          else _warn("D15", f"{future} future last_fetch_at"))
        except Exception:                                    # pragma: no cover
            checks.append(_warn("D15", "cannot scan robots"))
    else:
        checks.append(_skip("D15", "no ledger"))

    # D16 secret masking
    samples = [
        ("https://x.test/a?token=abcd", "abcd"),
        ("https://x.test/a?key=SECRET", "SECRET"),
        ("https://x.test/a?t=" + "f" * 64, "f" * 64),
        ("https://x.test/a?page=1", None),
        ("https://user:pw@x.test/a", "pw"),
    ]
    bad = 0
    for url, secret in samples:
        redacted = redact_url(url)
        if secret and secret in redacted:
            bad += 1
        if "user:pw@" in redacted:
            bad += 1
    checks.append(_pass("D16", "5 sample URLs masked") if not bad
                  else _fail("D16", f"{bad} URLs leaked a secret"))

    # D17 surface contract
    try:
        from . import cli
        commands = set(cli._HANDLERS)
        expected = {"init", "check", "baseline", "history", "verify-chain", "selftest",
                    "doctor", "version"}
        checks.append(_pass("D17", "8 entry points") if commands == expected
                      else _fail("D17", f"commands: {sorted(commands)}"))
    except Exception as exc:                                 # pragma: no cover
        checks.append(_fail("D17", f"cannot load cli: {exc}"))

    # D18 fixtures (warn only)
    fixture_dir = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
    if fixture_dir.exists():
        checks.append(_pass("D18", "fixtures present"))
    else:
        checks.append(_warn("D18", "tests/fixtures not found (packaged install?)"))

    # D19 baseline counters vs runs
    if db.exists():
        try:
            mismatched = 0
            with closing(L.connect(db, readonly=True)) as conn:
                for base in conn.execute(
                        "SELECT b.target_id, b.consecutive_fail, b.consecutive_suspect"
                        " FROM fetch_baselines b WHERE b.scope='target'"):
                    target = int(base[0])
                    fail = 0
                    for run in conn.execute(
                            "SELECT exit_code FROM fetch_runs WHERE target_id=?"
                            " ORDER BY seq DESC", (target,)):
                        code = int(run[0])
                        if code in (11, 12, 13, 14, 16):
                            fail += 1
                        else:
                            break
                    if fail != int(base[1]):
                        mismatched += 1
            checks.append(_pass("D19", "baseline counters recompute") if not mismatched
                          else _warn("D19", f"{mismatched} baseline counters disagree"))
        except Exception:                                    # pragma: no cover
            checks.append(_warn("D19", "cannot recompute counters"))
    else:
        checks.append(_skip("D19", "no ledger"))
    return checks


def exit_for_checks(checks: Sequence[CheckResult]) -> int:
    if any(check.status == "FAIL" for check in checks):
        return 20
    if any(check.status == "WARN" for check in checks):
        return 10
    return 0
