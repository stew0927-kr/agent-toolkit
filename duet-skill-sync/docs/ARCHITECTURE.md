# ARCHITECTURE

## 한 장 요약

```
[입력 트리]  CLAUDE.md · AGENTS.md · .claude/skills/**/SKILL.md · rules/*.md · duet.yaml
      │
      ▼  parser.parse_surface(root, policy)
  Surface ── sources(+sha256) · skills · rules · channels · memory_config · skipped
      │
      ├─► linter.lint_surface(surface, pack, policy, now)     ──► LintResult
      │        findings · summary · guards · rulepack_hash
      │
      ├─► exporter.export(surface, options, lint)             ──► ExportResult(텍스트)
      │        units · text_sha256 · redactions · blocked
      │        └─ ledger.record_export(export_units.sources_hash)   ← 드리프트 기준
      │
      ├─► bundler.build(surface, out, plan, lint)             ──► BundleResult(파일들)
      │        bundle.json · lint.json · REPORT.md · skills/* · channels/*
      │
      └─► drift.evaluate(surface, ledger.tracked_units)        ──► DriftResult(5상태)
               └─ drift_events(append)                          ← "언제 바뀌었나"
```

## 모듈 의존 (역참조 금지)

```
cli ─► selftest ─► (doctor, exporter, bundler, drift, ledger, linter, parser, errors)
 │        └──────► doctor ──► (ledger, linter, parser, paths, text, models)
 ├─► lint ───────► linter ──► (parser, text, models, errors)
 ├─► export ─────► exporter ─► (text, models, errors)      # bundler·linter를 부르지 않는다
 ├─► bundle ─────► bundler ──► (exporter, ledger, text, models, errors)
 ├─► drift ──────► drift ────► (text, models, errors)      # exporter·parser 없음
 ├─► status ──────► ledger
 └─► init ───────► ledger ──► (paths, text, models, errors)
```

- `models.py`·`errors.py`는 패키지 내부 모듈을 import하지 않는다(표준 라이브러리만).
- 파일을 쓰는 곳: `ledger`(DB), `exporter`(`--out`), `bundler`(묶음), `text.atomic_write_*`.
  `parser`·`linter`·`drift`는 쓰기 API가 없다.
- `sys.argv`·`sys.stdout`·`print`는 `cli.py`에만 있다.
- `drift.py`가 `exporter`를 import하지 않는 사실은 **테스트로 강제**한다(`DR18`).

## 한 번의 lint가 하는 순서

1. `parse_surface` — 파일 열거·읽기·디코드·파싱. 스킵은 계상(`partial`).
2. `load_rulepack` — 스키마 검증·ReDoS 안전 검사·해시.
3. 단위 구성 — `skill`·`memory`·`channel`·`ruleblock`.
4. 규칙 적용 — 규칙별 `units`에 탐지기 9종 실행 → 신호.
5. 가드 적용 — 신호마다 가드 13종 검사(억제 수 계상, 강등은 L015만).
6. finding 묶기 — `(rule_id, unit_kind, unit_key)`로 묶고 `occurrences` 합산.
7. 표면 규칙 — L007처럼 여러 단위/표면을 봐야 하는 규칙.
8. 유예 적용 — `duet.yaml` + `dss-waive` 주석. 만료는 무시.
9. 요약·정렬 — `(severity desc, file, line, rule_id)`.

## 드리프트 상태기계

```
   (export 기록) ──► tracked ──(원본 해시 다름)──► changed
                      │  │
                      │  └─(max_age_days 초과)──► stale
                      │
                      └─(현재 설정이 그 단위를 안 만듦)──► orphaned
   (export 기록 없음) ──► untracked
```

- 판정은 **원본 바이트의 sha256**만 본다. 산출물이 어떻게 바뀌었는지는 알 수 없다(제품 안은 우리가 못 본다).
- `changed`가 `stale`보다 우선한다(내용이 바뀐 것이 오래된 것보다 급하다).
- `now < last_export_at`(시계 역행)이면 `tracked`이고 `age_days=0`이다.

## ER (요약)

```
runs 1─* snapshots 1─* snapshot_sources *─1 sources
  │            │
  │            └─* lint_runs 1─* lint_findings *─0..1 waivers
  │                     │
  │                     └─* waivers(first_lint_run_id)
  ├─* exports 1─* export_units
  ├─* bundles 1─* export_artifacts
  └─* audit_events(prev_hash 체인)
drift_events(prev_event_id 체인) *─0..1 exports
```

- 14 테이블 · 3 뷰(`v_drift_current`·`v_finding_history`·`v_last_two_lint_runs`) · 트리거 10.
- `schema_meta`가 `chain_count`·`chain_head`·`root_id`·`rulepack_hash`를 보관한다.
