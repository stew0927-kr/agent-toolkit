# duet-skill-sync

로컬 규칙(`CLAUDE.md`·`AGENTS.md`·`.claude/skills/*/SKILL.md`·`rules/*.md`·`duet.yaml`)을
**Duet-ready 스킬과 붙여넣기 텍스트**로 바꾸고, 토큰을 태우는 18가지 패턴을 린트하고,
해시 원장으로 **원본 드리프트**를 추적하는 **오프라인 패키저**입니다.

표준 라이브러리만 씁니다(Python 3.10+). 의존성 0, 네트워크 0, 로그인 0, 클립보드 0.

## 하지 않는 것 (먼저 읽으세요)

- **업로드하지 않습니다.** claude.ai Settings > Skills에 올리는 것, 채널에 붙여넣는 것은 사람입니다.
- **로그인·세션·브라우저 조작이 없습니다.** 로그인 폼도, `POST` 요청도 없습니다.
- **클립보드를 쓰지 않습니다.** `--clipboard-text`는 이름과 달리 **표준출력으로 붙여넣기용 본문**을 냅니다.
- **원본을 고치지 않습니다.** 쓰기는 `--out`·`duet-bundle/`·원장 DB뿐입니다.
- **판정기가 아닙니다.** 「이 스킬을 버려라」라고 말하지 않고, 올릴 것/합칠 것/뺄 것을 이유와 함께 보여 줍니다.

## 설치 없이 쓰기

```bash
python3 -m duet_skill_sync --help
python3 -m duet_skill_sync --version
bin/duet-skill-sync --help          # 체크아웃에서도 동작
```

설치하려면 `pip install .` 후 `duet-skill-sync` 명령을 씁니다.

## 5분 사용

```bash
cd <규칙-루트>
python3 -m duet_skill_sync init
python3 -m duet_skill_sync lint
python3 -m duet_skill_sync export --target claude-ai --out out.md
# out.md 를 열어 claude.ai Settings > Skills 에 붙여넣는다(사람이 한다)
python3 -m duet_skill_sync drift
```

`lint` 종료 코드: `0` 위반 없음 · `1` WARN 있음 · `2` ERROR 있음 · `3` 입력·사용법 오류.
`export`/`bundle`은 기본적으로 ERROR가 있으면 **산출물을 만들지 않고 멈춥니다**(`--lint-gate off`만 우회이며 그 사실이 원장에 남습니다).

- `lint --scope rules/ --scope CLAUDE.md`: 읽을 대상을 **루트 안** 경로로 좁힙니다. 루트 밖을 가리키는 값은 `DSS-E002`(3)입니다.
- `--out`은 사용자가 명시한 경로에만 씁니다. 그 경로나 **조상이 심볼릭 링크/정션**이면 `DSS-E008`(3)로 거부합니다(원자적 쓰기가 링크를 따라 다른 파일을 덮어쓰지 않게).

## `duet.yaml` 작성법

지원하는 것은 **명시한 부분집합**뿐입니다. 지원하지 않는 구성은 **조용히 무시하지 않고 멈춥니다**.

```yaml
version: 1

memory:
  max_lines: 12
  max_chars: 1200
  sections: [refusals, reporting, evidence]

channels:
  - name: 관제
    purpose: control-room·agent-toolkit 운영 상태와 PR·CI
    sources: [GitHub stew0927-kr/*, agent-toolkit CI 결과]
    cadence: daily 08:00
    output: 3줄 + 결정 필요 1~3개
    skills: [ops-status]
    refusal: [메일 발송, 저장소 푸시, PR 머지]
    approvals: [PR 코멘트 초안]
    rules_text: ["CI 실패만 보여줘.", "항목은 5개를 넘기지 마."]

lint:
  fail_on: warn
  waivers:
    - rule: DSS-L001
      file: rules/refusals.md
      reason: 거부 목록의 강조어는 의도된 것
      expires: 2027-03-31
```

| 지원 | 오류(`DSS-E005`/`E006`) |
|---|---|
| 스페이스 2칸 들여쓰기, `key: value`, 블록 시퀀스 `- item` | 탭 들여쓰기, 4칸 들여쓰기 |
| flow 시퀀스 `[a, b]` 한 줄(중첩 없음) | flow map `{}`, 중첩 `[[...]]` |
| 인용부호 `"..."`·`'...'`(이스케이프 없음) | 값 안의 백슬래시 |
| `true`/`false`·정수·`null`·문자열 | 소수(`12.5`), 날짜 리터럴을 epoch로 바꾸지 않음 |
| `#` 주석은 줄 첫머리 또는 **공백 뒤** | 값에 키 중복, 미지 키, 1,000자 초과 값 |
| `rules_text`는 **flow 시퀀스 한 줄**(항목 40개·200자 상한) | 블록 스칼라 `\|`·`>` |

## 린트 18규칙

| id | 이름 | 기본 | 한 줄 | 고치는 법 |
|---|---|---|---|---|
| DSS-L001 | 부스터 남용 | warn | MUST·IMPORTANT·반드시·절대·무조건 | 강조어를 지우고 **완료 기준**으로 |
| DSS-L002 | 검증 의식 | warn | 다시 확인·재검증·double-check·스스로 검증 | 마지막 완료 검사 1회 + 재시도 상한 |
| DSS-L003 | 고빈도 주기 | error | 매시간·N분마다·hourly·수시로 | `cadence` + 조건부 트리거 |
| DSS-L004 | 모호한 트리거 | warn | 중요한 거 다·알아서·적절히·handle everything | 주기·소스·**선별 기준**·형식·승인 경계 |
| DSS-L005 | 출처 범위 미지정 | warn | 내 메일·내 캘린더·my inbox | 「Gmail의 `고객사` 라벨」처럼 이름을 준다 |
| DSS-L006 | 완료 기준 없음 | warn | 행동만 있고 산출물 형태가 없음 | 「3줄 + 링크」처럼 결과의 모양 |
| DSS-L007 | 거부 목록 없음 | error | 거부 어휘 2개 미만 | `rules/refusals.md` 5줄 이상 |
| DSS-L008 | 승인 클래스 누락 | error | 보내·결제·삭제·서명·푸시·머지 | 문장에 승인 클래스 또는 `requires_approval` |
| DSS-L009 | 본문 예산 초과 | warn | 스킬 4,000자/900토큰 이상 | 절차 분리·예시 이동·상한 frontmatter |
| DSS-L010 | 메모리에 주기 | error | 메모리 절에 매일·매시간 | 주기는 **채널**로 |
| DSS-L011 | 강제 위임 | warn | 각 단계마다 서브에이전트 | 위임이 유용한 **조건**만 |
| DSS-L012 | 중복 스킬 | warn | 본문 동일·0.9 유사 | 하나만 남기고 나머지는 참조 |
| DSS-L013 | 규칙 충돌 | error | 한 채널은 허용, 다른 채널은 금지 | 한 곳에서 정한다(`overrides`) |
| DSS-L014 | 출력 상한 없음 | warn | 반복 산출물에 개수·줄 상한 없음 | 항목 5개 상한 + 「변화 없음」 한 줄 |
| DSS-L015 | 로컬 전제 | error | `Bash`·`.claude/`·`~/`·`C:\Users`·`subprocess` | 로컬 단계는 사람 일로 분리, `local-only: true` |
| DSS-L016 | 비밀값 노출 | error | `sk-`·`ghp_`·`AKIA`·`Bearer`·`password=`·주민번호 | 값을 지우고 **환경변수 이름**으로 |

L016이 걸리면 원문은 어디에도 저장되지 않습니다(preview는 `[redacted:<kind>]`, `snippet_hash`는 원문 해시가 아님). `export` 본문과 `duet-bundle/`의 **모든 파일**(`skills/*/SKILL.md`·`memory-block.md`·`channels/*.md`·`REPORT.md`)은 같은 패턴으로 한 번 더 리다크션됩니다.
| DSS-L017 | 완료·증거 혼동 | warn | 「설정했다」에 증거·초안 없음 | 파일 경로·커밋 SHA·CI URL |
| DSS-L018 | 채널 간 규칙 중복 | warn | 채널들이 같은 40자 이상 문장 | 공통 문장은 **메모리 블록**으로 |

## 대상 4종이 내는 것

| target | 붙여넣을 곳 | 내는 것 |
|---|---|---|
| `claude-ai` | Settings > Skills (스킬 1개 = 파일 1개) | frontmatter + Duet-ready 5필드 + 7개 고정 절 |
| `duet-channel` | 채널 첫 메시지 | 「이 채널은 …」 + 규칙·소스·주기·산출물·승인·거부 |
| `pickle` | Pickle 상임 규칙 메시지 | 5줄 축약판(거부·보고·증거·범위·강조어 금지) |
| `muse` | Muse 규칙 파일 | 첫 줄 「사거나 보내기 전에 나에게 물어봐.」 + 규칙·기억·스킬 |

## 유예(waiver)

```markdown
<!-- dss-waive DSS-L001 reason: 거부 목록의 강조어는 의도된 것 expires: 2027-03-31 -->
- **절대** 결제하지 않는다.
```

- 정본은 **소스**(`duet.yaml` `lint.waivers` 또는 주석)입니다. 원장에는 적용된 유예의 스냅샷만 남습니다.
- `reason`은 8~500자, `expires`는 `YYYY-MM-DD`입니다. 만료된 유예는 **무시**하고 `DSS-W005`를 냅니다.
- **유예할 수 없는 규칙**: `DSS-L016`(비밀값)·`DSS-L007`(거부 목록 없음). 시도하면 `DSS-P003`.

## 원장·드리프트·`status`

- 원장은 루트당 하나(`<root>/.duet-skill-sync/ledger.db`), SQLite WAL입니다.
- 5개 표(`audit_events`·`waivers`·`drift_events`·`lint_findings`·`exports`)는 **append-only**이고
  UPDATE/DELETE가 트리거 10개로 **거부**됩니다.
- 감사 체인은 `chain_count`·`chain_head`와 대조해 **빈 로그·앞쪽 행 삭제**를 잡습니다.
- 드리프트 5상태: `tracked`·`changed`·`stale`·`orphaned`·`untracked`. **산출물이 아니라 원본 해시**로 판정합니다.
  `changed`를 없애는 방법은 다시 `export`(또는 `bundle`)하는 것뿐입니다.
- `status`는 마지막 스냅샷·린트 증감·export·묶음·드리프트를 한 화면에 보여 줍니다.

## Windows에서

- 런처 두 개: `bin/duet-skill-sync`(POSIX), `bin/duet-skill-sync.cmd`(Windows, CRLF).
  `.cmd`는 `%*`를 괄호 블록 밖에서 한 번만 부릅니다(인자에 `)`·`&`가 있어도 안전).
- 모든 파일 쓰기는 `encoding="utf-8", newline="\n"`이고, `.cmd`만 CRLF입니다.
- 인코딩: UTF-8(+BOM) 엄격, **cp949는 기본 스킵**(`--allow-cp949`로 허용).
- 경로는 `realpath`로 정규화해 **8.3 단축명**(`RUNNER~1`)을 같은 트리로 봅니다. 해소 실패는 `doctor` D15가 WARN.
- 정션은 `islink()`로 잡히지 않으므로 reparse 비트로 판정합니다.

## 한계 (정직하게)

1. **정규식 기반입니다.** 의미적 변형(「한 번 더 보세요」·「센스 있게」)은 놓칩니다. 커버/미커버 표는 `docs/PLAN.md` §6.23이 정본입니다.
2. **가드 어휘는 우리 선택입니다.** 생각하지 못한 표현으로 쓴 경계 문장은 오탐이 됩니다. 그래서 기본이 「억제」이고 `--show-guards`로 검토합니다.
3. **업로드·로그인·자동 동기화가 없습니다.** 「동기화」라는 이름과 달리 이 도구는 **텍스트를 만들 뿐**입니다.
4. **`sources` 표만 append-only가 아닙니다.** `deleted_at`·`last_seen_at`은 현재값을 갱신합니다.
5. **드리프트는 파일 단위입니다.** 한 파일의 한 문단만 바뀌어도 그 단위는 `changed`입니다.
6. **YAML 부분집합만 읽습니다.** 앵커·`|`·flow map은 오류입니다.
7. **토큰 수는 근사입니다.** `estimate_tokens`는 토크나이저가 아닙니다(±30% 오차 가능).
8. **제품 쪽 상태를 모릅니다.** 업로드된 스킬이 어떻게 도는지 검증할 수 없습니다.
9. **비밀값 탐지는 블랙리스트입니다.** 새 형식의 키는 놓칩니다(`policy.secrets.extra_patterns`로 늘립니다).
10. **체인은 서명이 아닙니다.** DB 전체를 다시 쓰는 공격자는 통과합니다. `status`의 `chain.head`를 저장소 밖에 적어 두세요.
11. **`duet.yaml`은 우리 스키마**(`dss-duet/1`)입니다. Duet 제품의 공식 설정 파일이 아닙니다.
12. **한국어 형태소 분석이 없습니다.** 조사·어미 변형은 규칙 추가로만 늘어납니다.
13. **cp949는 기본 스킵입니다.** 오래된 한국 Windows 파일은 `--allow-cp949`가 필요합니다.
14. **8.3 해소는 `realpath`에 의존합니다.** 열 수 없는 경로에서는 단축명이 남을 수 있습니다.
15. **여러 루트를 한 원장에 담지 않습니다.** 루트 1개 = 원장 1개.
16. **L013은 문장 안의 극성만 봅니다.** 조건부 허용은 `mixed`로 제외되므로, 진짜 충돌이 조건부 문장 속에 숨으면 놓칩니다.
17. **비밀값 `snippet_hash`는 동일성 비교에 쓸 수 없습니다.** 원문 대신 `kind·len·first2·last2`만 해시합니다.
18. **`chain_count`·`chain_head`도 같은 DB에 있습니다.** 그 둘을 함께 다시 쓰는 공격자는 잡지 못합니다.

## 개발

```bash
python3 -m unittest discover -s tests -v   # 403
python3 -m duet_skill_sync selftest        # S01~S12
python3 -m duet_skill_sync doctor          # D01~D16
```

문서: `docs/PLAN.md`(계약) · `docs/ARCHITECTURE.md`(파이프라인·상태기계) · `docs/RUNBOOK.md`(막혔을 때).
