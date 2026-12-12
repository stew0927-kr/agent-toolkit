"""묶음 생성·검증 (§8)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import exporter, parser as parser_mod
from . import text as text_mod
from .errors import DssError, InputError, PolicyError
from .models import (
    BUNDLE_MARKER, BundleEntry, BundlePlan, BundleResult, ExportOptions, ExportUnit,
    GateMode, LintResult, Policy, Severity, Surface, Target, UnitKind,
)

SCHEMA_BUNDLE = "dss-bundle/1"


@dataclass(frozen=True)
class BundleVerification:
    ok: bool
    manifest_sha256: str
    missing: tuple[str, ...]
    changed: tuple[str, ...]
    extra: tuple[str, ...]


def bundle_id_for(manifest_sha256: str) -> str:
    return "bnd-" + text_mod.sha256_hex(manifest_sha256)[:16]


def _l012_pairs(lint: LintResult) -> dict[str, tuple[str, str]]:
    """L012 finding의 preview에서 상대 이름과 관계를 되살린다(린트와 계획이 갈라지지 않게)."""
    out: dict[str, tuple[str, str]] = {}
    for finding in lint.findings:
        if finding.rule_id != "DSS-L012":
            continue
        kind = "identical" if finding.severity is Severity.ERROR else "near"
        other = ""
        preview = finding.preview or ""
        if preview.startswith("[중복 후보: ") and "]" in preview:
            other = preview[len("[중복 후보: "): preview.index("]")]
        out[finding.unit_key] = (kind, other)
    return out


def plan_bundle(surface: Surface, *, policy: Policy, lint: LintResult,
                include: Sequence[str] = (), exclude: Sequence[str] = ()) -> BundlePlan:
    import fnmatch

    skills = list(surface.skills)
    if include:
        skills = [s for s in skills if any(
            fnmatch.fnmatchcase(s.name.casefold(), pat.casefold()) for pat in include)]
    if exclude:
        skills = [s for s in skills if not any(
            fnmatch.fnmatchcase(s.name.casefold(), pat.casefold()) for pat in exclude)]
    keep: list[tuple[str, str]] = []
    merge: list[tuple[str, str, str]] = []
    drop: list[tuple[str, str]] = []
    pairs = _l012_pairs(lint)
    # near 쌍은 「더 긴 쪽 유지 + 짧은 쪽 병합」으로 정리한다(린트 결과를 그대로 쓴다).
    near_short: dict[str, str] = {}
    near_long: set[str] = set()
    for name, (kind, other) in pairs.items():
        if kind != "near" or not other:
            continue
        try:
            a = surface.skill(other)
            b = surface.skill(name)
        except InputError:  # pragma: no cover
            continue
        short, long_ = (a, b) if len(a.doc.text) <= len(b.doc.text) else (b, a)
        near_short[short.name] = long_.name
        near_long.add(long_.name)
    ordered = sorted(skills, key=lambda s: s.name.casefold())
    kept_names: set[str] = set()
    for skill in ordered:
        if skill.frontmatter.get("local-only") is True:
            drop.append((skill.name, "local-only: true (대상에서 제외)"))
            continue
        body = "\n".join(skill.doc.lines[skill.body_start_line - 1:]).strip()
        if not body:
            drop.append((skill.name, "본문 0줄"))
            continue
        relation = pairs.get(skill.name)
        if relation is not None and relation[0] == "identical" and relation[1]:
            other = relation[1]
            if other.casefold() < skill.name.casefold():
                drop.append((skill.name, f"동일 본문 — {other} 유지"))
                continue
            keep.append((skill.name, "오류 0, 중복 없음"))
            kept_names.add(skill.name)
            continue
        if skill.name in near_short:
            merge.append((skill.name, near_short[skill.name], "0.9 이상 유사(중복 후보)"))
            continue
        if skill.name in near_long:
            keep.append((skill.name, "더 긴 쪽(병합 대상)"))
            kept_names.add(skill.name)
            continue
        keep.append((skill.name, "오류 0, 중복 없음"))
        kept_names.add(skill.name)
    keep.sort(key=lambda item: item[0].casefold())
    merge.sort(key=lambda item: item[0].casefold())
    drop.sort(key=lambda item: item[0].casefold())
    units: list[ExportUnit] = []
    built: set[str] = set()
    failed: list[tuple[str, str]] = []
    for name, _reason in keep:
        try:
            built_units = exporter.build_units(
                surface, Target.CLAUDE_AI,
                options=ExportOptions(target=Target.CLAUDE_AI,
                                      skills=(name,), lint_gate=GateMode.OFF),
                policy=policy)
        except DssError as exc:
            # 본문을 만들 수 없는 스킬(제어문자·예산·거부 목록 없음)을 `keep`으로 남기면
            # REPORT와 manifest가 「올릴 것」이라 적고 파일을 안 만드는 상태가 된다.
            failed.append((name, f"생성 불가: {exc.code}"))
            continue
        if not built_units:
            failed.append((name, "생성 불가: 단위 0개"))
            continue
        units.extend(built_units)
        built.add(name)
    if failed:
        keep = [item for item in keep if item[0] in built]
        drop = sorted(drop + failed, key=lambda item: item[0].casefold())
    return BundlePlan(keep=tuple(keep), merge=tuple(merge), drop=tuple(drop),
                      units=tuple(units))


def render_report(surface: Surface, plan: BundlePlan, lint: LintResult, *,
                  policy: Policy, now: int, no_timestamp: bool = False) -> str:
    s = lint.summary
    lines = ["# duet-skill-sync 묶음 보고", ""]
    lines.append(f"- 스냅샷: {lint.snapshot_id}  (rulepack {lint.rulepack_hash[:12]})")
    lines.append(f"- 스킬: 유지 {len(plan.keep)} / 병합 {len(plan.merge)} / 제외 {len(plan.drop)}")
    lines.append(f"- 린트: error {s.errors} / warn {s.warnings} / waived {s.waived}"
                 f" / 억제 {s.guards_suppressed}")
    if not no_timestamp:
        lines.append(f"- 생성: {now}")
    lines.extend(["", "## 지금 올릴 것 (claude.ai Settings > Skills)"])
    if plan.keep:
        for name, _reason in plan.keep:
            unit = next((u for u in plan.units if u.unit_key == name), None)
            extra = ""
            if unit is not None:
                extra = f" — {unit.lines}줄"
            skill = next((sk for sk in surface.skills if sk.name == name), None)
            cadence = ""
            if skill is not None and skill.frontmatter.get("cadence"):
                cadence = f", cadence {skill.frontmatter.get('cadence')}"
            lines.append(f"1. `skills/{name}/SKILL.md`{extra}{cadence}")
    else:
        lines.append("- (없음)")
    lines.extend(["", "## 확인 필요"])
    needs = []
    for finding in lint.findings:
        if finding.severity in (Severity.ERROR, Severity.WARN) and not finding.waived:
            needs.append(f"- `{finding.file_path}`: {finding.rule_id} {finding.preview}")
    for name, reason in plan.drop:
        needs.append(f"- `skills/{name}`: 제외 — {reason}")
    lines.extend(needs or ["- (없음)"])
    lines.extend(["", "## 하지 않은 것",
                  "- 업로드·로그인·전송: 이 도구는 파일과 텍스트만 만든다. 올리는 것은 사람이다.",
                  "", "## 붙여넣은 뒤 확인할 것",
                  "- [ ] 채널 프롬프트를 각 채널 첫 메시지로 넣었다",
                  "- [ ] 스킬이 「Settings > Skills」에 보인다(안 보이면 위치 문제 — 로컬 vs 계정)",
                  "- [ ] 아침 브리핑이 5줄 이내로 끝난다", ""])
    return "\n".join(lines)


def read_marker(out_dir: Path) -> Mapping[str, Any] | None:
    marker = Path(out_dir) / BUNDLE_MARKER
    if not marker.is_file():
        return None
    try:
        raw = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    if raw.get("schema") != SCHEMA_BUNDLE or raw.get("tool") != "duet-skill-sync":
        return None
    return raw


def _existing_files(out_dir: Path, previous: Sequence[str]) -> list[str]:
    out = []
    if Path(out_dir).is_dir():
        for path in Path(out_dir).rglob("*"):
            if path.is_file():
                out.append(path.relative_to(out_dir).as_posix())
    return out


def write_files(out_dir: Path, files: Mapping[str, str], *, force: bool,
                previous: Sequence[str]) -> tuple[BundleEntry, ...]:
    out_dir = Path(out_dir)
    marker = read_marker(out_dir)
    existing = _existing_files(out_dir, previous)
    if out_dir.exists() and not out_dir.is_dir():
        raise InputError("DSS-E009", detail=str(out_dir))
    if out_dir.exists() and existing and marker is None:
        raise PolicyError("DSS-P006", detail=str(out_dir))
    entries: list[BundleEntry] = []
    ordered = sorted(files.items(), key=lambda item: (item[0] == BUNDLE_MARKER, item[0]))
    for rel_path, body in ordered:
        target = out_dir / rel_path
        text_mod.atomic_write_text(target, body)
        data = text_mod.normalize_text(body).encode("utf-8")
        entries.append(BundleEntry(
            name=Path(rel_path).parent.name if "/" in rel_path else Path(rel_path).name,
            rel_path=rel_path, kind=_kind_of(rel_path), source_rel_path=None,
            sha256=text_mod.sha256_hex(body.encode("utf-8")),
            bytes=len(body.encode("utf-8")), lines=len(body.splitlines())))
    keep = {entry.rel_path for entry in entries} | {BUNDLE_MARKER}
    for rel_path in previous:
        if rel_path in keep:
            continue
        stale = out_dir / rel_path
        try:
            if stale.is_file():
                stale.unlink()
        except OSError:  # pragma: no cover
            continue
    for path in sorted(out_dir.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if path.is_dir():
            try:
                path.rmdir()
            except OSError:
                pass
    return tuple(entries)


def _kind_of(rel_path: str) -> str:
    if rel_path.endswith("SKILL.md"):
        return "skill"
    if rel_path == "memory-block.md":
        return "memory-block"
    if rel_path.startswith("channels/"):
        return "channel"
    if rel_path == BUNDLE_MARKER:
        return "manifest"
    if rel_path == "REPORT.md":
        return "report"
    if rel_path == "lint.json":
        return "lint"
    return "text"


def manifest_for(result: BundleResult, *, surface: Surface, lint: LintResult,
                 policy: Policy, now: int, no_timestamp: bool = False,
                 plan: BundlePlan | None = None) -> Mapping[str, Any]:
    skills = []
    for entry in result.files:
        if entry.kind != "skill":
            continue
        name = entry.rel_path.split("/")[1]
        unit = next((u for u in (plan.units if plan else ()) if u.unit_key == name), None)
        skill = next((s for s in surface.skills if s.name == name), None)
        skills.append({
            "name": name,
            "file": entry.rel_path,
            "source_rel_path": skill.doc.rel_path if skill else None,
            "source_sha256": skill.doc.sha256 if skill else "",
            "export_sha256": entry.sha256,
            "sources_hash": unit.sources_hash if unit else "",
            "lines": entry.lines,
            "chars": entry.bytes,
            "cadence": (skill.frontmatter.get("cadence") if skill else None),
            "requires_approval": (skill.frontmatter.get("requires_approval") if skill else None),
            "approx_tokens": text_mod.estimate_tokens(skill.doc.text) if skill else 0,
        })
    memory = next((e for e in result.files if e.kind == "memory-block"), None)
    channels = [{"name": e.rel_path.split("/")[1].rsplit(".", 1)[0], "file": e.rel_path,
                 "sha256": e.sha256} for e in result.files if e.kind == "channel"]
    manifest: dict[str, Any] = {
        "schema": SCHEMA_BUNDLE,
        "tool": "duet-skill-sync",
        "tool_version": "0.1.0",
        "root_id": surface.root_id,
        "snapshot_id": lint.snapshot_id,
        "rulepack_hash": lint.rulepack_hash,
        "policy_hash": lint.policy_hash,
        "lint": {"errors": lint.summary.errors, "warnings": lint.summary.warnings,
                 "infos": lint.summary.infos, "waived": lint.summary.waived},
        "skills": skills,
        "memory_block": ({"file": memory.rel_path, "lines": memory.lines,
                          "chars": memory.bytes, "sha256": memory.sha256}
                         if memory else None),
        "channels": channels,
        "dropped": [{"name": name, "reason": reason} for name, reason in
                    (plan.drop if plan else ())],
        "merged": [{"name": name, "into": into, "similarity": 0.94} for name, into, _r in
                   (plan.merge if plan else ())],
        "files": [{"path": e.rel_path, "sha256": e.sha256, "bytes": e.bytes}
                  for e in result.files if e.rel_path != BUNDLE_MARKER],
    }
    if not no_timestamp:
        manifest["generated_at"] = int(now)
    return manifest


def build_bundle(surface: Surface, out_dir: Path, *, plan: BundlePlan, lint: LintResult,
                 policy: Policy, force: bool = False, dry_run: bool = False,
                 now: int, no_timestamp: bool = False) -> BundleResult:
    out_dir = Path(out_dir)
    files: dict[str, str] = {}
    for unit in plan.units:
        files[f"skills/{unit.unit_key}/SKILL.md"] = unit.text
    # 묶음의 **모든** 본문은 export과 같은 2차 리다크션·제어문자 가드를 거친다(G9 3중 방어).
    # 스킬 본문은 `build_units`가 이미 거쳤지만, 메모리 블록·채널·REPORT는 여기서 만든다.
    bundle_options = ExportOptions(target=Target.CLAUDE_AI)

    def _final(body: str) -> str:
        text, _controls, _redactions = exporter.finalize(body, options=bundle_options,
                                                       policy=policy)
        return text

    memory_text = exporter.render_memory_block(surface, Target.CLAUDE_AI, policy=policy)
    if memory_text:
        files["memory-block.md"] = _final(memory_text)
    for channel in surface.channels:
        try:
            body = exporter.render_channel(channel, surface, policy=policy)
        except (InputError, PolicyError):  # pragma: no cover
            continue
        files[f"channels/{_safe_name(channel.name)}.md"] = _final(body)
    files["lint.json"] = json.dumps(_lint_json(lint), ensure_ascii=False, indent=2) + "\n"
    files["REPORT.md"] = _final(render_report(surface, plan, lint, policy=policy, now=now,
                                              no_timestamp=no_timestamp))
    provisional_entries = tuple(
        BundleEntry(name=Path(rel).parent.name if "/" in rel else Path(rel).name,
                    rel_path=rel, kind=_kind_of(rel), source_rel_path=None,
                    sha256=text_mod.sha256_hex(body.encode("utf-8")),
                    bytes=len(body.encode("utf-8")), lines=len(body.splitlines()))
        for rel, body in sorted(files.items()))
    provisional = BundleResult(
        bundle_id="", out_dir=out_dir, manifest_path=out_dir / BUNDLE_MARKER,
        manifest_sha256="", files=provisional_entries, skills=len(plan.keep),
        dropped=len(plan.drop), total_bytes=sum(e.bytes for e in provisional_entries),
        blocked=False, block_reason=None)
    manifest = manifest_for(provisional, surface=surface, lint=lint, policy=policy,
                            now=now, no_timestamp=no_timestamp, plan=plan)
    manifest_text = json.dumps(manifest, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    files[BUNDLE_MARKER] = manifest_text
    manifest_sha = text_mod.sha256_hex(manifest_text.encode("utf-8"))
    if dry_run:
        entries = tuple(BundleEntry(
            name=Path(rel).parent.name if "/" in rel else Path(rel).name, rel_path=rel,
            kind=_kind_of(rel), source_rel_path=None,
            sha256=text_mod.sha256_hex(body.encode("utf-8")),
            bytes=len(body.encode("utf-8")), lines=len(body.splitlines()))
            for rel, body in sorted(files.items()))
        return BundleResult(bundle_id=bundle_id_for(manifest_sha), out_dir=out_dir,
                            manifest_path=out_dir / BUNDLE_MARKER,
                            manifest_sha256=manifest_sha, files=entries,
                            skills=len(plan.keep), dropped=len(plan.drop),
                            total_bytes=sum(e.bytes for e in entries),
                            blocked=False, block_reason=None)
    previous: list[str] = []
    marker = read_marker(out_dir)
    if marker is not None:
        previous = [str(item.get("path")) for item in marker.get("files", [])
                    if isinstance(item, dict) and item.get("path")]
    entries = write_files(out_dir, files, force=force, previous=previous)
    total = sum(e.bytes for e in entries if e.rel_path != BUNDLE_MARKER)
    return BundleResult(bundle_id=bundle_id_for(manifest_sha), out_dir=out_dir,
                        manifest_path=out_dir / BUNDLE_MARKER,
                        manifest_sha256=manifest_sha, files=entries,
                        skills=len(plan.keep), dropped=len(plan.drop),
                        total_bytes=total, blocked=False, block_reason=None)


def _safe_name(name: str) -> str:
    return "".join(ch for ch in name if ch not in '/\\:*?"<>|').strip() or "channel"


def _lint_json(lint: LintResult) -> Mapping[str, Any]:
    s = lint.summary
    skipped: dict[str, int] = {}
    for skip in s.skipped:
        skipped[str(skip.reason)] = skipped.get(str(skip.reason), 0) + 1
    return {
        "schema": "dss-lint/1",
        "snapshot_id": lint.snapshot_id,
        "root_id": lint.root_id,
        "rulepack_hash": lint.rulepack_hash,
        "policy_hash": lint.policy_hash,
        "partial": lint.partial,
        "summary": {
            "errors": s.errors, "warnings": s.warnings, "infos": s.infos,
            "waived": s.waived, "guards_suppressed": s.guards_suppressed,
            "files": s.files, "bytes": s.bytes, "units": s.units,
            "skipped": [{"reason": k, "count": v} for k, v in sorted(skipped.items())],
            "pairs_skipped": s.pairs_skipped,
        },
        "findings": [
            {"finding_id": f.finding_id, "rule_id": f.rule_id,
             "severity": str(f.severity), "file": f.file_path,
             "line_start": f.line_start, "line_end": f.line_end,
             "col_start": f.col_start, "col_end": f.col_end,
             "unit_kind": str(f.unit_kind), "unit_key": f.unit_key,
             "signal_ids": list(f.signal_ids), "snippet_hash": f.snippet_hash,
             "preview": f.preview, "occurrences": f.occurrences, "fix": f.fix}
            for f in lint.findings
        ],
        "exit_code": lint.exit_code,
    }


def verify_bundle(out_dir: Path) -> "BundleVerification":
    out_dir = Path(out_dir)
    marker = read_marker(out_dir)
    if marker is None:
        return BundleVerification(ok=False, manifest_sha256="", missing=(), changed=(),
                                  extra=())
    files = marker.get("files", [])
    missing: list[str] = []
    changed: list[str] = []
    known: set[str] = set()
    for item in files:
        rel = str(item.get("path", ""))
        if not rel:
            continue
        known.add(rel)
        path = out_dir / rel
        if not path.is_file():
            missing.append(rel)
            continue
        digest = text_mod.sha256_hex(path.read_bytes())
        if digest != item.get("sha256"):
            changed.append(rel)
    extra: list[str] = []
    if out_dir.is_dir():
        for path in out_dir.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(out_dir).as_posix()
            if rel == BUNDLE_MARKER or rel in known:
                continue
            extra.append(rel)
    manifest_bytes = (out_dir / BUNDLE_MARKER).read_bytes()
    manifest_sha = text_mod.sha256_hex(manifest_bytes)
    ok = not missing and not changed
    return BundleVerification(ok=ok, manifest_sha256=manifest_sha,
                              missing=tuple(sorted(missing)),
                              changed=tuple(sorted(changed)),
                              extra=tuple(sorted(extra)))
