"""`selftest` S01~S12 — 임시 디렉터리에서 돌고 네트워크를 열지 않는다."""
from __future__ import annotations

import datetime as _dt
import tempfile
from pathlib import Path
from typing import Any, Callable, Mapping

from . import detector as D
from . import extractor as E
from . import ledger as L
from . import policy as P
from .models import (
    CODE_EXIT, BaselineState, CheckResult, Contract, InputError, RawDoc, RunContext,
    Signals, Verdict, format_ts, now_utc, sha256_hex, verdict_for,
)

_BUILD_CONTRACT = {
    "name": "selftest",
    "kind": "html-list",
    "min_items": 1,
    "item_anchor": "li.product",
    "fields": {
        "title": {"type": "text", "required": True, "selector": ".title"},
        "price": {"type": "money", "required": True, "currency": "KRW",
                  "selector": ".price"},
    },
}

_LIST_HTML = """<ul>
  <li class="product"><span class="title">A</span><span class="price">₩189,000</span></li>
  <li class="product"><span class="title">B</span><span class="price">219,000원</span></li>
</ul>"""

_JSONLD_HTML = """<html><head>
<script type="application/ld+json">
{"@context":"https://schema.org","@type":"Product","name":"Garmin",
 "offers":{"@type":"Offer","price":"189000","priceCurrency":"KRW"}}
</script></head><body></body></html>"""

_LOGIN_HTML = """<html><body><form action="/login" method="post">
<input type="text" name="id"><input type="password" name="pw">
<button type="submit">로그인</button></form></body></html>"""

_CHALLENGE_HTML = """<html><body><script src="/cdn-cgi/challenge-platform/h/b/orchestrate.js">
</script><div>Just a moment...</div></body></html>"""


def _limits() -> dict[str, Any]:
    policy, _ = P.load_policy(None, [])
    return P.limits_of(policy)


def _policy() -> dict[str, Any]:
    policy, _ = P.load_policy(None, [])
    return policy


def _contract(payload: Mapping[str, Any] | None = None) -> Contract:
    return P.validate_contract(dict(payload or _BUILD_CONTRACT))


def _judge(html: str, contract: Contract, *, signals: Signals | None = None,
           baseline: BaselineState | None = None, previous: tuple = (),
           policy: Mapping[str, Any] | None = None) -> Any:
    policy = policy or _policy()
    limits = _limits()
    dom = E.parse_html(html, limits=limits)
    raw = RawDoc(body=html.encode("utf-8"), sha256=sha256_hex(html), mode="html",
                 source="selftest")
    strong, blocked = D.judge_signatures(raw, dom, contract, signals or Signals(), policy)
    result = None if blocked else E.extract(raw, dom, contract, limits, policy)
    ctx = RunContext(baseline=baseline or BaselineState.empty(), previous_runs=previous,
                     now=now_utc())
    return D.judge(result, raw, contract, ctx, signals or Signals(), policy, dom=dom)


def s01() -> CheckResult:
    first = _contract()
    second = _contract()
    if first.sha256 != second.sha256 or len(first.sha256) != 64:
        return CheckResult("S01", "FAIL", "contract hash is not deterministic")
    return CheckResult("S01", "PASS", f"sha {first.sha256[:12]}")


def s02() -> CheckResult:
    dom = E.parse_html(_LIST_HTML, limits=_limits())
    nodes = E.match_selector(dom, "li.product")
    if len(nodes) != 2:
        return CheckResult("S02", "FAIL", f"selector matched {len(nodes)} anchors")
    return CheckResult("S02", "PASS", "2 anchors")


def s03() -> CheckResult:
    contract = _contract()
    dom = E.parse_html(_JSONLD_HTML, limits=_limits())
    records, _ = E.jsonld_records(dom, contract)
    if not records:
        return CheckResult("S03", "FAIL", "no JSON-LD record")
    price = E._jsonld_get(records[0], "offers.price")
    if str(price) != "189000":
        return CheckResult("S03", "FAIL", f"price={price!r}")
    return CheckResult("S03", "PASS", "offers.price=189000")


def s04() -> CheckResult:
    cases = [(E.normalize_money("₩189,000", "KRW"), "KRW:189000"),
             (E.normalize_money("1.230", "KRW"), "KRW:1230"),
             (E.normalize_date("12/11", _dt.date(2026, 12, 11)), "2026-12-11")]
    for (norm, _unit, invalid), expected in cases:
        if invalid or norm != expected:
            return CheckResult("S04", "FAIL", f"expected {expected}, got {norm}/{invalid}")
    return CheckResult("S04", "PASS", "money/date normalization")


def s05() -> CheckResult:
    contract = _contract()
    policy = _policy()
    limits = _limits()
    login_dom = E.parse_html(_LOGIN_HTML, limits=limits)
    login_raw = RawDoc(body=_LOGIN_HTML.encode(), sha256=sha256_hex(_LOGIN_HTML),
                       mode="html", source="selftest", status=200)
    strong, blocked = D.judge_signatures(login_raw, login_dom, contract, Signals(), policy)
    if blocked:
        return CheckResult("S05", "FAIL", "login page flagged as a strong signal")
    weak, _ = D.judge_weak(login_raw, login_dom, contract, Signals(), policy,
                           item_count=0, min_items=contract.min_items)
    if not any(f.code == "F005" for f in weak):
        return CheckResult("S05", "FAIL", "login form not detected")
    challenge_dom = E.parse_html(_CHALLENGE_HTML, limits=limits)
    challenge_raw = RawDoc(body=_CHALLENGE_HTML.encode(),
                           sha256=sha256_hex(_CHALLENGE_HTML), mode="html",
                           source="selftest", status=200)
    _f, challenge_blocked = D.judge_signatures(challenge_raw, challenge_dom, contract,
                                               Signals(), policy)
    if not challenge_blocked:
        return CheckResult("S05", "FAIL", "challenge script not detected")
    return CheckResult("S05", "PASS", "login + challenge signals")


def s06() -> CheckResult:
    contract = _contract()
    html = '<ul><li class="product"><span class="title"></span></li></ul>'
    report = _judge(html, contract)
    if int(report.exit) != 11 or report.primary_code != "F001":
        return CheckResult("S06", "FAIL", f"exit {report.exit} ({report.primary_code})")
    return CheckResult("S06", "PASS", "EMPTY exit 11")


def s07() -> CheckResult:
    contract = _contract()
    html = ('<ul><li class="product"><span class="title">A</span>'
            '<span class="price">1,000원</span></li>'
            '<li class="product"><span class="title">B</span></li></ul>')
    report = _judge(html, contract)
    if int(report.exit) != 12 or report.primary_code != "F002":
        return CheckResult("S07", "FAIL", f"exit {report.exit} ({report.primary_code})")
    return CheckResult("S07", "PASS", "PARTIAL exit 12")


def s08() -> CheckResult:
    contract = _contract()
    base = BaselineState(present=True, item_count=10, anchor_hash="0" * 64,
                         structure_sha256="0" * 64,
                         item_keys=tuple(f"k{i}" for i in range(10)),
                         last_ok_at="2026-12-10T00:00:00Z",
                         value_stats={"price": {"distinct": 5, "last": 1000}})
    html = "".join(
        f'<li class="product"><span class="title">A{i}</span>'
        f'<span class="price">1,000원</span></li>' for i in range(3))
    report = _judge(f"<ul>{html}</ul>", contract, baseline=base)
    if not any(f.code == "F008" for f in report.findings):
        return CheckResult("S08", "FAIL", "count drift not detected")
    return CheckResult("S08", "PASS", "F008 count drift")


def s09() -> CheckResult:
    rules = P.parse_robots("User-agent: *\nDisallow: /p\nAllow: /p/x\n")
    if not P.allows(rules, "/p/x/1") or P.allows(rules, "/p/y"):
        return CheckResult("S09", "FAIL", "longest match is wrong")
    return CheckResult("S09", "PASS", "longest match")


def s10() -> CheckResult:
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "ledger.db"
        policy = _policy()
        L.initialize(db, root=Path(tmp), policy_default_sha=P.policy_hash(policy))
        with L.closing(L.connect(db)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            for index in range(2):
                L.append_audit(conn, at=format_ts(now_utc()), kind="verify", run_id=None,
                               subject=f"selftest{index}", detail={"i": index},
                               now_id=format_ts(now_utc()))
            conn.execute("COMMIT")
        result = L.verify_chain(db)
        if not result.ok or result.checked != 3:
            return CheckResult("S10", "FAIL", f"chain {result.reason} ({result.checked})")
        return CheckResult("S10", "PASS", f"chain head {result.head[:12]}")


def s11() -> CheckResult:
    with tempfile.TemporaryDirectory() as tmp:
        try:
            E.sealed_path("../escape.txt", Path(tmp), allow_outside=False)
        except InputError as exc:
            if exc.code == "FS-S005":
                return CheckResult("S11", "PASS", "path escape refused")
            return CheckResult("S11", "FAIL", f"wrong code {exc.code}")
        return CheckResult("S11", "FAIL", "path escape was accepted")


def s12() -> CheckResult:
    expected = {0: Verdict.OK, 11: Verdict.EMPTY, 12: Verdict.PARTIAL,
                13: Verdict.BLOCKED_PAGE, 14: Verdict.DRIFT, 15: Verdict.SUSPECT,
                16: Verdict.POLICY, 20: Verdict.INTEGRITY}
    for exit_code, verdict in expected.items():
        if verdict_for(exit_code) != verdict:
            return CheckResult("S12", "FAIL", f"{exit_code} -> {verdict_for(exit_code)}")
    if int(CODE_EXIT["F021"]) != 20 or int(CODE_EXIT["F001"]) != 11:
        return CheckResult("S12", "FAIL", "CODE_EXIT table is wrong")
    return CheckResult("S12", "PASS", "8 exit commitments")


_CHECKS: tuple[tuple[str, Callable[[], CheckResult]], ...] = (
    ("S01", s01), ("S02", s02), ("S03", s03), ("S04", s04), ("S05", s05),
    ("S06", s06), ("S07", s07), ("S08", s08), ("S09", s09), ("S10", s10),
    ("S11", s11), ("S12", s12),
)


def run_selftest(*, root: Path | None = None) -> list[CheckResult]:
    results: list[CheckResult] = []
    for identifier, function in _CHECKS:
        try:
            results.append(function())
        except Exception as exc:                              # pragma: no cover
            results.append(CheckResult(identifier, "FAIL",
                                       f"{type(exc).__name__}: {exc}"))
    return results
