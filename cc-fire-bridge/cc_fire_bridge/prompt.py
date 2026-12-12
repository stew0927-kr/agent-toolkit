"""프롬프트 조립 (결정적, L3)."""

from __future__ import annotations

import re

from . import money
from .errors import CfbError
from .models import FORBIDDEN_VOCAB, MAX_PROMPT_BYTES, Prompt, Task
from .text import normalize_text, sha256_hex

_TAG_KO = {"pay": "결제", "send": "발송", "delete": "삭제", "sign": "서명"}

_EN_BOUNDARY = re.compile(r"\b")


def _tag_label(tag: str) -> str:
    ko = _TAG_KO.get(tag)
    return f"{tag}({ko})" if ko else tag


def forbidden_scan(text: str) -> tuple[str, ...]:
    """경고 전용 어휘 스캔. 발견된 태그 이름을 돌려준다."""
    lowered = text.lower()
    found = []
    for tag, words in FORBIDDEN_VOCAB.items():
        for word in words:
            needle = word.lower()
            if needle.isascii() and needle.replace(" ", "").isalpha():
                if re.search(r"\b" + re.escape(needle) + r"\b", lowered):
                    found.append(tag)
                    break
            else:
                if needle in lowered:
                    found.append(tag)
                    break
    return tuple(found)


def template(task: Task, *, head: str, max_cost_micros: int) -> str:
    lines: list[str] = []
    lines.append(f"# 작업 {task.task_id}: {task.title}")
    lines.append("")
    if head:
        lines.append(f"저장소 HEAD: {head}")
    lines.append(f"비용 상한: ${money.format_micros(max_cost_micros)}")
    lines.append("")
    lines.append("## 요청")
    lines.append("")
    lines.append(task.prompt.rstrip("\n"))
    lines.append("")
    lines.append("## 수용 기준")
    lines.append("")
    lines.append("아래 항목을 모두 만족해야 한다. 만족하지 못한 항목이 있으면 그 사실을 보고에 적는다.")
    for crit in task.acceptance:
        lines.append(f"- [{crit.id}] {crit.text}")
    lines.append("")
    lines.append("## 금지")
    lines.append("")
    if task.forbidden_tags:
        labels = ", ".join(_tag_label(tag) for tag in task.forbidden_tags)
        lines.append(f"- 다음 동작은 하지 않는다: {labels}. 필요하면 멈추고 보고한다.")
    else:
        lines.append("- 이 작업은 파일 읽기·분석·수정까지만 한다. "
                     "커밋·푸시·발송·결제·삭제·서명은 하지 않는다.")
    lines.append("- 저장소 밖 파일을 수정하지 않는다.")
    lines.append("- 비밀값(토큰·키)을 출력에 쓰지 않는다.")
    lines.append("")
    lines.append("## 보고")
    lines.append("")
    lines.append("마지막에 JSON 한 개를 출력한다:")
    lines.append('{"summary": "...", "changed_files": ["..."], '
                 '"acceptance": [{"id": "AC1", "ok": true, "note": "..."}], '
                 '"blocked": false}')
    return "\n".join(lines) + "\n"


def assemble(task: Task, *, head: str, config, mode: str = "") -> Prompt:
    if not mode:
        mode = task.mode or config.bridge.default_mode
    text = template(task, head=head, max_cost_micros=task.max_cost_micros)
    if mode:
        marker = "저장소 HEAD:"
        if marker in text and head:
            head_line = f"저장소 HEAD: {head}\n"
            mode_line = f"모드: {mode}\n"
            text = text.replace(head_line, head_line + mode_line, 1)
        else:
            cost_line = f"비용 상한: ${money.format_micros(task.max_cost_micros)}\n"
            text = text.replace(cost_line, cost_line + f"모드: {mode}\n", 1)
    normalized = normalize_text(text)
    data = normalized.encode("utf-8")
    if len(data) > MAX_PROMPT_BYTES:
        raise CfbError("CFB-E111", detail=f"프롬프트 {len(data)} > {MAX_PROMPT_BYTES} 바이트")
    warnings: list[str] = []
    scan_text = "\n".join([task.title, task.prompt, task.notes])
    for tag in forbidden_scan(scan_text):
        if tag not in task.forbidden_tags:
            warnings.append("CFB-W002")
            break
    return Prompt(text=normalized, sha256=sha256_hex(data), bytes=len(data),
                  warnings=tuple(warnings))
