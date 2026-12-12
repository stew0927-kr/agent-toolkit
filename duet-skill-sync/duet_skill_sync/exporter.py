"""대상 4종 렌더·예산·리다크션·결정성 (§7)."""
from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from . import parser as parser_mod
from . import text as text_mod
from .errors import InputError, PolicyError
from .models import (
    Channel, ExportFormat, ExportOptions, ExportResult, ExportUnit, GateMode,
    LintResult, Policy, Severity, SkillDoc, Surface, Target, UnitKind,
)

LOCAL_STEP_MARKER = "> (로컬 전용 단계 제거됨 — 사람이 수행)"
MISSING = "(미지정 — 확인 필요)"

SECTION_TRIGGER = ("언제", "트리거", "when to use")
SECTION_INPUT = ("입력", "범위", "소스", "input")
SECTION_STEPS = ("절차", "하는 일", "단계", "steps")
SECTION_OUTPUT = ("산출물", "출력", "output")
SECTION_DONE = ("완료 기준", "done")
SECTION_REFUSAL = ("하지 않는 일", "거부", "refusal", "금지")


def _find_section(parsed, tokens: Sequence[str]):
    for sec in parsed.sections:
        low = sec.title.replace(" ", "").casefold()
        if any(tok.replace(" ", "").casefold() in low for tok in tokens):
            return sec
    return None


def _section_lines(parsed, tokens: Sequence[str]) -> list[str]:
    sec = _find_section(parsed, tokens)
    if sec is None:
        return []
    out = []
    for line in parsed.doc.lines[sec.line: sec.end_line]:
        if line.strip():
            out.append(line.strip())
    return out


def _section_paragraph(parsed, tokens: Sequence[str]) -> str:
    lines = _section_lines(parsed, tokens)
    return text_mod.join_blocks(lines)


def _unordered(lines: Sequence[str]) -> list[str]:
    out = []
    for line in lines:
        if line.startswith(("- ", "* ", "+ ")):
            out.append(line[2:].strip())
        else:
            out.append(line.strip())
    return [item for item in out if item]


def refusal_lines(surface: Surface, *, policy: Policy) -> tuple[str, ...]:
    collected: list[str] = []
    for channel in surface.channels:
        collected.extend(channel.refusal)
    for doc_rule in surface.rules:
        if doc_rule.kind != "refusal":
            continue
        for line in doc_rule.parsed.doc.lines:
            if line.startswith(("- ", "* ", "+ ")):
                collected.append(line[2:].strip())
    for doc in surface.main_files:
        parsed = parser_mod.parse_doc(doc)
        sec = _find_section(parsed, SECTION_REFUSAL)
        if sec is None:
            continue
        for line in doc.lines[sec.line: sec.end_line]:
            if line.startswith(("- ", "* ", "+ ")):
                collected.append(line[2:].strip())
    out: list[str] = []
    seen: set[str] = set()
    for item in collected:
        if _is_local_only(item):
            continue
        key = text_mod.compare_norm(item)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(text_mod.truncate(item, 80))
        if len(out) >= 9:
            break
    return tuple(out)


def approval_lines(surface: Surface, *, policy: Policy) -> tuple[str, ...]:
    collected: list[str] = []
    for doc_rule in surface.rules:
        if doc_rule.kind != "approval":
            continue
        for line in doc_rule.parsed.doc.lines:
            if line.startswith(("- ", "* ", "+ ")):
                collected.append(line[2:].strip())
    for ch in surface.channels:
        collected.extend(ch.approvals)
    out: list[str] = []
    seen: set[str] = set()
    for item in collected:
        key = text_mod.compare_norm(item)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(text_mod.truncate(item, 80))
        if len(out) >= 5:
            break
    return tuple(out)


LOCAL_TOKENS = ("Bash", ".claude/", "~/", "C:\\Users", "/home/", "/Users/",
                "subprocess", "os.system", "git push", "git commit", "python -m",
                ".mcp.json", ".venv/")


def _is_local_only(line: str) -> bool:
    return any(tok in line for tok in LOCAL_TOKENS)


def duet_ready_block(skill: SkillDoc, surface: Surface, *, policy: Policy) -> list[str]:
    meta = skill.frontmatter
    lines = ["metadata:", "  duet_ready: true",
             f"  default_action: {meta.get('default_action') or 'draft'}",
             f"  requires_approval: {meta.get('requires_approval') or 'send'}",
             "  cite_sources: " + ("true" if meta.get("cite_sources") is not False else "false"),
             f"  brief_length: \"{meta.get('brief_length') or '5 lines'}\""]
    if meta.get("cadence"):
        lines.append(f"  cadence: \"{meta.get('cadence')}\"")
    lines.append(f"  source_of_truth: {skill.doc.rel_path}")
    return lines


def render_skill(skill: SkillDoc, target: Target, *, surface: Surface,
                 policy: Policy) -> str:
    parsed = skill.parsed
    title = ""
    for sec in parsed.sections:
        if sec.level == 1:
            title = sec.title
            break
    if not title:
        title = skill.name
    trigger_lines = _section_lines(parsed, SECTION_TRIGGER)
    cadence = skill.frontmatter.get("cadence")
    trigger_parts = []
    if cadence:
        trigger_parts.append(f"주기: {cadence}.")
    trigger_parts.extend(text_mod.join_blocks(trigger_lines).split("\n") if trigger_lines else [])
    trigger = "\n".join(p for p in trigger_parts if p.strip()) or MISSING
    inputs = _unordered(_section_lines(parsed, SECTION_INPUT))
    if not inputs:
        for ch in surface.channels:
            if skill.name in ch.skills and ch.sources:
                inputs = list(ch.sources)
                break
    input_lines = "\n".join(f"- {item}" for item in inputs) if inputs else f"- {MISSING}"
    step_lines = _ordered_steps(parsed)
    output_sec = _unordered(_section_lines(parsed, SECTION_OUTPUT))
    done_sec = _section_paragraph(parsed, SECTION_DONE)
    done_when = skill.frontmatter.get("done_when") or done_sec
    brief = skill.frontmatter.get("brief_length")
    output_desc = MISSING
    cap_desc = MISSING
    for item in output_sec:
        low = item.casefold()
        if low.startswith("형식") or low.startswith("format"):
            output_desc = item.split(":", 1)[-1].strip() if ":" in item else item
        elif low.startswith("상한") or low.startswith("cap"):
            cap_desc = item.split(":", 1)[-1].strip() if ":" in item else item
    if output_desc == MISSING and output_sec:
        output_desc = output_sec[0]
    if brief:
        cap_desc = f"{brief}줄"
    refusals = list(refusal_lines(surface, policy=policy))
    if not refusals:
        raise PolicyError("DSS-P001", detail="거부 목록 없음(L007)")
    refusal_block = "\n".join(f"- {item}" for item in refusals)
    out: list[str] = [
        "---",
        f"name: {skill.name}",
        f"description: {skill.description}",
    ]
    out.extend(duet_ready_block(skill, surface, policy=policy))
    out.extend(["---", "", f"# {title}", "", "## 언제 쓰나", trigger, "",
                "## 입력 범위", input_lines, "", "## 하는 일"])
    out.extend(step_lines)
    out.extend(["", "## 산출물", f"- 형식: {output_desc}", f"- 상한: {cap_desc}", "",
                "## 완료 기준", done_when or MISSING, "", "## 하지 않는 일"])
    out.append(refusal_block)
    out.extend(["", "## 보고",
                "바뀐 것 / 막힌 것 / 내 결정이 필요한 것 3줄. 항목은 5개를 넘기지 않는다.",
                "바뀐 것이 없으면 \"변화 없음\" 한 줄로 끝낸다. 모든 주장에 출처(링크·파일 경로·커밋 SHA)를 붙이고,",
                "없으면 '미확인'으로 쓴다.", ""])
    return "\n".join(out)


def _ordered_steps(parsed) -> list[str]:
    lines = _section_lines(parsed, SECTION_STEPS)
    out: list[str] = []
    removed = False
    counter = 0
    for line in lines:
        if _is_local_only(line):
            removed = True
            continue
        if line.startswith(("- ", "* ", "+ ")):
            out.append(line)
        elif line[:2].rstrip(".").isdigit():
            out.append(line)
        else:
            out.append(f"- {line}")
    if removed:
        out.append(LOCAL_STEP_MARKER)
    if not out:
        return [f"- {MISSING}"]
    return out


def render_memory_block(surface: Surface, target: Target, *, policy: Policy) -> str:
    units = parser_mod.memory_units(surface)
    if not units:
        return ""
    body = text_mod.normalize_text(units[0].text)
    max_lines = int(policy.get("budget.memory_max_lines", 12))
    kept: list[str] = []
    for line in body.split("\n"):
        piece = line.strip()
        if not piece or piece.startswith("#"):
            continue
        if _contains_period(piece):
            continue
        if piece.startswith(("- ", "* ", "+ ")):
            piece = piece[2:].strip()
        kept.append(piece)
    text = text_mod.normalize_text("\n".join(kept))
    enforce_budget(text, max_chars=int(policy.get("budget.memory_max_chars", 1200)),
                   max_lines=max_lines, label="memory")
    return text


PERIOD_TOKENS = ("매일", "매주", "매월", "매시간", "수시로", "주기적으로", "분마다",
                 "시간마다", "hourly", "매년", "정기 점검", "정기 보고", "루틴")


def _contains_period(line: str) -> bool:
    low = line.casefold()
    return any(tok.casefold() in low for tok in PERIOD_TOKENS)


def render_channel(channel: Channel, surface: Surface, *, policy: Policy) -> str:
    rules = list(channel.raw_rules)
    if not rules:
        for name in channel.skills:
            try:
                skill = surface.skill(name)
            except InputError:
                continue
            summary = _section_paragraph(skill.parsed, SECTION_STEPS)
            first = text_mod.first_line(summary)
            if first:
                rules.append(first.lstrip("-*+ "))
    refusals = list(channel.refusal) or list(refusal_lines(surface, policy=policy))
    if not refusals:
        raise PolicyError("DSS-P001", detail="거부 목록 없음(L007)")
    approvals = list(channel.approvals) or list(approval_lines(surface, policy=policy))
    out = [f"이 채널은 {channel.purpose} 전용이야. 규칙:"]
    for rule in rules:
        out.append(f"- {rule}")
    if channel.cadence:
        out.append(f"- 주기는 {channel.cadence}. 바뀐 것이 없으면 \"변화 없음\" 한 줄로 끝내.")
    if channel.output:
        out.append(f"- 산출물은 {channel.output}. 항목은 5개를 넘기지 마.")
    out.append("- 모든 주장에 출처(링크·파일 경로·커밋 SHA)를 붙이고, 없으면 '미확인'으로 써.")
    out.append("주 소스: " + (", ".join(channel.sources) if channel.sources else MISSING))
    out.append("하지 않는 일:")
    if refusals:
        for item in refusals:
            out.append(f"- {item}")
    else:
        out.append(f"- {MISSING}")
    out.append("승인: " + (", ".join(approvals) if approvals else MISSING))
    return "\n".join(out)


def render_ruleblock(surface: Surface, target: Target, *, policy: Policy) -> str:
    if target is Target.PICKLE:
        refusals = refusal_lines(surface, policy=policy)
        if not refusals:
            raise PolicyError("DSS-P001", detail="거부 목록 없음(L007)")
        limit = int(policy.get("budget.pickle_refusal_max", 9))
        if len(refusals) > limit:
            raise PolicyError("DSS-P002", detail=f"pickle refusals {len(refusals)} > {limit}")
        joined = "·".join(refusals)
        return "\n".join([
            "[상임 규칙]",
            f"- 거부: {joined}",
            "- 보고: 바뀐 것/막힌 것/결정 필요 3줄, 항목 5개 상한, 변화 없으면 한 줄.",
            "- 증거: 파일 경로·커밋 SHA·URL로 확인. 없으면 '미확인'. 태스크 소멸 ≠ 완료.",
            "- 범위: 시키지 않은 일 추가 금지, 새 채널·루틴은 제안만.",
            "- 강조어(MUST/IMPORTANT)·매단계 리뷰 금지. 완료 기준만.",
        ])
    refusals = refusal_lines(surface, policy=policy)
    if not refusals:
        raise PolicyError("DSS-P001", detail="거부 목록 없음(L007)")
    memory_lines = _muse_memory(surface, policy)
    skills = ", ".join(sorted(s.name for s in surface.skills)) or MISSING
    out = ["[규칙]", "사거나 보내기 전에 나에게 물어봐."]
    out.append(f"- {refusals[0]}")
    out.append("- 결제·구매·예약·발송·삭제·서명은 내 승인 후에만.")
    out.append("- 보고는 3줄(바뀐 것/막힌 것/결정 필요), 항목 5개 상한.")
    out.append("- 모든 주장에 출처를 붙이고, 없으면 '미확인'.")
    out.append("")
    out.append("[기억]")
    if memory_lines:
        out.extend(f"- {line}" for line in memory_lines)
    else:
        out.append(f"- {MISSING}")
    out.append("")
    out.append("[스킬]")
    out.append(f"쓰는 것만: {skills}")
    return "\n".join(out)


def _muse_memory(surface: Surface, policy: Policy) -> list[str]:
    units = parser_mod.memory_units(surface)
    if not units:
        return []
    out = []
    for line in text_mod.normalize_text(units[0].text).split("\n"):
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("-"):
            if line.startswith("- "):
                line = line[2:].strip()
            else:
                continue
        if _contains_period(line):
            continue
        out.append(text_mod.truncate(line, 80))
        if len(out) >= 4:
            break
    return out


def enforce_budget(text: str, *, max_chars: int, max_lines: int, label: str) -> None:
    chars = len(text)
    lines = len(text.splitlines())
    if chars > max_chars:
        raise PolicyError("DSS-P002", detail=f"{label}: {chars} > {max_chars} chars")
    if lines > max_lines:
        raise PolicyError("DSS-P002", detail=f"{label}: {lines} > {max_lines} lines")


def guard_controls(text: str, *, strip: bool) -> tuple[str, int]:
    cleaned, count = text_mod.strip_controls(text)
    if count and not strip:
        raise PolicyError("DSS-P004", detail=f"{count} control characters")
    return cleaned, count


def finalize(text: str, *, options: ExportOptions, policy: Policy) -> tuple[str, int, int]:
    out = text_mod.normalize_text(text)
    out, controls = guard_controls(out, strip=options.strip_controls)
    redactions = 0
    if options.redact_secrets:
        out, redactions = text_mod.redact_secrets(out, text_mod.secret_patterns(policy))
    return out, controls, redactions


def _budget(target: Target, policy: Policy) -> tuple[int, int]:
    if target is Target.CLAUDE_AI:
        return (int(policy.get("budget.skill_max_chars", 9000)),
                int(policy.get("budget.skill_max_lines", 300)))
    if target is Target.DUET_CHANNEL:
        return (int(policy.get("budget.channel_max_chars", 6000)),
                int(policy.get("budget.channel_max_lines", 120)))
    if target is Target.PICKLE:
        return (int(policy.get("budget.pickle_max_chars", 1200)),
                int(policy.get("budget.pickle_max_lines", 8)))
    return (int(policy.get("budget.muse_max_chars", 2000)),
            int(policy.get("budget.muse_max_lines", 24)))


def build_units(surface: Surface, target: Target, *, options: ExportOptions,
                policy: Policy,
                counts: list[tuple[int, int]] | None = None) -> tuple[ExportUnit, ...]:
    units: list[parser_mod.Unit] = []
    if target is Target.CLAUDE_AI:
        selected = list(parser_mod.skill_units(surface))
        if options.skills:
            wanted = {name.casefold() for name in options.skills}
            selected = [u for u in selected if u.key.casefold() in wanted]
        units = selected
    elif target is Target.DUET_CHANNEL:
        if surface.duet is None or not surface.channels:
            raise InputError("DSS-E013", detail="duet-channel")
        channels = list(surface.channels)
        if options.channel:
            channels = [c for c in channels if c.name == options.channel]
            if not channels:
                raise InputError("DSS-E013", detail=options.channel)
        for ch in channels:
            parser_unit = None
            for unit in parser_mod.channel_units(surface):
                if unit.key == ch.name:
                    parser_unit = unit
            if parser_unit is None:  # pragma: no cover
                continue
            units.append(parser_unit)
    else:
        blocks = parser_mod.ruleblock_units(surface)
        if not blocks:
            raise InputError("DSS-E013", detail=str(target))
        unit = blocks[0]
        if target is Target.MUSE:
            unit = parser_mod.Unit(kind=unit.kind, key="muse-rules", file_path=unit.file_path,
                                   text=unit.text, parsed=unit.parsed, sources=unit.sources,
                                   ranges=unit.ranges)
        units.append(unit)
    max_chars, max_lines = _budget(target, policy)
    out: list[ExportUnit] = []
    for unit in units:
        if target is Target.CLAUDE_AI:
            skill = surface.skill(unit.key)
            body = render_skill(skill, target, surface=surface, policy=policy)
            source_rel = skill.doc.rel_path
        elif target is Target.DUET_CHANNEL:
            channel = surface.channel(unit.key)
            body = render_channel(channel, surface, policy=policy)
            source_rel = "duet.yaml"
        else:
            body = render_ruleblock(surface, target, policy=policy)
            source_rel = unit.file_path
        text, _controls, _redactions = finalize(body, options=options, policy=policy)
        if counts is not None:
            counts.append((_controls, _redactions))
        enforce_budget(text, max_chars=max_chars, max_lines=max_lines,
                       label=f"{target}/{unit.key}")
        out.append(ExportUnit(
            unit_kind=unit.kind, unit_key=unit.key, target=target,
            source_rel_path=source_rel,
            sources_hash=text_mod.hash_sources(unit.sources),
            text=text, chars=len(text), lines=len(text.splitlines()),
            sha256=text_mod.sha256_hex(text),
        ))
    return tuple(out)


def _render_memory_unit(surface: Surface, target: Target, policy: Policy,
                        options: ExportOptions) -> ExportUnit | None:
    body = render_memory_block(surface, target, policy=policy)
    if not body:
        return None
    text, _c, _r = finalize(body, options=options, policy=policy)
    enforce_budget(text, max_chars=int(policy.get("budget.memory_max_chars", 1200)),
                   max_lines=int(policy.get("budget.memory_max_lines", 12)), label="memory")
    sources = tuple((d.rel_path, d.sha256) for d in surface.memory_docs)
    return ExportUnit(unit_kind=UnitKind.MEMORY, unit_key="memory-block", target=target,
                      source_rel_path=None,
                      sources_hash=text_mod.hash_sources(sources),
                      text=text, chars=len(text), lines=len(text.splitlines()),
                      sha256=text_mod.sha256_hex(text))


def compose_text(units: Sequence[ExportUnit], *, target: Target,
                 fmt: ExportFormat) -> str:
    if fmt is ExportFormat.JSON:
        payload = {"units": [{"unit_kind": str(u.unit_kind), "unit_key": u.unit_key,
                              "target": str(u.target), "chars": u.chars,
                              "lines": u.lines, "sha256": u.sha256,
                              "text": u.text} for u in units]}
        return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    blocks = [u.text.rstrip("\n") for u in units]
    return "\n\n".join(blocks) + "\n" if blocks else ""


def binding_sha(text: str) -> str:
    return text_mod.sha256_hex(text_mod.normalize_text(text))


def lint_gate_passed(lint: LintResult, mode: GateMode) -> bool:
    if mode is GateMode.OFF:
        return True
    if mode is GateMode.ERROR:
        return lint.summary.errors == 0
    return (lint.summary.errors + lint.summary.warnings) == 0


def export_id_for(target: Target, text_sha256: str, snapshot_id: str, run_id: str) -> str:
    return "exp-" + text_mod.sha256_hex(f"{target}{text_sha256}{snapshot_id}{run_id}")[:16]


def export(surface: Surface, options: ExportOptions, *, policy: Policy,
           lint: LintResult, now: int, run_id: str = "") -> ExportResult:
    if options.target is Target.DUET_CHANNEL and (surface.duet is None
                                                  or not surface.channels):
        raise InputError("DSS-E013", detail="duet-channel")
    if not lint_gate_passed(lint, options.lint_gate):
        reason = (f"린트 ERROR {lint.summary.errors}건" if lint.summary.errors
                  else f"린트 WARN {lint.summary.warnings}건")
        return ExportResult(
            target=options.target, units=(), text="", text_sha256=text_mod.sha256_hex(""),
            chars=0, lines=0, redactions=0, controls_removed=0, blocked=True,
            block_reason=reason, lint=lint,
            export_id=export_id_for(options.target, text_mod.sha256_hex(""),
                                    lint.snapshot_id, run_id))
    per_unit: list[tuple[int, int]] = []
    units = list(build_units(surface, options.target, options=options, policy=policy,
                             counts=per_unit))
    if not units:
        raise InputError("DSS-E013", detail=f"no units for {options.target}")
    controls = sum(c for c, _r in per_unit)
    redactions = sum(r for _c, r in per_unit)
    finalized = list(units)
    body = compose_text(finalized, target=options.target, fmt=options.fmt)
    body, c2, r2 = finalize(body, options=options, policy=policy)
    controls += c2
    redactions += r2
    overall_chars = (options.max_chars if options.max_chars is not None
                     else int(policy.get("budget.export_max_chars", 20000)))
    overall_lines = int(policy.get("budget.export_max_lines", 400))
    enforce_budget(body, max_chars=overall_chars, max_lines=overall_lines, label="export")
    text_sha = text_mod.sha256_hex(body)
    return ExportResult(
        target=options.target, units=tuple(finalized), text=body, text_sha256=text_sha,
        chars=len(body), lines=len(body.splitlines()), redactions=redactions,
        controls_removed=controls, blocked=False, block_reason=None, lint=lint,
        export_id=export_id_for(options.target, text_sha, lint.snapshot_id, run_id))


def compose_json(result: ExportResult, *, include_text: bool) -> Mapping[str, Any]:
    units = []
    for unit in result.units:
        entry = {
            "unit_kind": str(unit.unit_kind), "unit_key": unit.unit_key,
            "target": str(unit.target), "source_rel_path": unit.source_rel_path,
            "sources_hash": unit.sources_hash, "export_sha256": unit.sha256,
            "chars": unit.chars, "lines": unit.lines,
        }
        if include_text:
            entry["text"] = unit.text
        units.append(entry)
    return {
        "schema": "dss-export/1",
        "export_id": result.export_id,
        "target": str(result.target),
        "format": "text",
        "chars": result.chars,
        "lines": result.lines,
        "text_sha256": result.text_sha256,
        "redactions": result.redactions,
        "controls_removed": result.controls_removed,
        "blocked": result.blocked,
        "block_reason": result.block_reason,
        "lint": {"errors": result.lint.summary.errors,
                 "warnings": result.lint.summary.warnings,
                 "infos": result.lint.summary.infos,
                 "waived": result.lint.summary.waived},
        "units": units,
    }
