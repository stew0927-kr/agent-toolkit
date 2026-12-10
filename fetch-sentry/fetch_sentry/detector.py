"""규칙 F001~F021, 판정 조립, 드리프트·동결·연속실패 계산.

`ledger`·`cli`를 import하지 않는다(§1.2) — 기준선·직전 실행은 `RunContext`로 받는다.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any, Mapping, Sequence

from . import policy as P
from .extractor import document_text, normalize_text
from .models import (
    ACCEPTABLE, EXIT_PRIORITY, SEVERITY_OF, AcceptSpec, BaselineState, Contract, Dom,
    DriftMetrics, Exit, ExtractResult, FieldValue, Finding, Item, Metrics, RawDoc,
    Report, RunContext, Severity, Signals, age_hours, canonical_json, exit_for,
    now_utc, sha256_hex, verdict_for,
)

LOGIN_TOKENS = {"login", "log-in", "signin", "sign-in", "sign_in", "signon", "sso",
                "auth", "oauth", "oauth2", "authorize", "session", "accounts",
                "passwd", "password"}
_CAPTCHA_SRC = ("recaptcha", "hcaptcha", "turnstile", "captcha")
_CAPTCHA_WIDGET = ("g-recaptcha", "h-captcha", "cf-turnstile", "recaptcha")
_CF_MARKERS = ("__cf_chl", "cf-browser-verification", "/cdn-cgi/challenge-platform/",
               "checking your browser", "just a moment")


# ---------------------------------------------------------------------------
# 공통
# ---------------------------------------------------------------------------
def finding_id(code: str, sub_code: str, field: str | None, item_index: int | None,
               detail: str) -> str:
    payload = f"{code}|{sub_code}|{field or ''}|{-1 if item_index is None else item_index}|{detail}"
    return sha256_hex(payload)[:16]


def make_finding(code: str, sub_code: str, detail: str, *, field: str | None = None,
                 item_index: int | None = None, evidence_ref: str | None = None,
                 policy_key: str = "", severity: Severity | None = None) -> Finding:
    clean = normalize_text(detail)[:500]
    return Finding(
        code=code, exit=exit_for(code), severity=severity or SEVERITY_OF[code],
        sub_code=sub_code[:32], detail=clean, field=field, item_index=item_index,
        evidence_ref=evidence_ref, policy_key=policy_key,
        finding_id=finding_id(code, sub_code, field, item_index, clean),
    )


def choose_exit(findings: Sequence[Finding]) -> tuple[Exit, str | None, tuple[str, ...]]:
    """accepted를 제외하고 `EXIT_PRIORITY` 순으로 대표 exit을 고른다(§5.6)."""
    live = [f for f in findings if not f.accepted]
    codes = tuple(sorted({f.code for f in findings}))
    for priority in EXIT_PRIORITY:
        hits = [f for f in live if int(f.exit) == priority]
        if hits:
            primary = min(hits, key=lambda f: f.code).code
            return Exit(priority), primary, codes
    return Exit.OK, None, codes


def jaccard(left: Sequence[str], right: Sequence[str]) -> float:
    a, b = set(left), set(right)
    if not a and not b:
        return 1.0
    return len(a & b) / len(a | b)


def count_delta_ratio(current: int, base: int) -> float | None:
    if base <= 0:
        return None
    return abs(current - base) / base


def drift_metrics(extract: ExtractResult, base: BaselineState) -> DriftMetrics:
    if not base.present:
        return DriftMetrics()
    ratio = count_delta_ratio(extract.anchors.filled, base.item_count)
    jac = jaccard(base.item_keys, extract.anchors.item_keys)
    changed = (base.structure_sha256 != extract.structure_sha256)
    return DriftMetrics(count_ratio=ratio, anchor_jaccard=jac, structure_changed=changed)


def _summarize_text(dom: Dom | None, limit: int = 200000) -> str:
    if dom is None:
        return ""
    return document_text(dom, max_chars=limit)


def _raw_text(raw: RawDoc, limit: int = 200000) -> str:
    if not raw.body:
        return ""
    return raw.body.decode("utf-8", "ignore")[:limit]


def _contains(haystack: str, needle: str) -> bool:
    return bool(needle) and needle in haystack


def _url_path_tokens(url: str | None) -> list[str]:
    if not url:
        return []
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(url)
    except ValueError:
        return []
    tokens: list[str] = []
    for segment in parts.path.split("/"):
        for piece in re.split(r"[^A-Za-z0-9_-]+", segment.lower()):
            if piece:
                tokens.append(piece)
    return tokens


def _login_path(url: str | None) -> bool:
    return any(token in LOGIN_TOKENS for token in _url_path_tokens(url))


# ---------------------------------------------------------------------------
# 강신호 (§5.2 1~4)
# ---------------------------------------------------------------------------
def _status_finding(raw: RawDoc, contract: Contract, policy: Mapping[str, Any]
                    ) -> Finding | None:
    status_findings = {"401": "http_401", "403": "http_403", "404": "http_404",
                       "429": "http_429", "451": "http_451"}
    if raw.error:
        error = raw.error
        if error.startswith("policy:"):
            sub = error.split(":", 1)[1] or "ssrf"
            if sub == "robots":
                return make_finding("F018", "disallow",
                                    "robots.txt disallows this path; not requested",
                                    evidence_ref="policy:robots",
                                    policy_key="robots")
            if sub in ("min_interval", "crawl_delay"):
                return make_finding("F020", sub,
                                    "host rate budget has not elapsed; not requested",
                                    evidence_ref=f"policy:{sub}",
                                    policy_key="network.min_interval_s")
            return make_finding("F019", sub, f"request refused by policy ({sub})",
                                evidence_ref=f"policy:{sub}", policy_key="network.allow_private")
        if error == "encoding":
            return make_finding("F003", "encoding",
                                "response used an unsupported Content-Encoding",
                                evidence_ref="signal:encoding")
        if error == "tls":
            return make_finding("F003", "unreachable", "TLS handshake failed (certificate)",
                                evidence_ref="signal:tls")
        if error in ("redirect_loop", "location_too_large", "scheme_downgrade",
                     "too_many_redirects"):
            return make_finding("F003", "http_unexpected",
                                f"redirect refused: {error}",
                                evidence_ref=f"signal:{error}")
        if error == "dns":
            return make_finding("F003", "unreachable", "DNS resolution failed",
                                evidence_ref="signal:dns")
        return make_finding("F003", "unreachable", f"request failed: {error}",
                            evidence_ref=f"signal:{error}")
    if raw.truncated:
        return make_finding("F003", "unreachable",
                            "body was truncated at a size limit; a partial page is not judged",
                            evidence_ref="signal:body_truncated", policy_key="limits.max_bytes")
    if raw.status is None:
        return None
    if raw.status not in contract.allowed_status:
        status_text = str(raw.status)
        if raw.status in (200, 201, 202, 204, 304) and 200 not in contract.allowed_status:
            from .models import ContractError
            raise ContractError("allowed_status omits 200 — contract typo", code="FS-C004",
                                where="$.allowed_status")
        if 500 <= raw.status <= 599:
            sub = "http_5xx"
        else:
            sub = status_findings.get(status_text, "http_unexpected")
        return make_finding("F003", sub, f"HTTP {raw.status} is not an allowed status",
                            evidence_ref=f"http:{raw.status}",
                            policy_key="signals.challenge_statuses")
    return None


def judge_signatures(raw: RawDoc, dom: Dom | None, contract: Contract,
                     signals: Signals, policy: Mapping[str, Any]
                     ) -> tuple[list[Finding], bool]:
    """**강신호만**(전송·경로·챌린지 스크립트·계약 마커). blocked=True면 추출하지 않는다."""
    findings: list[Finding] = []
    status_finding = _status_finding(raw, contract, policy)
    if status_finding is not None:
        findings.append(status_finding)
        if status_finding.exit is Exit.POLICY:
            return findings, True
    if raw.error or raw.truncated:
        return findings, True

    if _login_path(raw.final_url) and (raw.final_url or "") != (raw.source or ""):
        findings.append(make_finding(
            "F005", "login_redirect",
            f"redirected to a login path ({_url_path_tokens(raw.final_url)[-1] if _url_path_tokens(raw.final_url) else 'login'})",
            evidence_ref="signal:login_redirect"))
        return findings, True

    page = _raw_text(raw)
    lowered = page.lower()
    hard_markers = ("__cf_chl", "cf-browser-verification", "/cdn-cgi/challenge-platform/")
    soft_markers = ("checking your browser", "just a moment")
    if any(marker in lowered for marker in hard_markers) or (
            len(page) < 2000 and any(marker in lowered for marker in soft_markers)):
        findings.append(make_finding("F007", "cf_challenge",
                                     "Cloudflare/browser challenge script found in the response",
                                     evidence_ref="signal:cf_challenge"))
        return findings, True

    if dom is not None:
        refresh = str(dom.meta.get("refresh", ""))
        match = re.search(r"url\s*=\s*(\S+)", refresh, re.I)
        if match and _login_path(match.group(1)):
            findings.append(make_finding(
                "F005", "login_meta",
                "meta refresh points at a login path",
                evidence_ref="signal:login_meta"))
            return findings, True

    if dom is not None and contract.blocked_markers:
        text = _summarize_text(dom, int(P.get(policy, "limits.max_ngram_chars", 200000)))
        for marker in contract.blocked_markers:
            needle = normalize_text(marker).lower()
            if needle and needle in text.lower():
                findings.append(make_finding(
                    "F004", "marker", f"contract blocked marker found: {marker!r}",
                    evidence_ref="signal:contract_marker", policy_key="blocked_markers"))
                return findings, True
    return findings, bool(findings)


# ---------------------------------------------------------------------------
# 약신호 (§5.2 5 — D24)
# ---------------------------------------------------------------------------
def _has_password_input(dom: Dom) -> bool:
    for index, node in enumerate(dom.nodes):
        if node.tag != "input":
            continue
        if (node.attrs.get("type") or "").lower() != "password":
            continue
        skip = False
        parent = node.parent
        depth = 0
        while parent is not None and depth < 64:
            tag = dom.nodes[parent].tag
            if tag in ("pre", "code", "template", "noscript"):
                skip = True
                break
            parent = dom.nodes[parent].parent
            depth += 1
        if skip:
            continue
        parent = node.parent
        in_form = False
        depth = 0
        while parent is not None and depth < 64:
            if dom.nodes[parent].tag == "form":
                in_form = True
                break
            parent = dom.nodes[parent].parent
            depth += 1
        if not in_form:
            continue
        submit = False
        form_index = parent
        if form_index is not None:
            for descendant in _descendants(dom, form_index):
                other = dom.nodes[descendant]
                if other.tag == "button" or (
                        other.tag == "input" and (other.attrs.get("type") or "").lower()
                        in ("submit", "button")):
                    submit = True
                    break
                if other.tag == "input" and "type" not in other.attrs:
                    submit = True
                    break
        action = dom.nodes[form_index].attrs.get("action", "") if form_index is not None else ""
        if submit or _login_path(action):
            return True
    return False


def _descendants(dom: Dom, index: int) -> list[int]:
    out: list[int] = []
    stack = [index]
    while stack:
        current = stack.pop()
        out.append(current)
        stack.extend(reversed(dom.nodes[current].children))
    return out


def _captcha_signals(dom: Dom) -> list[str]:
    subs: list[str] = []
    for node in dom.nodes:
        if node.tag == "script":
            src = (node.attrs.get("src") or "").lower()
            if any(marker in src for marker in _CAPTCHA_SRC):
                if "captcha_script" not in subs:
                    subs.append("captcha_script")
        class_tokens = (node.attrs.get("class") or "").lower()
        ident = (node.attrs.get("id") or "").lower()
        for marker in _CAPTCHA_WIDGET:
            if marker in class_tokens or marker in ident:
                if "captcha_widget" not in subs:
                    subs.append("captcha_widget")
        if node.tag in ("div", "iframe") and any(
                marker in (node.attrs.get("src") or "").lower()
                for marker in _CAPTCHA_SRC):
            if "captcha_widget" not in subs:
                subs.append("captcha_widget")
    return subs


def _captcha_widget(dom: Dom) -> bool:
    return bool(_captcha_signals(dom))


def _marker_node(dom: Dom, needle: str) -> str:
    for index, node in enumerate(dom.nodes):
        if node.tag == "#text" and needle in node.text.lower():
            return f"node:{index}"
    return "signal:marker"


def _noscript_present(dom: Dom) -> bool:
    return any(node.tag == "noscript" for node in dom.nodes)


def judge_weak(raw: RawDoc, dom: Dom | None, contract: Contract, signals: Signals,
               policy: Mapping[str, Any], *, item_count: int, min_items: int
               ) -> tuple[list[Finding], list[str]]:
    """약신호. `item_count < min_items`일 때만 차단하고, 아니면 경고만 남긴다."""
    findings: list[Finding] = []
    warnings: list[str] = []
    if dom is None:
        return findings, warnings
    blocked = item_count < min_items
    text = _summarize_text(dom, int(P.get(policy, "limits.max_ngram_chars", 200000)))
    lowered = text.lower()
    short_text = len(text) < signals.min_text_for_marker

    def emit(code: str, sub: str, detail: str, key: str) -> None:
        if blocked:
            findings.append(make_finding(code, sub, detail, evidence_ref=f"signal:{sub}",
                                         policy_key=key))
        else:
            warnings.append(f"signal_seen:{sub}")

    if not short_text:
        for marker in signals.blocked:
            if marker and marker in lowered:
                emit("F004", "marker", f"blocked marker seen: {marker!r}", "signals.blocked")
                if findings and findings[-1].code == "F004":
                    findings[-1] = make_finding(
                        "F004", "marker", f"blocked marker seen: {marker!r}",
                        evidence_ref=_marker_node(dom, marker),
                        policy_key="signals.blocked")
                break
    if not short_text:
        for marker in signals.login:
            if marker and marker in lowered:
                emit("F005", "login_wall", f"login marker seen: {marker!r}", "signals.blocked")
                break
    if _has_password_input(dom):
        emit("F005", "password_input", "password form found on the page", "signals.blocked")
    login_tokens = _url_path_tokens(raw.final_url or raw.source)
    if raw.mode == "url" and any(token in LOGIN_TOKENS for token in login_tokens):
        emit("F005", "login_path", "requested path is a login page", "signals.blocked")
    for sub in _captcha_signals(dom):
        emit("F006", sub, f"captcha signal: {sub}", "signals.blocked")
    if not short_text:
        for marker in signals.captcha:
            if marker and marker in lowered:
                emit("F006", "captcha_text", f"captcha text seen: {marker!r}",
                     "signals.blocked")
                break
    raw_page = _raw_text(raw, 20000).lower()
    if _noscript_present(dom) and len(text) < 200 and (
            "javascript" in raw_page or "자바스크립트" in raw_page):
        emit("F007", "js_challenge", "noscript page asks for JavaScript",
             "signals.blocked")
    for marker in signals.challenge:
        if marker and marker in lowered and len(text) < 2000:
            emit("F007", "js_challenge" if marker != "reference #" else "akamai",
                 f"challenge text seen: {marker!r}", "signals.blocked")
            break
    if not short_text and len(text) < 2000 and any(
            marker in lowered for marker in ("access denied", "403 forbidden", "요청이 차단")):
        emit("F007", "access_denied", "small page says access denied", "signals.blocked")
    return findings, warnings


# ---------------------------------------------------------------------------
# 건수·필드·드리프트·값 (§5.2 6~9)
# ---------------------------------------------------------------------------
def _required_missing(item: Item, contract: Contract) -> list[str]:
    return [spec.name for spec in contract.required_fields
            if item.values.get(spec.name) is not None
            and item.values[spec.name].missing]


def check_counts(extract: ExtractResult, contract: Contract, ctx: RunContext,
                 policy: Mapping[str, Any], *, dom: Dom | None = None
                 ) -> tuple[list[Finding], bool]:
    """F001. 반환: (findings, empty_allowed)."""
    item_count = len(extract.items)
    if item_count >= contract.min_items:
        return [], False
    allowed = False
    if contract.allow_empty:
        limit = contract.empty_ok_max_streak
        if ctx.baseline.consecutive_empty + 1 <= limit:
            allowed = True
    if allowed:
        return [], True
    encoded = canonical_json({"items": item_count, "min": contract.min_items,
                              "anchor": extract.anchors.matched})
    detail = (f"min_items={contract.min_items}, got {item_count} "
              f"(anchor_count={extract.anchors.matched}, sha={sha256_hex(encoded)[:8]})")
    sub = "zero" if item_count == 0 else "below_min"
    if contract.allow_empty and item_count < contract.min_items:
        sub = "empty_streak"
    elif item_count == 0 and dom is not None:
        text = _summarize_text(dom).lower()
        if any(marker in text for marker in ("찾을 수 없", "not found", "삭제된 글",
                                             "404")):
            sub = "soft_404"
            detail = f"min_items={contract.min_items}, got 0 (page looks like a soft 404)"
    return [make_finding("F001", sub, detail, evidence_ref="anchor:" + (
        contract.item_anchor or "-"), policy_key="attention.empty_streak")], False


def check_fields(extract: ExtractResult, contract: Contract, ctx: RunContext,
                 policy: Mapping[str, Any]) -> list[Finding]:
    findings: list[Finding] = []
    items = extract.items
    if not items:
        return findings
    total = len(items)
    delta = float(P.get(policy, "drift.field_presence_delta", 0.25))
    for spec in contract.required_fields:
        missing = [item for item in items
                   if item.values.get(spec.name) is not None
                   and item.values[spec.name].missing]
        ratio = len(missing) / max(total, 1)
        if ratio > spec.allow_missing_ratio:
            sub = "all_items" if len(missing) == total else "some_items"
            first = missing[0]
            findings.append(make_finding(
                "F002", sub,
                f"required field {spec.name!r} missing in {len(missing)}/{total} items",
                field=spec.name, item_index=first.index,
                evidence_ref=f"item[{first.index}].{spec.name}"))
        if ctx.baseline.present and ctx.baseline.field_presence:
            before = ctx.baseline.field_presence.get(spec.name)
            if before is not None:
                now_ratio = 1.0 - ratio
                if before - now_ratio >= delta:
                    findings.append(make_finding(
                        "F002", "presence_drop",
                        f"field {spec.name!r} presence {before:.2f} -> {now_ratio:.2f}",
                        field=spec.name, evidence_ref=f"field:{spec.name}",
                        policy_key="drift.field_presence_delta"))
        if len(ctx.previous_runs) >= 3:
            streak = 0
            for run in ctx.previous_runs[:3]:
                values = run.values.get(spec.name, {})
                if values and all(value == "" for value in values.values()):
                    streak += 1
                else:
                    break
            if streak >= 3 and len(missing) > 0:
                findings.append(make_finding(
                    "F002", "field_streak",
                    f"field {spec.name!r} has been missing for {streak} runs",
                    field=spec.name, evidence_ref=f"field:{spec.name}"))
    return findings


def check_drift(extract: ExtractResult, contract: Contract, ctx: RunContext,
                policy: Mapping[str, Any]) -> list[Finding]:
    findings: list[Finding] = []
    base = ctx.baseline
    if extract.truncated_items:
        findings.append(make_finding(
            "F010", "too_many",
            f"items truncated at max_items={contract.max_items}",
            policy_key="limits.max_items"))
    elif len(extract.items) >= contract.min_items and \
            extract.anchors.matched > len(extract.items) * 3:
        findings.append(make_finding(
            "F010", "too_many_anchors",
            f"anchor_count={extract.anchors.matched} for {len(extract.items)} items"))
    if not base.present:
        return findings
    min_base = int(P.get(policy, "drift.min_baseline_items", 3))
    if base.item_count < min_base:
        return findings
    item_count = len(extract.items)
    metrics = drift_metrics(extract, base)
    if metrics.count_ratio is not None and metrics.count_ratio >= float(
            P.get(policy, "drift.count_ratio", 0.30)):
        delta = item_count - base.item_count
        findings.append(make_finding(
            "F008", "count",
            f"base={base.item_count} -> now={item_count} "
            f"({metrics.count_ratio * 100:.1f}%, {delta:+d})",
            evidence_ref="baseline:count", policy_key="drift.count_ratio"))
    if metrics.anchor_jaccard is not None and metrics.anchor_jaccard < float(
            P.get(policy, "drift.anchor_jaccard", 0.70)):
        lost = len(set(base.item_keys) - set(extract.anchors.item_keys))
        new = len(set(extract.anchors.item_keys) - set(base.item_keys))
        findings.append(make_finding(
            "F009", "anchor",
            f"jaccard={metrics.anchor_jaccard:.2f} lost {lost}, new {new}",
            evidence_ref="baseline:anchor", policy_key="drift.anchor_jaccard"))
    if metrics.structure_changed:
        if metrics.anchor_jaccard is not None and metrics.anchor_jaccard < 0.30:
            pass
        else:
            findings.append(make_finding(
                "F010", "structure", "structure hash differs from the baseline",
                evidence_ref="baseline:structure"))
    return findings


def _numeric(norm: str | None) -> float | None:
    if not norm or ":" not in norm:
        return None
    try:
        return float(norm.split(":", 1)[1])
    except ValueError:
        return None


def _baseline_stat(base: BaselineState, field: str, key: str, default: Any = None) -> Any:
    stats = base.value_stats.get(field) or {}
    return stats.get(key, default)


def check_values(extract: ExtractResult, contract: Contract, ctx: RunContext,
                 policy: Mapping[str, Any], signals: Signals | None = None
                 ) -> list[Finding]:
    findings: list[Finding] = []
    items = extract.items
    sentinels = set(P.get(policy, "values.zero_sentinels", [-1, 999999999, 9999999]))
    tolerance = float(P.get(policy, "values.range_tolerance", 0.02))
    jump_ratio = float(P.get(policy, "values.max_price_jump_ratio", 10.0))
    placeholders = set(signals.placeholder) if signals is not None else set()
    specs = contract.fields

    for item in items:
        for name, spec in specs.items():
            value: FieldValue | None = item.values.get(name)
            if value is None or value.absent:
                continue
            if spec.type == "money":
                numeric = _numeric(value.norm)
                if numeric is not None and numeric in sentinels:
                    findings.append(make_finding(
                        "F011", "sentinel", f"sentinel value {value.raw!r}",
                        field=name, item_index=item.index,
                        evidence_ref=f"item[{item.index}].{name}",
                        policy_key="values.zero_sentinels"))
                elif numeric is not None and numeric < 0:
                    findings.append(make_finding(
                        "F011", "negative", f"negative price {value.raw!r}",
                        field=name, item_index=item.index,
                        evidence_ref=f"item[{item.index}].{name}"))
                elif numeric is not None and numeric == 0 and spec.reject_zero:
                    findings.append(make_finding(
                        "F011", "zero", f"zero price ({value.raw})",
                        field=name, item_index=item.index,
                        evidence_ref=f"item[{item.index}].{name}",
                        policy_key="values.zero_sentinels"))
            elif spec.type == "number" and spec.reject_zero:
                numeric = _numeric(value.norm)
                if numeric is not None and numeric == 0:
                    findings.append(make_finding(
                        "F011", "zero", f"zero value ({value.raw})",
                        field=name, item_index=item.index,
                        evidence_ref=f"item[{item.index}].{name}"))
            if spec.type == "money" and value.unit:
                unit_currency = re.split(r"[(\[]", value.unit)[0]
                expected = (spec.currency or "").upper()
                if expected and unit_currency and unit_currency != expected:
                    findings.append(make_finding(
                        "F012", "mismatch",
                        f"currency {unit_currency} does not match contract {expected}",
                        field=name, item_index=item.index,
                        evidence_ref=f"item[{item.index}].{name}"))
                elif "(sep-inferred)" in value.unit:
                    findings.append(make_finding(
                        "F012", "inferred",
                        f"decimal separator inferred ({value.raw!r})",
                        field=name, item_index=item.index,
                        evidence_ref=f"item[{item.index}].{name}"))
                elif ctx.baseline.present and unit_currency == expected:
                    base_unit = _baseline_stat(ctx.baseline, name, "unit")
                    if base_unit and "assumed" not in str(base_unit) and "assumed" in value.unit:
                        findings.append(make_finding(
                            "F012", "missing",
                            f"currency marker disappeared (was {base_unit}, now {value.unit})",
                            field=name, item_index=item.index,
                            evidence_ref=f"item[{item.index}].{name}"))
            if spec.type in ("money", "number"):
                numeric = _numeric(value.norm)
                if numeric is not None:
                    if spec.min is not None and numeric < spec.min * (1 - tolerance):
                        findings.append(make_finding(
                            "F013", "below_min",
                            f"value {value.raw!r} is below min {spec.min}",
                            field=name, item_index=item.index,
                            evidence_ref=f"item[{item.index}].{name}",
                            policy_key="values.range_tolerance"))
                    if spec.max is not None and numeric > spec.max * (1 + tolerance):
                        findings.append(make_finding(
                            "F013", "above_max",
                            f"value {value.raw!r} is above max {spec.max}",
                            field=name, item_index=item.index,
                            evidence_ref=f"item[{item.index}].{name}",
                            policy_key="values.range_tolerance"))
                    previous = _baseline_stat(ctx.baseline, name, "last") \
                        if ctx.baseline.present else None
                    if previous:
                        try:
                            prev_value = float(previous)
                        except (TypeError, ValueError):
                            prev_value = 0.0
                        if prev_value > 0 and (numeric > prev_value * jump_ratio
                                               or numeric < prev_value / jump_ratio):
                            findings.append(make_finding(
                                "F013", "jump",
                                f"value jumped {prev_value:g} -> {numeric:g}",
                                field=name, item_index=item.index,
                                evidence_ref=f"item[{item.index}].{name}",
                                policy_key="values.max_price_jump_ratio"))
            if placeholders and value.raw is not None:
                if normalize_text(value.raw).lower() in placeholders:
                    findings.append(make_finding(
                        "F016", "placeholder",
                        f"placeholder text {value.raw!r}",
                        field=name, item_index=item.index,
                        evidence_ref=f"item[{item.index}].{name}",
                        policy_key="signals.placeholder_file"))

    findings.extend(_check_frozen(extract, contract, ctx, policy))
    findings.extend(_check_duplicates(extract, contract, policy))
    return findings


def _check_frozen(extract: ExtractResult, contract: Contract, ctx: RunContext,
                  policy: Mapping[str, Any]) -> list[Finding]:
    findings: list[Finding] = []
    if not ctx.baseline.present or not extract.items:
        return findings
    freeze_runs = int(P.get(policy, "values.freeze_runs", 4))
    min_distinct = int(P.get(policy, "values.min_distinct_for_freeze", 2))
    previous = list(ctx.previous_runs[:freeze_runs])
    if len(previous) < freeze_runs:
        return findings
    for spec in contract.fields.values():
        if not spec.expect_change:
            continue
        distinct = _baseline_stat(ctx.baseline, spec.name, "distinct")
        if distinct is None or int(distinct) < min_distinct:
            continue
        seen: list[str] = []
        comparable = True
        for item in extract.items:
            value = item.values.get(spec.name)
            if value is None or value.absent or value.norm is None:
                continue
            history = [run.values.get(spec.name, {}).get(item.key)
                       for run in previous]
            if any(entry is None for entry in history):
                comparable = False
                break
            if len(set(history + [value.norm])) != 1:
                comparable = False
                break
            seen.append(value.norm)
        if comparable and seen:
            same_content = all(run.same_content for run in previous)
            extra = " (page unchanged)" if same_content else ""
            findings.append(make_finding(
                "F014", "frozen",
                f"field {spec.name!r} unchanged for {freeze_runs} runs{extra}",
                field=spec.name, evidence_ref=f"field:{spec.name}",
                policy_key="values.freeze_runs"))
    return findings


def _check_duplicates(extract: ExtractResult, contract: Contract,
                      policy: Mapping[str, Any]) -> list[Finding]:
    findings: list[Finding] = []
    items = extract.items
    if len(items) < 2:
        return findings
    keys = [item.key for item in items]
    duplicates = sum(count - 1 for count in Counter(keys).values() if count > 1)
    ratio = duplicates / len(keys)
    threshold = float(P.get(policy, "values.duplicate_ratio", 0.5))
    if contract.record_key:
        return findings
    if ratio >= threshold:
        findings.append(make_finding(
            "F015", "duplicate_key",
            f"{duplicates} duplicate item keys ({ratio:.0%})",
            evidence_ref="anchor:keys", policy_key="values.duplicate_ratio"))
    required = [spec.name for spec in contract.required_fields]
    if required:
        signatures = {canonical_json({name: (item.values.get(name).norm if
                                             item.values.get(name) else None)
                                      for name in required}) for item in items}
        if len(signatures) == 1:
            findings.append(make_finding(
                "F015", "identical_items",
                "every item has identical required field values",
                evidence_ref="anchor:values"))
    return findings


def _check_stale(contract: Contract, ctx: RunContext, findings: Sequence[Finding]
                 ) -> Finding | None:
    if not findings:
        return None
    if not ctx.baseline.present or not ctx.baseline.last_ok_at:
        return None
    now = ctx.now or now_utc()
    hours = age_hours(ctx.baseline.last_ok_at, now)
    if hours is None:
        return None
    if hours > contract.max_age_hours:
        return make_finding(
            "F017", "stale",
            f"baseline is {hours:.1f}h old (max {contract.max_age_hours}h)",
            evidence_ref="baseline:last_ok_at", policy_key="max_age_hours")
    return None


# ---------------------------------------------------------------------------
# 판정 조립
# ---------------------------------------------------------------------------
def _apply_accept(findings: list[Finding], accept: Sequence[AcceptSpec]
                  ) -> list[Finding]:
    if not accept:
        return findings
    wanted = {spec.code: spec.reason for spec in accept}
    out: list[Finding] = []
    for finding in findings:
        if finding.code in wanted and finding.code in ACCEPTABLE and not finding.accepted:
            out.append(Finding(**{**{f: getattr(finding, f)
                                     for f in finding.__slots__},
                                  "accepted": True,
                                  "accept_reason": wanted[finding.code]}))
        else:
            out.append(finding)
    return out


def _metrics(extract: ExtractResult | None, contract: Contract, ctx: RunContext,
             *, item_count: int, anchor_count: int, count_ratio: float | None,
             anchor_jac: float | None, structure_changed: bool | None,
             consecutive_fail: int, consecutive_suspect: int,
             missing_by_field: Mapping[str, int], fields_present: int,
             fields_missing: int, truncated_findings: bool,
             truncated: bool) -> Metrics:
    now = ctx.now or now_utc()
    return Metrics(
        item_count=item_count, anchor_count=anchor_count,
        expected_min=contract.min_items,
        fields_required=len(contract.required_fields),
        fields_present=fields_present, fields_missing=fields_missing,
        missing_by_field=dict(missing_by_field),
        truncated=truncated,
        truncated_items=bool(extract.truncated_items) if extract else False,
        truncated_fields=bool(extract.truncated_fields) if extract else False,
        truncated_findings=truncated_findings,
        methods=dict(extract.methods) if extract else {},
        count_delta_ratio=count_ratio, anchor_jaccard=anchor_jac,
        structure_changed=structure_changed,
        consecutive_fail=consecutive_fail, consecutive_suspect=consecutive_suspect,
        last_ok_at=ctx.baseline.last_ok_at if ctx.baseline.present else None,
        baseline_age_hours=age_hours(ctx.baseline.last_ok_at, now)
        if ctx.baseline.present else None,
    )


def judge(extract: ExtractResult | None, raw: RawDoc, contract: Contract,
          ctx: RunContext, signals: Signals, policy: Mapping[str, Any],
          accept: Sequence[AcceptSpec] = (), strict_values: bool = False, *,
          dom: Dom | None = None, expect_sha256: str | None = None,
          expect_head_ok: bool = True, contract_sha_mismatch: bool = False,
          head_mismatch: bool = False) -> Report:
    """§5.2 고정 순서. 원장을 모른다(`ctx`로 받는다)."""
    findings: list[Finding] = []
    warnings: list[str] = list(raw.warnings)
    integrity = False

    # 0. INTEGRITY
    if expect_sha256 and raw.sha256 and expect_sha256.lower() != raw.sha256.lower():
        findings.append(make_finding(
            "F021", "body_sha", "body sha256 does not match --expect-sha256",
            evidence_ref="integrity:body_sha"))
        integrity = True
    if contract_sha_mismatch:
        findings.append(make_finding(
            "F021", "contract_sha", "contract sha256 differs from the registered contract",
            evidence_ref="integrity:contract_sha"))
        integrity = True
    if head_mismatch:
        findings.append(make_finding(
            "F021", "head_mismatch", "chain head does not match --expect-head",
            evidence_ref="integrity:head"))
        integrity = True
    elif not ctx.chain_ok:
        findings.append(make_finding(
            "F021", "chain_broken", "ledger chain verification failed",
            evidence_ref="integrity:chain", policy_key="limits.chain_verify_tail"))
        integrity = True

    strong, _blocked_strong = judge_signatures(raw, dom, contract, signals, policy)
    if extract is None:
        findings.extend(strong if strong else [])

    empty_allowed = False
    weak_warnings: list[str] = []
    missing_by_field: dict[str, int] = {}
    fields_present = 0
    fields_missing = 0
    truncated_findings = False
    count_ratio: float | None = None
    anchor_jac: float | None = None
    structure_changed: bool | None = None

    if extract is None:
        item_count = 0
        anchor_count = 0
    else:
        item_count = len(extract.items)
        anchor_count = extract.anchors.matched
        for spec in contract.required_fields:
            missing = sum(1 for item in extract.items
                          if item.values.get(spec.name) is not None
                          and item.values[spec.name].missing)
            present = len(extract.items) - missing
            fields_present += present
            fields_missing += missing
            if missing:
                missing_by_field[spec.name] = missing
        weak, weak_warnings = judge_weak(raw, dom, contract, signals, policy,
                                         item_count=item_count,
                                         min_items=contract.min_items)
        content_findings: list[Finding] = []
        if weak:
            content_findings.extend(weak)
        else:
            counts, empty_allowed = check_counts(extract, contract, ctx, policy, dom=dom)
            content_findings.extend(counts)
            if not counts:
                content_findings.extend(check_fields(extract, contract, ctx, policy))
                content_findings.extend(check_drift(extract, contract, ctx, policy))
            content_findings.extend(check_values(extract, contract, ctx, policy, signals))
            stale = _check_stale(contract, ctx, content_findings)
            if stale is not None:
                content_findings.append(stale)
        findings.extend(strong)
        findings.extend(content_findings)
        metrics_obj = drift_metrics(extract, ctx.baseline)
        count_ratio = metrics_obj.count_ratio
        anchor_jac = metrics_obj.anchor_jaccard
        structure_changed = metrics_obj.structure_changed

    max_findings = int(P.get(policy, "limits.max_findings", 300))
    if len(findings) > max_findings:
        truncated_findings = True
        findings = findings[:max_findings]

    accepted_findings = _apply_accept(findings, accept)
    exit_code, primary, codes = choose_exit(accepted_findings)
    verdict = verdict_for(int(exit_code))

    fail_set = {11, 12, 13, 14, 16}
    base = ctx.baseline
    if int(exit_code) in fail_set:
        consecutive_fail = base.consecutive_fail + 1
        consecutive_suspect = base.consecutive_suspect
    elif int(exit_code) == 15:
        consecutive_fail = base.consecutive_fail
        consecutive_suspect = base.consecutive_suspect + 1
    else:
        consecutive_fail = 0
        consecutive_suspect = 0

    now = ctx.now or now_utc()
    prior_age = age_hours(base.last_ok_at, now) if base.present else None
    needs_attention = bool(
        consecutive_fail >= int(P.get(policy, "attention.fail_streak", 3))
        or consecutive_suspect >= int(P.get(policy, "attention.suspect_streak", 5))
        or (prior_age is not None and prior_age > contract.max_age_hours))
    strict_failed = bool(strict_values and int(exit_code) == 15)

    metrics = _metrics(extract, contract, ctx, item_count=item_count,
                       anchor_count=anchor_count, count_ratio=count_ratio,
                       anchor_jac=anchor_jac, structure_changed=structure_changed,
                       consecutive_fail=consecutive_fail,
                       consecutive_suspect=consecutive_suspect,
                       missing_by_field=missing_by_field,
                       fields_present=fields_present, fields_missing=fields_missing,
                       truncated_findings=truncated_findings,
                       truncated=bool(raw.truncated))

    return Report(
        target="", contract=contract.label, exit=exit_code, verdict=verdict,
        primary_code=primary, codes=codes, findings=tuple(accepted_findings),
        metrics=metrics, warnings=tuple(dict.fromkeys(list(warnings) + weak_warnings)),
        needs_attention=needs_attention, strict_failed=strict_failed,
        empty_allowed=empty_allowed, integrity_blocked=integrity,
        error_code=None,
    )
