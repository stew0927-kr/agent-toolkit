"""Gate — run the three stages, decide the 4-value verdict (PLAN §7, §18.1/§18.8)."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from . import claims as claims_mod
from .contract import contract_check
from .crosscheck import build_sources, crosscheck_document
from .errors import (
    Issue,
    OutputGuardError,
    Severity,
    Stage,
    StageResult,
    Verdict,
    worst_status,
)
from .options import normalize
from .schema import validate_document
from .schemacompile import compile_schema

SCHEMA_CODES_BLOCKING = ("OG140", "OG141", "OG142", "OG143")


@dataclass
class CheckRequest:
    schema: object = None
    document: object = None
    source_text: object = None
    claims: object = None
    contract: object = None
    options: dict = field(default_factory=dict)
    name: str = "input"


def _coerce_schema(schema):
    if schema is None:
        raise OutputGuardError("OG404", "--schema가 필요합니다")
    if isinstance(schema, (dict, bool)):
        return schema
    from pathlib import Path

    if isinstance(schema, Path):
        from .jsonio import load_json_file

        return load_json_file(str(schema), name="schema")
    if isinstance(schema, bytes):
        from .jsonio import loads_strict

        return loads_strict(schema.decode("utf-8"), name="schema")
    if isinstance(schema, str):
        import os

        from .jsonio import load_json_file, loads_strict

        if os.path.exists(schema) and "\n" not in schema:
            return load_json_file(schema, name="schema")
        return loads_strict(schema, name="schema")
    if hasattr(schema, "read"):
        return _coerce_schema(schema.read())
    raise OutputGuardError("OG403", "스키마 형식을 알 수 없습니다")


def _coerce_document(document, name: str = "input"):
    if document is None:
        raise OutputGuardError("OG404", "--input이 필요합니다")
    if isinstance(document, (dict, list, int, float, bool)):
        return document
    from decimal import Decimal

    if isinstance(document, Decimal):
        return document
    if isinstance(document, bytes):
        from .jsonio import loads_strict

        return loads_strict(document.decode("utf-8"), name=name)
    if isinstance(document, str):
        import os

        from .jsonio import load_json_file, loads_strict

        if os.path.exists(document) and "\n" not in document:
            return load_json_file(document, name=name)
        return loads_strict(document, name=name)
    from pathlib import Path

    if isinstance(document, Path):
        from .jsonio import load_json_file

        return load_json_file(str(document), name=name)
    raise OutputGuardError("OG403", "입력 형식을 알 수 없습니다")


def _coerce_claims(claims, schema, document, options: dict):
    """Return (claims, source_label). M7: check defaults to require-claims."""
    if claims is None:
        mode = options.get("claims")
        if mode == "none":
            return [], "none"
        from_schema = claims_mod.claims_from_schema(schema) if isinstance(schema, dict) else []
        if from_schema:
            return from_schema, "x-og"
        if mode == "auto" or not options.get("require_claims"):
            return claims_mod.infer_claims(document, schema, options), "auto"
        raise OutputGuardError("OG404",
                               "claim 선언이 없습니다. --claims 파일 또는 x-og를 쓰세요"
                               "(check 기본은 --require-claims). 자동 추론은 --claims auto로 명시하세요.")
    if isinstance(claims, list) and all(hasattr(c, "kind") for c in claims):
        return claims, "file"
    if isinstance(claims, dict):
        return claims_mod.parse_claims(claims, origin="file"), "file"
    if isinstance(claims, str):
        from .jsonio import load_json_file

        return claims_mod.parse_claims(load_json_file(claims), origin="file"), "file"
    raise OutputGuardError("OG312", "claims 형식을 알 수 없습니다")


def decide(stages: dict, options: dict, *, review_reasons: list[str] | None = None) -> tuple[str, int, list, dict]:
    statuses = {stage: result.status for stage, result in stages.items()}
    if any(status == "error" for status in statuses.values()):
        return "ERROR", 50, [], {}
    schema_stage = stages.get(Stage.SCHEMA)
    if schema_stage is not None and any(schema_stage.has_code(code) for code in SCHEMA_CODES_BLOCKING):
        return "BLOCKED", 30, ["schema"], {}
    if statuses.get(Stage.SCHEMA) == "fail":
        return "BLOCKED", 20, ["schema"], {}
    blocking = [stage.value for stage in (Stage.VALUES, Stage.CONTRACT)
                if statuses.get(stage) == "fail"]
    if blocking:
        return "BLOCKED", 10, blocking, {}
    reasons = list(review_reasons or [])
    for stage, result in stages.items():
        for issue in result.issues:
            if issue.severity is Severity.REVIEW and issue.code not in reasons:
                reasons.append(issue.code)
    if reasons or any(status == "review" for status in statuses.values()):
        return "REVIEW", 11, [], {"required": True, "reasons": sorted(set(reasons))}
    if options.get("fail_on") == "warn" and any(status == "warn" for status in statuses.values()):
        return "BLOCKED", 10, [stage.value for stage in stages if stages[stage].status == "warn"], {}
    return "PASS", 0, [], {"required": False, "reasons": []}


def check(req: CheckRequest | None = None, **kwargs) -> Verdict:
    if req is None:
        req = CheckRequest(**kwargs)
    elif kwargs:
        raise OutputGuardError("OG405", "CheckRequest와 키워드 인자를 함께 쓸 수 없습니다")
    options = normalize(req.options)
    started = time.monotonic()
    stages: dict[Stage, StageResult] = {}
    review_reasons: list[str] = []
    if options.get("no_crosscheck") and not options.get("allow_incomplete"):
        raise OutputGuardError("OG405",
                               "--no-crosscheck에는 --allow-incomplete가 필요합니다(이중 잠금)")
    if options.get("require_contract") and not req.contract:
        raise OutputGuardError("OG404", "--require-contract인데 --contract가 없습니다")

    try:
        schema = _coerce_schema(req.schema)
        document = _coerce_document(req.document, req.name)
        compiled = compile_schema(schema, options)
        schema_issues = list(compiled.issues)
        if compiled.ok:
            schema_issues.extend(validate_document(compiled, document, options).issues)
            schema_stats = {"nodes": len(str(document)) and _count_nodes(document)}
        else:
            schema_stats = {"nodes": 0}
        stages[Stage.SCHEMA] = StageResult.make(Stage.SCHEMA, schema_issues, schema_stats)
        # M7: --stop-on-first — 1단 실패면 2·3단을 실행하지 않는다(정보 수집보다 중단이 목적일 때).
        stop_after_schema = bool(options.get("stop_on_first")) and stages[Stage.SCHEMA].status == "fail"

        # ---------------- values
        if stop_after_schema:
            stages[Stage.VALUES] = StageResult.skipped(Stage.VALUES, "stop_on_first")
        elif options.get("no_crosscheck"):
            stages[Stage.VALUES] = StageResult.skipped(Stage.VALUES, "no_crosscheck")
            stages[Stage.VALUES].issues.append(Issue(
                code="W2_SKIPPED_BY_FLAG", stage=Stage.VALUES, severity=Severity.REVIEW,
                pointer="", message="--no-crosscheck로 2단(값 대조)을 생략했습니다. PASS가 될 수 없습니다.",
                hint="게이트에서는 이 플래그를 쓰지 마세요.",
            ))
            review_reasons.append("W2_SKIPPED_BY_FLAG")
        else:
            if req.source_text is None:
                raise OutputGuardError("OG404", "2단에는 --source가 필요합니다")
            claim_list, claim_source = _coerce_claims(req.claims, schema, document, options)
            options["claim_source"] = claim_source
            sources = build_sources(req.source_text, options)
            if not sources:
                raise OutputGuardError("OG404", "원문이 비었습니다")
            values_result = crosscheck_document(document, claim_list, sources, options)
            values_result.stats["claims_source"] = claim_source
            fallbacks = [
                enc
                for enc in (options.get("_encoding_used") or [])
                if enc not in ("utf-8", "utf-8-sig")
            ]
            if fallbacks:
                # A cp949 guess can turn mojibake into a "match"; make the
                # guessed encoding visible instead of silent.
                values_result.issues.append(
                    Issue(
                        code="W_ENCODING_FALLBACK",
                        stage=Stage.VALUES,
                        severity=Severity.REVIEW,
                        pointer="",
                        message=f"UTF-8이 아니라 {', '.join(fallbacks)}로 추정해 읽었습니다 — 값 대조가 왜곡될 수 있습니다.",
                        hint="--encoding으로 인코딩을 명시하세요.",
                    )
                )
                values_result.status = worst_status(values_result.issues)
            if claim_source == "auto":
                values_result.stats["claims_source"] = "auto"
            stages[Stage.VALUES] = values_result

        # ---------------- contract
        if req.contract and not stop_after_schema:
            stages[Stage.CONTRACT] = contract_check(document=document, contract=req.contract,
                                                   options=options)
        else:
            stages[Stage.CONTRACT] = StageResult.skipped(Stage.CONTRACT, "no_contract")
    except OutputGuardError:
        raise
    except Exception as exc:  # noqa: BLE001 - internal errors must never become PASS
        stages[Stage.SCHEMA] = StageResult(
            status="error",
            stage=Stage.SCHEMA,
            issues=[Issue(code="OG501", stage=Stage.SCHEMA, severity=Severity.ERROR,
                          message=f"내부 예외: {type(exc).__name__}: {exc}",
                          hint="버그를 보고하세요.")],
            stats={},
        )
        verdict = Verdict(decision="ERROR", exit_code=50, stages=stages,
                          blocked_by=[], review={"required": False, "reasons": []},
                          stats={"duration_ms": int((time.monotonic() - started) * 1000)})
        return verdict

    # M7: --max-issues — 상한을 넘으면 리포트를 잘라 보여주는 것으로 끝내지 않고 OG406으로 차단한다.
    limit = int(options.get("max_issues") if options.get("max_issues") is not None else 200)
    total_issues = sum(len(result.issues) for result in stages.values())
    if total_issues > limit and not any(result.status == "error" for result in stages.values()):
        schema_stage = stages.get(Stage.SCHEMA)
        if schema_stage is not None:
            schema_stage.issues.append(Issue(
                code="OG406", stage=Stage.SCHEMA, severity=Severity.ERROR, pointer="",
                message=f"이슈가 {total_issues}건으로 상한(--max-issues {limit})을 넘었습니다.",
                hint="입력/원문을 나누거나 상한을 조정하세요. 상한 초과는 통과가 아닙니다.",
                evidence={"issues": total_issues, "max_issues": limit},
            ))
            schema_stage.status = worst_status(schema_stage.issues)

    decision, exit_code, blocked_by, review = decide(stages, options, review_reasons=review_reasons)
    if not review:
        review = {"required": decision == "REVIEW", "reasons": []}
    stats = {
        "duration_ms": int((time.monotonic() - started) * 1000),
        "source_bytes": len(req.source_text.encode("utf-8")) if isinstance(req.source_text, str) else 0,
    }
    return Verdict(decision=decision, exit_code=exit_code, stages=stages,
                   blocked_by=blocked_by, review=review, stats=stats)


def _count_nodes(document) -> int:
    count = 0
    stack = [document]
    while stack:
        node = stack.pop()
        count += 1
        if isinstance(node, dict):
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return count
