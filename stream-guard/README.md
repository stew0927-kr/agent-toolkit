# stream-guard

전송 계층의 두 가지 실무 버그 — **청크 경계 꼬리 손실**과 **취소 미전파로 인한 백엔드 과금 지속** — 를 표준 라이브러리(`http.client` + `json` + `zlib`)만으로 차단하는 SSE 스트림 소비자입니다.

## 기능
- **실시간 스트리밍 읽기**: `HTTPResponse.read1()`로 소켓에 도착한 만큼만 읽어 이벤트가 EOF까지 버퍼에 갇히지 않습니다.
- **꼬리 보존 `SSEParser`**: `\n\n`·`\r\n\r\n`·CR 경계 분할, 청크 경계에서 쪼개진 UTF-8 BOM, UTF-8 증분 디코딩, `[DONE]` 및 `204 No Content` 정상 종료, 2 MiB 이벤트 상한.
- **취소·데드라인 전파**: `CancelToken` 취소 시 열린 소켓을 즉시 닫고, `Deadline`으로 연결/읽기 타임아웃을 클램프. SIGINT/SIGTERM에서도 도착분을 저장한 뒤 exit 4.
- **스트리밍 압축 폭탄 방어**: `gzip`/`deflate` 64 KiB 단위 해제 및 누적 상한(기본 128 MiB) 검사.
- **부분 JSON 파서(`PartialJSONParser`)**: `raw_decode` 기반 연속 추출 + 미완성 스칼라 보류(A안) + 열린 괄호 미리보기. 깊은 중첩(>256)과 초대형 정수 리터럴(>4000자리)은 `SG-J002`로 거절해 크래시하지 않습니다.
- **원자적 부분 저장(`PartialStore`)**: `text.part` + `events.jsonl` + `partial.json`, 커밋 경계(`text_bytes`)와 증분 SHA-256, 재개 시 미커밋 꼬리 복구, URL 민감 쿼리 마스킹.
- **리다이렉트 자격증명 보호**: `(scheme, host, port)` 3-튜플이 바뀌면 `Authorization`/`Cookie`/`X-Api-Key`/`Proxy-Authorization`을 제거합니다(https→http 다운그레이드 포함).
- **재연결**: `--reconnects N`이면 `Last-Event-ID`가 없어도, 연결 실패에서도 재시도하며 서버 `retry:`(ms)를 백오프 기준으로 씁니다(상한 30초). 4xx는 429만 재시도합니다.
- **저장소 안전**: 상태 디렉터리 `0700`, `partial.json`·`events.jsonl`·`text.part` `0600`(POSIX, umask 무시). 이미 있는 `run_id`를 `--resume` 없이 다시 쓰면 거부합니다(`SG-S006`).
- **텍스트 출력 제어**: `--out PATH`(원자적 교체, `.<name>.sg-tmp`), `--data-join STR`, `--max-events N`(이벤트 수 상한, 초과 시 `SG-P005`).

## 실행
```bash
PYTHONPATH=. python -m stream_guard selftest      # 내장 자가 검증(exit 0)
PYTHONPATH=. python -m stream_guard doctor        # state-dir 쓰기·파이썬 버전 점검
PYTHONPATH=. python -m unittest discover -s tests # 테스트 63개
```

## 명령
모든 명령은 `--json`(결과를 JSON 한 줄로)과 `--state-dir DIR`(부분 결과 위치, 기본 `~/.stream-guard/runs`)을 받습니다. `--json`·`--state-dir`는 하위 명령 앞뒤 어디에나 쓸 수 있습니다.

```bash
# fetch: SSE 소비 (기본: stdout으로 텍스트 스트리밍 + 부분 저장)
stream-guard fetch URL [-X METHOD] [-H 'Key: value']... [--data JSON | --data-file PATH]
                      [--deadline SEC] [--timeout SEC] [--reconnects N]
                      [--run-id ID] [--resume] [--no-save-partial] [--allow-partial]
                      [--require-done] [--events] [--no-text] [--text]
                      [--text-path delta.content] [--data-join STR] [--out PATH]
                      [--max-events N]

# 텍스트를 파일로 받고 stdout에는 요약만 (원자적 교체)
stream-guard fetch https://api.example.com/v1/chat -H "Authorization: Bearer $KEY" \
    --text-path delta.content --data-join '' --out answer.txt --run-id chat-001

# 이벤트 200개까지만 받는다(초과하면 SG-P005, exit 10)
stream-guard fetch https://api.example.com/v1/chat --max-events 200 --out out.txt

# 중단된 실행 이어받기 (같은 run-id가 없으면 exit 7, 조용히 새로 시작하지 않음)
stream-guard fetch https://api.example.com/v1/chat -H "Authorization: Bearer $KEY" \
    --run-id chat-001 --resume

# parse: 바이트 → SSE (기본: data 텍스트, --events: NDJSON)
stream-guard parse [--file PATH|-] [--events]

# partial-json: 부분 JSON (stdin/파일)
stream-guard partial-json [--file PATH|-]

# selftest / doctor
stream-guard selftest
stream-guard doctor [--state-dir DIR]
```

`--version`은 `stream-guard <version>`을 출력합니다. `--json`과 `--events`, `--resume`과 `--no-save-partial`, `--run-id`와 `--no-save-partial`, `--data`와 `--data-file`, `--events`와 명시 `--text`, `--events`와 `--text-path`, `--text-path`와 `--no-text`는 함께 쓸 수 없습니다(`SG-U003`, exit 1).
`--timeout`은 0보다 큰 유한한 초, `--reconnects`·`--max-events`는 0 이상이어야 합니다(`SG-U004`, exit 1).
`--out`은 텍스트를 `.<name>.sg-tmp`에 쓰고 `os.replace`로 교체하며, stdout에는 `events N · text M chars → PATH` 요약 한 줄만 남깁니다(`--json`이면 JSON만). `--events`와 같이 주면 NDJSON은 stdout, 텍스트는 파일로만 가고 요약은 NDJSON을 깨지 않도록 stderr로 갑니다. 빈 `--out` 값은 `SG-U003`입니다.

## 종료 코드
| 코드 | 의미 | 대표 상황 |
|---:|---|---|
| 0 | 성공 | `complete=true`, 또는 `--allow-partial`로 부분 성공 인정 |
| 1 | 사용법·인자 오류 | argparse 오류(`SG-U001`), 잘못된 `-H`(`SG-U005`), `--timeout<=0`(`SG-U004`), 없는 `--data-file`(`SG-U005`) |
| 2 | 스트림이 미완성으로 끝남 | `[DONE]` 없는 EOF, 미완성 꼬리(`SG-T006`) |
| 3 | 전송 오류 | 연결 실패(`SG-T001`), HTTP 4xx/5xx(`SG-T003`), 읽기 오류(`SG-T004`), 압축(`SG-T008`) |
| 4 | 취소·중단 | SIGINT/SIGTERM(`SG-C002`), `CancelToken`(`SG-C001`) |
| 5 | deadline 초과 | `SG-D001` |
| 6 | 부분 JSON / `--text-path` 전량 미스 | `SG-J002`·`SG-J003`, `SG-J004` |
| 7 | 저장소 오류 | 기존 `run_id` 재사용(`SG-S006`), `--resume` 대상 없음(`SG-S004`), fingerprint 불일치(`SG-S005`), 권한(`SG-S001`) |
| 8 | selftest 실패 | 내장 검증 불일치 |
| 9 | 내부 오류 | `SG-X001` |
| 10 | 프로토콜 오류 | 이벤트 상한 초과(`SG-P002`), 디코딩 상한(`SG-P003`), `--max-events` 초과(`SG-P005`) |
| 130 | 파이프 절단 / SIGINT 2회 | `\| head` 같은 소비자 종료(무음), 두 번째 신호 |

`argparse` 오류는 이 표의 **1**로 통일됩니다(`EXIT_EOF=2`와 겹치지 않음). 모든 오류는 traceback 없이 `error [CODE]: message`(stderr) 또는 `{"error": {...}}`(`--json`, stdout)로 나옵니다.

## 재개 동작
- 부분 결과는 `{state-dir}/{run-id}/`에 `partial.json`(커밋 경계 메타), `text.part`(추출 텍스트), `events.jsonl`(이벤트)로 남습니다.
- `--resume`은 **이미 있는 run-id**만 이어받습니다. 대상이 없으면 `SG-S004` exit 7이며 새 디렉터리를 만들지 않습니다.
- 재개 시 커밋된 `text_bytes` 접두 해시를 검증하고, 그 뒤 미커밋 꼬리는 복구해 경고(`SG-W001`)로 결과에 싣습니다. `Last-Event-ID`를 서버에 보내 중복 전송을 줄입니다.
- `--run-id`를 `--resume` 없이 다시 쓰면 `SG-S006` exit 7로 거부합니다(이전 출력에 조용히 append하지 않음).

## 한계
- 리다이렉트에서 자격증명은 출처가 같을 때만 유지합니다. 필요하면 호출자가 헤더를 다시 붙이세요.
- `id:` 없는 이벤트는 재연결 재전송 시 중복 제거가 불가능합니다(텍스트가 중복될 수 있음).
- 중복 제거 집합은 최근 10,000개 id만 유지합니다(장기 스트림 메모리 보호).
- `[DONE]` 없이 정상 종료되는 스트림은 기본적으로 성공으로 봅니다. 엄격히 구분하려면 `--require-done`.
- HTTP/2·프록시 인증·DNS 리바인딩 방어는 범위 밖입니다.

## 보안
- URL은 `partial.json`에 저장할 때 query의 `key`/`token`/`secret` 계열과 userinfo를 마스킹합니다.
- POSIX에서 상태 디렉터리는 `0700`, 결과 파일은 `0600`으로 생성합니다.
- 리다이렉트 스킴·호스트·포트가 바뀌면 인증 헤더를 제거합니다.

## 문서
- `docs/PLAN.md`는 v1.2 설계 계약(전체 아키텍처·전이표·테스트 목록)입니다. 이 README는 **현재 구현된 명령·옵션·종료 코드**를 기준으로 합니다. PLAN에만 있고 아직 구현되지 않은 옵션(`--config`, `--connect-timeout`, `--read-timeout`, `--header-timeout`, `--poll-interval`, `--header-cancel-poll`, `--max-total-bytes`, `--max-decoded-bytes`, `--require-sse`, `--no-gzip`, `--insecure`, `--last-event-id`, `--force-resume`)은 이 표에 없습니다.
- PLAN과 다르게 둔 지점 두 가지: ① `--json`만 주면 PLAN은 `SG-U003`이지만 여기서는 stdout 텍스트를 끄고 JSON만 씁니다(기존 테스트·README 계약). ② `SG-P001`·`SG-P002`·`SG-P005`의 종료 코드는 PLAN §13 표의 3이 아니라 같은 README의 프로토콜 오류 **10**으로 통일했습니다(파서 상한 오류는 모두 한 갈래).
- CI는 루트 `.github/workflows/ci.yml`의 `TOOLS`에 `stream-guard`로 들어가 `selftest`·`doctor`·테스트를 실행합니다.
