"""테스트 지원 — CLI 실행, 임시 원장, 판정 헬퍼, fake transport.

`python -m unittest discover -s tests`의 top-level이 `tests/`이므로 `import support`를 쓴다.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fetch_sentry import cli, detector as D, doctor, extractor as E, ledger as L  # noqa: E402
from fetch_sentry import models as M, policy as P, selftest as S  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
NOW = "2026-12-11T05:12:00Z"
PUBLIC_IP = "93.184.216.34"


def fixture(*parts: str) -> Path:
    return FIXTURES.joinpath(*parts)


def fixed_now() -> datetime:
    return datetime(2026, 12, 11, 5, 12, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# 스트림·CLI
# ---------------------------------------------------------------------------
class _Capture(io.StringIO):
    def isatty(self) -> bool:            # type: ignore[override]
        return False


def run_cli(args: Sequence[str], *, cwd: Path | None = None,
            env: Mapping[str, str] | None = None, stdin: str | None = None
            ) -> tuple[int, str, str]:
    out, err = _Capture(), _Capture()
    old_cwd = Path.cwd()
    old_env = dict(os.environ)
    if env:
        for key, value in env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    try:
        if cwd is not None:
            os.chdir(cwd)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(args))
    finally:
        os.chdir(old_cwd)
        os.environ.clear()
        os.environ.update(old_env)
    return int(code), out.getvalue(), err.getvalue()


def run_json(args: Sequence[str], **kwargs: Any) -> tuple[int, dict[str, Any], str]:
    code, out, err = run_cli(args, **kwargs)
    try:
        payload = json.loads(out) if out.strip() else {}
    except json.JSONDecodeError:
        payload = {}
    return code, payload, err


# ---------------------------------------------------------------------------
# 임시 디렉터리·원장
# ---------------------------------------------------------------------------
@contextlib.contextmanager
def temp_dir():
    path = Path(tempfile.mkdtemp(prefix="fs-test-"))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def policy_obj(overrides: Mapping[str, Any] | None = None) -> dict[str, Any]:
    policy, _ = P.load_policy(None, [])
    if overrides:
        policy = P.merge_policy(policy, dict(overrides))
    return policy


def limits() -> dict[str, Any]:
    return P.limits_of(policy_obj())


def signals() -> M.Signals:
    return P.load_signals(policy_obj())


def contract_dict(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "name": "price-watch",
        "kind": "html-list",
        "min_items": 1,
        "item_anchor": "li.product",
        "fields": {
            "title": {"type": "text", "required": True, "selector": ".title"},
            "price": {"type": "money", "required": True, "currency": "KRW",
                      "reject_zero": True, "selector": ".price"},
        },
    }
    payload.update(overrides)
    return payload


def load_contract(payload: Mapping[str, Any] | None = None) -> M.Contract:
    return P.validate_contract(dict(payload or contract_dict()))


def build_html(items: Sequence[str], *, wrapper: str = "ul", cls: str = "product",
               extra: str = "") -> str:
    body = "".join(items)
    return (f"<html><head><title>shop</title></head><body>{extra}"
            f"<{wrapper}>{body}</{wrapper}></body></html>")


def item_html(title: str = "Garmin", price: str | None = "\u20a9189,000",
              slug: str = "p", extra: str = "") -> str:
    price_part = f'<span class="price">{price}</span>' if price is not None else ""
    return (f'<li class="product"><a href="/{slug}/1"><span class="title">'
            f'{title}</span></a>{price_part}{extra}</li>')


def list_html(count: int = 3, *, price: str | None = "\u20a9189,000") -> str:
    return build_html([item_html(f"item{i}", price, f"p{i}") for i in range(count)])


def raw_doc(html: str, *, mode: str = "html", status: int | None = 200) -> M.RawDoc:
    body = html.encode("utf-8")
    return M.RawDoc(body=body, sha256=M.sha256_hex(body), mode=mode, source="inline",
                    status=status, content_type="text/html", bytes_body=len(body),
                    bytes_raw=len(body))


def parse(html: str) -> M.Dom:
    return E.parse_html(html, limits=limits())


def extract_items(html: str, contract: M.Contract | None = None,
                  policy: Mapping[str, Any] | None = None) -> M.ExtractResult:
    contract = contract or load_contract()
    policy = policy or policy_obj()
    dom = parse(html)
    return E.extract(raw_doc(html), dom, contract, limits(), policy)


def judge_html(html: str, contract: M.Contract | None = None, **kwargs: Any) -> M.Report:
    """HTML 하나를 계약으로 판정한다(fake 네트워크 0)."""
    contract = contract or load_contract()
    policy = kwargs.pop("policy", None) or policy_obj()
    sig = kwargs.pop("signals", None) or signals()
    baseline = kwargs.pop("baseline", None) or M.BaselineState.empty()
    previous = kwargs.pop("previous", ())
    status = kwargs.pop("status", 200)
    mode = kwargs.pop("mode", "html")
    source = kwargs.pop("source", "inline")
    final_url = kwargs.pop("final_url", None)
    expect_sha256 = kwargs.pop("expect_sha256", None)
    accept = kwargs.pop("accept", ())
    strict = kwargs.pop("strict_values", False)
    body = html.encode("utf-8")
    raw = M.RawDoc(body=body, sha256=M.sha256_hex(body), mode=mode, source=source,
                   status=status, final_url=final_url, content_type="text/html",
                   bytes_body=len(body), bytes_raw=len(body))
    dom = E.parse_html(html, limits=limits()) if contract.kind not in (
        M.Kind.JSON, M.Kind.CSV) else None
    strong, blocked = D.judge_signatures(raw, dom, contract, sig, policy)
    result = None
    if not blocked and dom is not None:
        result = E.extract(raw, dom, contract, limits(), policy)
    ctx = D.RunContext(baseline=baseline, previous_runs=tuple(previous),
                       chain_ok=kwargs.pop("chain_ok", True), now=fixed_now())
    return D.judge(result, raw, contract, ctx, sig, policy, accept, strict, dom=dom,
                   expect_sha256=expect_sha256, **kwargs)


def judge_raw(raw: M.RawDoc, contract: M.Contract | None = None, **kwargs: Any
              ) -> M.Report:
    """이미 만든 RawDoc을 그대로 판정한다(네트워크 0)."""
    contract = contract or load_contract()
    policy = kwargs.pop("policy", None) or policy_obj()
    sig = kwargs.pop("signals", None) or signals()
    baseline = kwargs.pop("baseline", None) or M.BaselineState.empty()
    dom = None
    if raw.body is not None and contract.kind not in (M.Kind.JSON, M.Kind.CSV):
        dom = E.parse_html(raw.body.decode("utf-8", "ignore"), limits=limits())
    result = None
    strong, blocked = D.judge_signatures(raw, dom, contract, sig, policy)
    if not blocked and dom is not None:
        result = E.extract(raw, dom, contract, limits(), policy)
    ctx = D.RunContext(baseline=baseline, previous_runs=tuple(kwargs.pop("previous", ())),
                       now=fixed_now())
    return (D.judge(result, raw, contract, ctx, sig, policy, (), False, dom=dom,
                    **kwargs), dom)[0]


def page_raw(html: str, *, status: int | None = 200, mode: str = "html",
             source: str = "inline", final_url: str | None = None,
             error: str | None = None) -> M.RawDoc:
    if html == "":
        return M.RawDoc(body=None, sha256="", mode=mode, source=source,
                        status=status, final_url=final_url, error=error)
    body = html.encode("utf-8")
    return M.RawDoc(body=body, sha256=M.sha256_hex(body), mode=mode, source=source,
                    status=status, final_url=final_url, content_type="text/html",
                    bytes_body=len(body), bytes_raw=len(body), error=error)


def codes(report: M.Report) -> list[str]:
    return [finding.code for finding in report.findings]


def sub_codes(report: M.Report) -> list[str]:
    return [finding.sub_code for finding in report.findings]


# ---------------------------------------------------------------------------
# 원장
# ---------------------------------------------------------------------------
def init_ledger(tmp: Path, *, policy: Mapping[str, Any] | None = None) -> Path:
    policy = policy or policy_obj()
    db = tmp / ".fetch-sentry" / "ledger.db"
    L.initialize(db, root=tmp, policy_default_sha=P.policy_hash(policy))
    return db


def register(db: Path, contract: M.Contract, target: str = "price-watch",
             now: str = NOW) -> int:
    contract_id = L.register_contract(db, contract, now=now)
    return L.register_target(db, name=target, contract_id=contract_id, now=now)


def make_record(contract: M.Contract, *, target: str = "price-watch",
                exit_code: int = 0, item_count: int = 3,
                body_sha: str | None = None, findings: Sequence[L.FindingRow] = (),
                extracts: Sequence[L.ExtractRow] = (),
                update_baseline: L.BaselineUpdate | None = None,
                verdict: str | None = None, primary: str | None = None,
                codes: Sequence[str] = (), now: str = NOW,
                consecutive_fail: int = 0, consecutive_suspect: int = 0,
                consecutive_empty: int = 0, policy_sha: str | None = None
                ) -> L.RunRecord:
    verdict = verdict or str(M.verdict_for(exit_code))
    if body_sha is None:
        body_sha = M.sha256_hex("body")
    elif len(body_sha) != 64 or any(c not in "0123456789abcdef" for c in body_sha):
        body_sha = M.sha256_hex(body_sha)
    return L.RunRecord(
        target=target, contract_sha256=contract.sha256,
        policy_sha256=policy_sha or P.policy_hash(policy_obj()),
        started_at=now, finished_at=now, elapsed_ms=5, mode="html", source="inline",
        final_url=None, http_status=200, redirect_count=0, content_type="text/html",
        encoding="utf-8", bytes_raw=100, bytes_body=100,
        body_sha256=body_sha, truncated=False,
        item_count=item_count, anchor_count=item_count,
        anchor_hash=M.sha256_hex("anchors"), structure_sha256=M.sha256_hex("structure"),
        item_keys=tuple(f"k{i}" for i in range(item_count)),
        methods={"title": item_count}, fields_missing=0, verdict=verdict,
        exit_code=exit_code, primary_code=primary, codes=tuple(codes),
        block_count=0, warn_count=0, info_count=0, accepted_count=0,
        consecutive_fail=consecutive_fail, consecutive_suspect=consecutive_suspect,
        consecutive_empty=consecutive_empty, args={"target": target},
        extracts=tuple(extracts), findings=tuple(findings),
        update_baseline=update_baseline)


def baseline_update(contract: M.Contract, *, now: str = NOW, item_count: int = 3,
                    keys: Sequence[str] | None = None,
                    stats: Mapping[str, Any] | None = None,
                    presence: Mapping[str, float] | None = None
                    ) -> L.BaselineUpdate:
    keys = keys if keys is not None else tuple(f"k{i}" for i in range(item_count))
    return L.BaselineUpdate(
        set_at=now, set_by_run_id=0, item_count=item_count,
        anchor_hash=M.sha256_hex("anchors"), structure_sha256=M.sha256_hex("structure"),
        item_keys=tuple(keys),
        field_presence=dict(presence or {"title": 1.0, "price": 1.0}),
        value_stats=dict(stats or {"price": {"min": 1000, "max": 5000, "distinct": 3,
                                             "last": 1000, "unit": "KRW"}}))


# ---------------------------------------------------------------------------
# fake transport / resolver (네트워크 0)
# ---------------------------------------------------------------------------
class FakeTransport:
    """URL → TransportResponse 매핑. 호출 순서를 기록한다."""

    def __init__(self, routes: Mapping[str, Any], default: Any = None):
        self.routes = dict(routes)
        self.default = default
        self.calls: list[str] = []

    def __call__(self, url: str, *, policy: Mapping[str, Any],
                 pinned_ips: Sequence[str], deadline: float) -> Any:
        self.calls.append(url)
        if url in self.routes:
            route = self.routes[url]
            return route(url) if callable(route) else route
        if self.default is not None:
            return self.default
        return E.TransportResponse(status=404, headers={}, body=b"", bytes_raw=0)


def response(body: bytes | str = b"", *, status: int = 200,
             headers: Mapping[str, str] | None = None, truncated: bool = False
             ) -> E.TransportResponse:
    payload = body.encode("utf-8") if isinstance(body, str) else body
    return E.TransportResponse(status=status, headers=dict(headers or {}), body=payload,
                               truncated=truncated, bytes_raw=len(payload))


@contextlib.contextmanager
def fake_network(routes: Mapping[str, Any] | None = None,
                 *, addresses: Sequence[str] | None = None, default: Any = None):
    """`FETCH_TRANSPORT`·`RESOLVER`를 바꾸고 소켓 시도를 실패시킨다."""
    transport = FakeTransport(routes or {}, default=default)
    old_transport = E.FETCH_TRANSPORT
    old_resolver = E.RESOLVER
    old_socket = socket.socket
    old_create = socket.create_connection
    old_offline = os.environ.pop("FS_OFFLINE", None)   # 소켓 0이므로 오프라인 강제를 끄지 않으면
                                                       # `--url` 테스트가 FS-N002로 죽는다(G17).

    def _resolver(host, port, *args, **kwargs):
        target = list(addresses or [PUBLIC_IP])
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in target]

    def _no_socket(*args, **kwargs):
        raise AssertionError("network access attempted in a test")

    E.FETCH_TRANSPORT = transport
    E.RESOLVER = _resolver
    socket.socket = _no_socket                             # type: ignore[assignment]
    socket.create_connection = _no_socket                  # type: ignore[assignment]
    try:
        yield transport
    finally:
        E.FETCH_TRANSPORT = old_transport
        E.RESOLVER = old_resolver
        socket.socket = old_socket                         # type: ignore[assignment]
        socket.create_connection = old_create              # type: ignore[assignment]
        if old_offline is not None:
            os.environ["FS_OFFLINE"] = old_offline


def write_text(path: Path, text: str, *, encoding: str = "utf-8",
               newline: str = "\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding=encoding, newline=newline) as handle:
        handle.write(text)
    return path
