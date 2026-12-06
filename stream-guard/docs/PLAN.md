# stream-guard 구현 계획 (v1.2 확정 계약)

> **한 줄**: 스트리밍의 실패는 "느리다"가 아니라 **① 청크 경계에서 조용히 잘린다 ② 화면을 닫아도 토큰이 계속 생성된다** 두 가지다. `stream-guard`는 **꼬리 보존**(미완성 이벤트를 버퍼에 남김)과 **취소 전파**(호출 중 취소 시 소켓·응답을 즉시 닫음)를 표준 라이브러리만으로 강제하고, 중단된 스트림의 **부분 텍스트·`last_event_id`를 원자적으로 보존**해 재개 지점을 남긴다.
>
> 근거: `repos/tech-archive/00-threads-automation-inbox/2026-12-05-sse-stream-cancel.md` (`4-5`), 2026-12-05 순위 6위.
> 배치 위치(나중에 이관): `/workspace/repos/agent-toolkit/stream-guard/`
>
> **이 문서의 지위**: 구현 전에 확정하는 **계약**이다. Sonnet급 구현 에이전트는 이 문서의 함수 시그니처·상태 전이·오류 코드·테스트 목록을 **그대로** 따른다. 문서에 없는 결정이 필요하면 코드를 먼저 고치지 말고 이 문서를 고친 뒤 커밋 메시지에 근거를 남긴다. 구현이 끝나면 이 파일을 `stream-guard/docs/PLAN.md`로 복사한다.
>
> **v1.1 (2026-12-06)**: 감사 보고서 `/workspace/downloads/audit_plan_stream_guard.md`의 **치명 4건(C-1~C-4)·중대 18건(M-1~M-18)·경미 20건(L-1~L-20)** 과 이식성 함정(T-1~T-9)·보안 우회 경로(S-1~S-9)·상태 전이 감사 지적을 **전건 반영**했다. 항목별 조치 대장은 §0.5, v1.0에서 **동작이 바뀐** 지점만 모은 것은 §0.6이다. v1.0 원본은 `/workspace/downloads/plan_stream_guard.v1.0.md`에 보존했다. 개정판의 핵심 알고리즘은 전사 구현으로 실측했다(부록 E).
>
> **v1.2 (2026-12-06)**: 재감사 보고서 `/workspace/downloads/audit_plan_stream_guard_v2.md`의 **중대 3건(M-19~M-21)** 과 **경미 6건(N-1~N-6)** 을 전건 반영한 **확정본**이다. v1.1 원본은 `/workspace/downloads/plan_stream_guard.v1.1.md`에 보존했다. 항목별 대장은 §0.7, v1.1에서 **계약이 바뀐** 지점은 §0.8이다. M-19(커밋 경계)·M-21(단일 읽기 루프)은 수정안을 전사 실행해 성립을 확인했다(`scratch/streamguard_v12_check/`, 부록 E).
>
> **지금 하지 않는 것**: `/workspace/repos/agent-toolkit/` 안에 어떤 파일도 만들지 않는다(현재 8개 도구 교차검증 중). 이 계획서만 `/workspace/downloads/plan_stream_guard.md`에 쓴다. CI 연결은 부록 A의 **패치 블록**으로만 전달한다(`@stew0927-bot`에 workflows 권한이 없어 푸시 불가).

---

## 0. 범위와 용어

### 0.1 이 도구가 하는 일

| # | 보장 | 구현 지점 |
|---|---|---|
| G1 | 네트워크 청크가 이벤트 경계와 **정렬되지 않아도** 이벤트를 정확히 복원한다 | `sse.SSEParser` — 미완성 꼬리를 버리지 않고 `pending`으로 남긴다 |
| G2 | `\n\n`, `\r\n\r\n`, 혼합·분할된 구분자, 다중 `data:`, 주석, `id`/`retry`/`event`, `[DONE]`을 처리한다 | `sse.SSEParser` (WHATWG SSE 문법의 소비자 부분집합) |
| G3 | UTF-8 멀티바이트 문자가 청크 경계에서 잘려도 글자가 깨지지 않는다 | `codecs.getincrementaldecoder("utf-8")` — 바이트 단위 스트리밍 디코드 |
| G4 | 취소(사용자·시그널·프로그램)가 **읽기 루프 안에서** 전파되고, 취소 시 소켓·응답을 `finally`에서 닫는다 | `cancel.CancelToken` + `client.StreamClient` |
| G5 | 전체 벽시계 상한(`deadline_sec`)이 Windows/Linux 모두에서 **연결·헤더·본문 내내** 소켓 timeout과 별도로 동작한다 | `cancel.Deadline` — 매 소켓 작업마다 남은 시간을 timeout으로 재계산 |
| G6 | `gzip`(그리고 `deflate`) 응답을 **상한을 지키며** 스트리밍 해제한다 | `client._ZlibReader` — `zlib.decompressobj` + `max_length` |
| G7 | 중단·타임아웃·연결 끊김 시 지금까지의 텍스트·메타데이터·`last_event_id`를 **원자적으로** 저장한다 | `store.PartialStore` — `text.part` append + `tmp`/`os.replace`(Windows 재시도) |
| G8 | 미완성 JSON 꼬리를 보존하고, **미리보기(preview)** 와 **완료 후 엄격 검증**을 분리한다 | `partialjson.PartialJSONParser` — `JSONDecoder.raw_decode` |
| G9 | `Last-Event-ID`로 재연결하고, 재전송된 이벤트를 중복 제거한다 | `client.StreamClient(max_reconnects=N)` |
| G10 | 위 동작을 CLI·라이브러리·자체 테스트로 재사용한다 | `stream-guard` 5개 서브커맨드 + `import stream_guard` |
| G11 | **`[DONE]` 없는 정상 EOF와 `204 No Content`도 완료**로 판정한다(`complete=True`, exit 0). `--require-done`일 때만 미완료다 | `StreamClient.fetch`, `cli.exit_code_for_result` |
| G12 | 체크포인트 비용이 스트림 길이에 **선형**이다(부분 텍스트를 매번 다시 쓰지 않는다) | `PartialStore` — `text.part` append + 작은 `partial.json` |

### 0.2 이 도구가 하지 않는 일 (명시적 비범위)

- **서버 구현이 아니다.** SSE를 내보내는 쪽(`StreamingResponse`)은 다루지 않는다. 소비자만 만든다.
- **LLM SDK 래퍼가 아니다.** OpenAI/Anthropic/Gemini의 이벤트 스키마를 모른다. `--text-path` 같은 **경로 추출기**만 제공한다.
- **HTTP/2·WebSocket·brotli·zstd** 미지원. HTTP/1.1 + `gzip`/`deflate`/`identity`만.
- **바이트 오프셋 재개(Range)가 아니다.** 재개는 `Last-Event-ID` 헤더와 부분 텍스트 이어쓰기다. 서버가 `Last-Event-ID`를 무시하면 중복이 생길 수 있고, 이 도구는 `id`가 같은 이벤트만 중복 제거한다(§5.7).
- **프록시 설정을 읽지 않는다.** `HTTP_PROXY`/`HTTPS_PROXY` 자동 사용 없음. 필요하면 사용자가 프록시 앞단에서 처리한다.
- **응답 내용의 의미 검증을 하지 않는다.** 그건 `output-guard`의 일이다. 여기서는 "완전한 JSON인가"까지만 본다.
- **요청을 저장하지 않는다.** `partial.json`에는 마스킹한 URL·메서드·지문만 남기고, 헤더·본문은 저장하지 않는다(§8.9). 재개는 같은 헤더·본문을 CLI에서 다시 지정한다.

### 0.3 용어

| 용어 | 정의 |
|---|---|
| **이벤트(event)** | 빈 줄로 끝나는 SSE 블록이 디스패치한 단위. `data`·`event`·`id`·`retry`를 가진다 |
| **꼬리(tail)** | 아직 빈 줄을 만나지 못한, 버퍼에 남은 텍스트. **버리면 안 되는 것** |
| **부분(partial)** | 중단 시점까지 디스패치된 이벤트들의 텍스트 + 꼬리 + 메타데이터의 저장본 |
| **완료(complete)** | ① `[DONE]`을 봤거나 ② 깨끗한 EOF에서 꼬리가 비어 있고 `--require-done`이 아니거나 ③ `204 No Content`를 받은 상태. 셋 다 `stop_reason=done`, exit 0 |
| **중단(stop)** | 취소·데드라인·전송 오류·프로토콜 위반·저장 실패로 루프를 빠져나온 상태. 저장소가 있으면 항상 부분 저장을 시도한다 |
| **재개(resume)** | 저장된 `last_event_id`로 다시 연결해 **앞부분을 붙여** 이어쓰는 것 |
| **꼬리 종류(tail_kind)** | `none` \| `incomplete` \| `invalid` \| `truncated`. `none`은 꼬리 없음, `incomplete`는 SSE 문법상 이어질 수 있음, `invalid`는 접두가 맞지 않는 쓰레기, `truncated`는 64 KiB 상한으로 저장본이 잘림 |

### 0.4 설계 원칙 5개

1. **꼬리를 절대 버리지 않는다.** 파서는 미완성 텍스트를 `pending`으로 노출하고, 저장기는 그것을 `tail`로 남긴다.
2. **중단은 정상 상태다.** 취소·타임아웃·끊김은 예외적으로 조용히 사라지는 것이 아니라, `stop_reason` + 부분 파일 + 재개 명령으로 **관찰 가능**해야 한다.
3. **완료와 미완성을 섞지 않는다.** 미완성 JSON은 `preview`일 뿐이며 `is_complete`/`--strict`를 통과하지 못한다. 저장·등록은 완료 후에만.
4. **모든 자원은 `finally`에서 닫는다.** 응답·연결·파일·락. 예외 경로에서 소켓이 새면 서버는 계속 토큰을 만든다.
5. **표준 라이브러리만, `assert` 없이, Python 3.10+, Windows/Linux 동일 동작.** 외부 패키지 0개, 라이브러리 코드의 네트워크는 소켓 하나뿐.

### 0.5 v1.1 개정 대장 (감사 항목 → 조치)

> 재감사자는 이 표로 "빠뜨린 항목이 없는지"를 확인한다. **모든 행이 v1.1 본문에 반영되어 있다.**

#### 치명 (4/4)

| 항목 | v1.0 문제 | v1.1 조치 | 절 |
|---|---|---|---|
| **C-1** | `[DONE]` 없는 정상 EOF·`204`가 `EOF`→`complete=False`→exit 2 | 읽기 루프 종료 판정을 `[DONE] → DONE`, `꼬리 없음 + require_done=False → DONE(complete)`, `꼬리/require_done → EOF + SG-T006/SG-T011` 순으로 고정. `204`는 `HEADERS → DONE`(events 0, complete). `close_error`로 잘린 UTF-8도 이벤트 보존 후 처리 | §2.1, §3.4, §5.4, §5.9, §9.7 |
| **C-2** | `atomic_write`가 최종 실패에서 `PermissionError`를 그대로 올림(dead `else`), `fetch`는 `StoreError`만 잡아 비상 저장·exit 7 미실행 | 재시도 소진 시 `StoreError(SG-S002) from exc`. `save()`는 `OSError`를 `SG-S001`로 감싼다. `fetch`의 `finally`는 `(StoreError, OSError)`를 잡아 비상 경로를 부른다 | §3.7, §5.9, §8.4, §8.5, §8.6 |
| **C-3** | `exit_code_for_result`가 `result.error`를 먼저 반환해 `--allow-partial`이 도달 불가 | 허용 코드 집합(`_ALLOW_PARTIAL_CODES`)으로 2/3/4/5만 0으로 바꾼다. 1·7·9·10은 절대 바꾸지 않는다 | §9.7 |
| **C-4** | 전역 옵션이 서브커맨드 앞에 오면 서브파서 기본값이 덮어씀(`Namespace(json=False)`) | 부모 파서에만 기본값, 서브파서 사본은 `default=argparse.SUPPRESS`. 정확한 코드와 회귀 테스트 2개 | §9.1, §13.2 |

#### 중대 (18/18)

| 항목 | v1.1 조치 | 절 |
|---|---|---|
| **M-1** | `on_event` 예외를 `_CallbackError`로 감싸 `finally` 저장 후 **원 예외 재전파** | §3.5, §5.9 |
| **M-2** | SIGINT 핸들러가 `token.cancel()` 후 **`KeyboardInterrupt`를 던진다**(블로킹 호출 즉시 중단, PEP 475 재시도 없음). CLI는 `catch_keyboard=True`로 `SG-C002`→exit 4. 두 번째 신호는 `os._exit(130)`. 지연 서술을 실제와 일치 | §6.1, §6.2, §6.3, §11.5 |
| **M-3** | 연결 timeout을 `deadline.timeout_for()`로 클램프, `--deadline 0`은 `SG-U004`, `args.deadline is not None`으로 판정, 저장 구간 초과는 `warnings`에 기록 | §5.1, §5.2, §9.2, §9.7 |
| **M-4** | `_ZlibReader`가 `decompress(data, min(64 KiB, room))` + `unconsumed_tail` 루프로 **호출당 상한**을 지키고 `decoded_total`을 센다 | §5.5, §13.3 S-1 |
| **M-5** | `deflate`는 첫 2바이트로 zlib/raw를 **판정**하고, 첫 `decompress`가 실패하면 후보를 한 번만 뒤집는다(무한 재시도 금지) | §5.4, §5.5 |
| **M-6** | **A안**: 버퍼 끝에서 끝나는 값은 보류하고 `finish()`에서 확정. §7.4의 `pieces`는 **`finish()` 이후** 값. J8·J9·`test_number_not_split` 동시 성립, `1e`가 `1`로 새는 문제도 제거 | §3.6, §7.2, §7.4 |
| **M-7** | `fingerprint()`를 `method\nurl(원본)\nsha256(body)`의 SHA-256으로 **정의**(§8.9). 헤더는 넣지 않는다 | §3.1, §8.9 |
| **M-8** | `append_events(..., start_index=)` + 파서 `start_index` + 재개 시 `meta.events`에서 이어 셈. `PartialStore.next_index()`로 복원(v1.2에서 이름·정의 변경 — §0.8) | §3.4, §3.7, §8.3, §8.7 |
| **M-9** | **스키마 2**: 텍스트는 `text.part`에 append(체크포인트마다 fsync), `partial.json`은 카운터·해시만. 체크포인트 총 쓰기량이 스트림 크기에 선형. **v1.2에서 커밋 경계를 명시(M-19)** — `text_bytes`는 커밋된 길이 | §8.3, §8.5, §13.2 |
| **M-10** | `--text-path` 전량 미스 → `SG-J004`(exit 6), 일부 미스 → `warnings` + `to_dict()["skipped"]`, 요약에 "0/N" 표시 | §3.1, §9.2, §9.6, §12.1 |
| **M-11** | `--no-text` 추가. `--json` 단독(`--json --no-text`)이 정상 동작, selftest도 그 조합 | §9.1, §9.2, §10.2 |
| **M-12** | 비상 저장은 `tempfile.mkstemp`(예측 불가 이름, 0600) + `tempfile.gettempdir()`. `--state-dir` 아래를 먼저 시도 | §8.6 |
| **M-13** | 하드 게이트 G의 단언을 `{partial.json, events.jsonl, text.part, result.txt} ∪ {.tmp-*}`로 바꾸고, `ensure_run`이 **stale `.tmp-*`를 정리**한다 | §8.5, §13.3 G |
| **M-14** | `MockSSEServer.Response.chunks`를 `Iterable[bytes] | Callable[[], Iterator[bytes]]` + `repeat_last`로 확장(무한 heartbeat 가능) | §13.4 |
| **M-15** | 부록 A의 별도 `stream-guard.yml` **폐기**. 루트 `.github/workflows/ci.yml`의 `TOOLS`+`case`+루트 `README.md` 패치 블록으로 대체(구현 에이전트는 푸시하지 않는다) | 부록 A, §14 P8 |
| **M-16** | `tests/test_models.py` 신설(`mask_url`·`fingerprint`·`to_dict`), `warnings`/`message`/`hint`도 마스킹 대상, 재개 힌트를 **실행 가능한 형태**로 | §9.2, §12.2, §13.2 |
| **M-17** | `StreamGuardError.__init__(message, *, code=None, detail=None, hint=None)` — 인스턴스 코드 오버라이드, `to_dict()`는 인스턴스 값 | §3.2 |
| **M-18** | `_checkpoint(...)` 시그니처 확정, `PartialStore.update_meta()`로 직전 meta 병합(created_at·attempts·resume_offsets 보존), `_cancellable_sleep` 이름 통일, `_sse_tail_kind()`를 §4.8 정식 함수로 | §3.7, §4.8, §5.9 |

#### 경미 (20/20)

| 항목 | v1.1 조치 | 절 |
|---|---|---|
| L-1 | `bytes_offset` 정의를 "디코드 후 재인코딩 바이트(BOM 제외)"로 고정 | §3.1, §4.4, §13.2 |
| L-2 | `bytes_decoded`는 리더가 센 값 하나로 단일화(§4.5의 중복 문장 삭제) | §3.1, §5.4 |
| L-3 | 두 번째 Ctrl+C는 `os._exit(130)` 하나로 통일 | §6.2, §11.5 |
| L-4 | 종료 순서를 "읽기 중단 → 응답/소켓 close → 파서 final flush → 저장"으로 확정하고 §6.5를 그에 맞춤(이미 읽은 바이트는 메모리에 있다) | §5.9, §6.5 |
| L-5 | `parse --events`는 `SSEEvent.to_dict()` 키로 출력(예시 수정) | §9.3 |
| L-6 | 예시의 `--data @file` → `--data-file file` | §9.8 |
| L-7 | 테스트 개수 전면 재계산(§13.2 머리글·DoD·P8 기준을 같은 수로). **v1.2: M-19·M-20·M-21의 신규 4개를 더해 278개**(16+62+10+12+35+12+11+33+27+36+8+9+7) | §13.2, §14, §15 |
| L-8 | `run_id` 정규식에 Windows 예약 이름·끝 마침표/공백 거부 추가 | §8.2 |
| L-9 | 리다이렉트 자격증명 제거는 `(scheme, host, port)` 3-튜플 비교 | §5.3 |
| L-10 | 리다이렉트의 비-http `Location`은 `TransportError(SG-T007)` | §5.3 |
| L-11 | 재연결 간 `max_events` 누적: 파서 `start_index`/`initial_events`로 셈 | §3.4, §4.6 |
| L-12 | `--run-id` + `--no-save-partial`은 `SG-U003`, `fetch`는 `store is not None`일 때만 `ensure_run` | §5.9, §9.2 |
| L-13 | `feed`도 `RecursionError`를 잡아 꼬리로 남긴다 | §7.2 |
| L-14 | `store.py`에 `time`·`tempfile`·`Callable`, `client.py`에 `zlib`·`socket`·`replace`·`OrderedDict` import 명시. **v1.2(N-1)에서 두 모듈의 import 블록을 완전한 코드로 대체** | §3.5, §3.7 |
| L-15 | 의존 그래프에서 `client → partialjson` 간선 삭제, `exit_code_for`는 `errors` 단일 소스 | §1.1, §3.2, §9.7 |
| L-16 | `parse`는 64 KiB read 루프, P1 파일 수 14, `--version`은 `SystemExit`, BrokenPipe 후 stdout을 devnull로 교체 | §9.1, §9.3, §14 P1 |
| L-17 | `atomic_write`가 0600으로 `chmod`, `events.jsonl`·`text.part` 생성 직후 `chmod 0600` | §8.4, §8.5 |
| L-18 | torn-write 테스트는 POSIX `SIGKILL` / 그 외 `proc.kill()` | §13.2 |
| L-19 | 메모리 문구와 테스트 상한을 모두 "12 MiB"로 통일 | §4.6 |
| L-20 | E18은 `data` 원문(`" [DONE] "`) 유지 표기 | §4.7 |

#### 이식성·보안·상태 전이

| 항목 | v1.1 조치 | 절 |
|---|---|---|
| T-1 | BOM 제거 플래그는 **텍스트가 비어 있지 않을 때만** 확정(`_bom_checked`), BOM 3바이트 분할 테스트 | §4.2, §13.2 |
| T-2 | `os.replace` 잠금 → C-2 수정 | §8.4 |
| T-3 | `$TMPDIR` 대신 `tempfile.gettempdir()` | §8.6 |
| T-4 | `run_id` 예약 이름·끝 점 거부 | §8.2 |
| T-5 | `SIGKILL` 테스트 분기, `SIGTERM` 핸들러 `try/except` | §11.5, §13.2 |
| T-6 | 타이머 해상도 여유(≤1.5초) 유지 | §11.6 |
| T-7 | 다른 스레드 소켓 close 금지 유지 | §11.4 |
| T-8 | `.gitattributes` 사본은 "최소 규칙"임을 주석으로 명시 | §1.5 |
| T-9 | `--out` 임시 이름 규칙 `.<name>.sg-tmp` 문서화 | §9.2 |
| S-1 | gzip 팽창 상한(M-4) | §5.5 |
| S-2 | 비상 저장 0600·예측 불가 이름(M-12) | §8.6 |
| S-3 | `mask_url`·`warnings` 마스킹·테스트(M-16) | §12.2, §13.2 |
| S-4 | 포트 변경 시 자격증명 제거(L-9) | §5.3 |
| S-5 | 재개 힌트 실행 가능 형태(M-16) | §9.2 |
| S-6 | `max_total_bytes` 기본값은 무제한임을 명시하고 CLI 옵션으로 노출(권장 상한 예시) | §9.2, §16.1 |
| S-7 | `--insecure` 경고를 `warnings`에 강제 포함 | §5.1 |
| S-8 | 4xx 본문 스니펫도 `_mask_secrets`를 거친다 | §5.4, §12.2 |
| S-9 | `Host` 무시·CR/LF 거부 유지 | §5.1 |
| 상태 전이 | §2.1 표에 `INIT→STORE`, `CONNECTING→DEADLINE`, `HEADERS→CANCELLED/DEADLINE`, `204→DONE`, `DONE 후 feed`, `STORE 후 소켓 닫힘` 행 추가 | §2.1 |

### 0.6 v1.0에서 계약이 바뀐 지점 (구현자는 여기부터)

1. **정상 EOF는 성공이다.** `[DONE]`이 없어도 꼬리가 없으면 `stop_reason=done`, `complete=True`, exit 0.
2. **저장 파일이 4개다.** `text.part`(부분 텍스트 append)가 추가되고 `partial.json`에서 `text` 필드가 빠진다(`schema: 2`).
3. **`append_events`는 `start_index`를 받는다.** 이벤트 `index`는 run 전체에서 유일하다.
4. **`PartialJSONParser.feed()`는 버퍼 끝에서 끝난 값을 보류한다.** 조각 확정은 `finish()`(또는 다음 `feed`)에서. §7.4의 `pieces`는 `finish()` 이후 값이다.
5. **SIGINT는 `KeyboardInterrupt`로 즉시 전파된다.** 핸들러는 취소 표시 후 예외를 던진다(억제하지 않는다).
6. **전역 옵션은 서브파서에서 `SUPPRESS`** 로 정의된다. `--json`·`--quiet`·`--debug`·`--state-dir`·`--no-color`.
7. **`--no-text`가 생겼고 `--json`은 그 옵션 없이 `--out`을 요구한다.**
8. **`--text-path`가 전부 빗나가면 exit 6(`SG-J004`)이다.** 조용한 빈 답을 만들지 않는다.
9. **`_checkpoint` 시그니처가 문서에 있다.** `PartialMeta`를 새로 만들지 않고 `update_meta()`로 병합한다.
10. **CI는 부록 A의 별도 워크플로가 아니라 루트 `ci.yml` 패치다.**

### 0.7 v1.2 개정 대장 (재감사 M-19~M-21 · N-1~N-6 → 조치)

> 재감사자는 이 표로 v1.2가 남은 9건을 모두 닫았는지 확인한다. v1.1 대장(§0.5)의 42건은 그대로 유효하며, v1.2는 그중 M-9·L-7·L-14의 부작용만 손봤다.

| 항목 | v1.1 문제 | v1.2 조치 | 절 |
|---|---|---|---|
| **M-19** | `text.part` append와 `partial.json` 교체가 원자적이지 않아 두 값이 어긋나고, 재개가 정상 크래시를 `SG-S004`로 판정. 게이트 G의 `text_sha256` 단언이 확률적으로 실패 | `text_bytes`를 **커밋된 길이**로 정의. 재개는 `text.part[:text_bytes]`만 해시 비교하고 초과분(≤1체크포인트)은 **미커밋 꼬리**로 채택(경고). G·`test_s2_torn_write` 단언을 "커밋 접두 해시 일치 + 초과분 UTF-8 유효 + 창 ≤1체크포인트"로 교체. 신규 테스트 2개 | §8.3, §8.5, §8.7, §8.8, §13.2, §13.3 G |
| **M-20** | `fetch --events`가 기본 `--text`와 같은 stdout에 섞여 NDJSON이 깨진다 | `--events`는 **stdout에 관해 `--no-text`를 함의**한다. `--text` 명시는 `SG-U003`, `--out`을 주면 텍스트는 파일로만 간다. `test_fetch_events_ndjson`을 `--events` 단독으로 고정 + 거부 테스트 1개 | §9.2, §13.2 |
| **M-21** | §5.7·§5.8·§5.9가 서로 다른 읽기 루프를 말하고 `_open_and_stream`은 정의가 없다 | **`_read_events` 단일 루프**로 확정. `_StreamState`가 파서·연결·카운터·중복 제거·종단 판정을 소유하고, `fetch`는 소비자(emit·체크포인트·`finally` 저장)다. `_open_and_stream` **삭제**, `_checkpoint`에서도 파서 인자 제거. 양쪽 동치 테스트 1개 | §5.7, §5.8, §5.9, §5.10, §13.2 |
| N-1 | `client.py`·`store.py` import 블록 누락(`NameError`) | 두 모듈의 import 블록을 **완전한 코드**로 교체(§3.5·§3.7). `cli.py`도 같은 방식(§9.1) | §3.5, §3.7, §9.1 |
| N-2 | `_cancellable_sleep` 반환값을 §5.7은 검사, §5.9는 버림 | **반환값을 버리는 쪽**으로 통일(`None` 반환). 취소는 다음 `_check_stop()`이 잡는다 | §5.7, §5.10 |
| N-3 | `TextCollector.found` 정의 없음 | `found: int`(경로에서 값을 찾은 이벤트 수)를 명시 | §9.2 |
| N-4 | `text_bytes`·`text_sha256`·`text_truncated`를 누가 채우는지 없음 | "커밋 시 스토어가 `text.part` 기준으로 직접 채운다"를 계약으로 명시 | §3.7, §5.9, §8.5 |
| N-5 | 9번째 도구 추가 후에도 "8개 도구" 문자열 4곳이 남는다 | 부록 A.2에 **8개→9개 4곳 갱신** 항목 추가(ci.yml 주석 2·루트 README 2) | 부록 A.2 |
| N-6 | `resumed_from = run_id if text_prefix else None` — 텍스트가 0자인 run 재개가 null | 재개 **여부 플래그**(`resumed`) 기준으로 계산 | §5.9 |

### 0.8 v1.1에서 계약이 바뀐 지점 (M-19·M-20·M-21)

1. **`text_bytes`는 "커밋된 길이"다.** `text.part`는 커밋 지점보다 최대 1체크포인트 앞설 수 있고, 그 초과분은 손상이 아니라 **미커밋 꼬리**다(재개가 채택).
2. **`--events`는 stdout 텍스트를 끈다.** `--text`를 명시하면 `SG-U003`이고, `--out`은 텍스트를 파일로만 받는다.
3. **읽기 루프는 `_read_events` 하나다.** `fetch`와 `iter_events`는 같은 제너레이터를 소비하므로 재연결·중복 제거·C-1 판정·index 증가가 동일하다.
4. **중복 제거는 `_read_events`가 한다.** `iter_events`도 재전송된 이벤트를 내지 않는다(`fetch`만 하던 일이 이제 공통이다).
5. **`events_count()`가 아니라 `next_index()`다**(store API 이름 변경): 중복 제거로 index 번호가 빌 수 있어 "줄 수"가 곧 다음 번호가 아니다.
6. **`_cancellable_sleep`은 `None`을 돌려준다**(취소는 다음 `_check_stop`).
7. **테스트는 278개다**(§13.2).

---

## 1. 저장소 구조

```
stream-guard/
├── README.md
├── pyproject.toml
├── .gitignore
├── .gitattributes                  # 루트 규약의 최소 사본
├── bin/
│   ├── stream-guard                # POSIX sh 런처
│   └── stream-guard.cmd            # Windows 런처 (python → py -3 폴백)
├── docs/
│   ├── PLAN.md                     # 이 문서(구현 후 복사)
│   ├── ARCHITECTURE.md             # 모듈 의존·상태 기계·자원 수명 한 장(루트 README 규약)
│   ├── CI-PATCH.md                 # 루트 ci.yml/README 패치 블록 + "워크플로는 사용자가 올린다"(부록 A)
│   └── RUNBOOK.md                  # "답이 잘렸을 때 / Stop 뒤 과금 / 재개" 절차
├── stream_guard/
│   ├── __init__.py                 # __version__, 공개 API 재수출
│   ├── __main__.py                 # python -m stream_guard
│   ├── models.py                   # dataclass·Enum (패키지 내부 import 없음)
│   ├── errors.py                   # 예외 계층·오류 코드·종료 코드 (models만 import)
│   ├── cancel.py                   # CancelToken, Deadline
│   ├── sse.py                      # SSEParser, iter_sse_events, parse_sse_bytes, sse_tail_kind
│   ├── client.py                   # StreamRequest 처리, StreamClient, _RawReader, _ZlibReader
│   ├── partialjson.py              # PartialJSONParser, classify_tail
│   ├── store.py                    # PartialStore, PartialMeta, atomic_write
│   ├── doctor.py                   # run_doctor
│   ├── selftest.py                 # run_selftest
│   └── cli.py                      # argparse, 5개 서브커맨드, 종료 코드, TextCollector
├── tests/
│   ├── __init__.py
│   ├── support.py                  # MockSSEServer, chunk helpers, run_cli
│   ├── test_models.py              # mask_url·fingerprint·to_dict (v1.1 신설)
│   ├── test_sse_parser.py
│   ├── test_sse_unicode.py
│   ├── test_cancel_deadline.py
│   ├── test_client_http.py
│   ├── test_client_gzip.py
│   ├── test_client_reconnect.py
│   ├── test_partial_json.py
│   ├── test_store.py
│   ├── test_cli.py
│   ├── test_doctor_selftest.py
│   ├── test_portability.py
│   └── test_static.py
└── reports/                        # selftest/doctor 결과(커밋하지 않음)
```

### 1.1 모듈 의존 방향 (역참조 금지)

```
cli ─► selftest ─► doctor
 │        │           │
 │        └─────┬─────┘
 ▼              ▼
client ─► sse ─► models
 │  │              ▲
 │  └─► cancel ────┘
 ├─► store ────────┘
 └─► errors ───────┘
        errors ◄── (모두)
```

- `models.py`와 `errors.py`는 **패키지 내부 모듈을 import하지 않는다**(`errors`는 `models`만 import).
- `sse.py`는 소켓·파일·스레드를 모른다. **순수 함수 + 상태 기계**다.
- `client.py`만 `http.client`·`socket`·`ssl`·`zlib`을 import한다.
- `store.py`만 파일을 쓴다. `cli.py`만 `sys.argv`·`signal`을 만진다. (예외: §8.6 비상 저장의 `tempfile.mkstemp`는 `client._emergency_save`가 직접 쓴다 — 저장 경로가 이미 실패한 상황이라 스토어에 맡기지 않는다.)
- **`client.py`는 `partialjson.py`를 import하지 않는다**(v1.0 다이어그램의 간선 삭제 — `--json-events`는 범위 밖, §16.3).
- **종료 코드 표는 `errors.py`가 단일 소스**다. `cli.py`는 `errors.exit_code_for()`를 부르고 자체 `_REASON_EXIT`를 두지 않는다.

### 1.2 `pyproject.toml` (정확한 내용)

```toml
[build-system]
requires = ["setuptools>=61"]
build-backend = "setuptools.build_meta"

[project]
name = "stream-guard"
version = "0.1.0"
description = "Stdlib-only SSE client: keep the tail, propagate cancel, save the partial"
readme = "README.md"
requires-python = ">=3.10"
dependencies = []
authors = [{ name = "윤준혁" }]
keywords = ["sse", "server-sent-events", "streaming", "cancel", "partial-json"]
classifiers = [
  "Programming Language :: Python :: 3",
  "Programming Language :: Python :: 3 :: Only",
  "Operating System :: OS Independent",
]

[project.scripts]
stream-guard = "stream_guard.cli:main"

[tool.setuptools]
packages = ["stream_guard"]
```

- **설치 없이도 동작해야 한다**: `bin/stream-guard`가 `PYTHONPATH`를 잡고 `python -m stream_guard`를 실행한다. `pip install -e .`는 선택 사항이며, 오프라인에서도 `pyproject.toml`은 메타데이터일 뿐이다.
- `pyproject.toml`에 `[tool.pytest]`를 두지 않는다. 테스트는 `unittest`만 쓴다.
- **루트 CI 정합성**: 루트 `ci.yml`은 `PYTHONPATH: .` + `working-directory: stream-guard`로 `python -m unittest discover -s tests`·`python -m stream_guard selftest`·`doctor`를 돌린다. `pyproject.toml`은 설치되지 않으므로 **빌드 백엔드가 CI에 영향을 주지 않는다**(부록 A).

### 1.3 런처 두 개 (정확한 내용)

`bin/stream-guard`:

```sh
#!/bin/sh
# POSIX launcher. Works from a checkout as well as an installed package.
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if ! python3 -c "import stream_guard" >/dev/null 2>&1; then
  PYTHONPATH="$here/..${PYTHONPATH:+:$PYTHONPATH}"
  export PYTHONPATH
fi
exec python3 -m stream_guard "$@"
```

`bin/stream-guard.cmd`:

```bat
@echo off
setlocal
set "HERE=%~dp0"
where python >nul 2>nul && (set "PY=python") || (set "PY=py -3")
%PY% -c "import stream_guard" >nul 2>nul || set "PYTHONPATH=%HERE%..;%PYTHONPATH%"
%PY% -m stream_guard %*
exit /b %ERRORLEVEL%
```

### 1.4 `.gitignore`

```
__pycache__/
*.py[cod]
reports/*.json
reports/*.txt
.stream-guard/
partials/
.coverage
```

### 1.5 `.gitattributes` (stream-guard 디렉터리 사본)

```
# 루트 .gitattributes의 최소 사본. 루트가 이미 * text=auto eol=lf를 강제하므로
# 이 파일은 도구 폴더만 따로 복사될 때를 위한 것이다(전체 규칙을 대체하지 않는다).
* text=auto eol=lf
*.cmd text eol=crlf
*.bat text eol=crlf
*.png binary
*.gz binary
```

> 바이트 계약 테스트는 없지만, 테스트 픽스처의 바이트 비교가 플랫폼에 흔들리지 않도록 LF를 고정한다.

---

### 1.6 `README.md` 목차 (정확히 이 순서)

1. **한 줄 소개** — "꼬리를 보존하고, 취소를 전파하고, 부분을 저장하는 stdlib SSE 클라이언트"
2. **무엇을 보장하지 않는가** — 서버 측 취소 전파, 바이트 재개, HTTP/2·brotli
3. **설치 없이 실행** — `python -m stream_guard`, `bin/stream-guard`
4. **5개 명령** — 각 3줄 예시와 출력
5. **종료 코드 표** — §9.7의 표
6. **저장 파일 4개** — `partial.json`/`events.jsonl`/`text.part`/`result.txt`
7. **재개** — `--resume`, `Last-Event-ID`, 한계(요청 헤더·본문은 저장하지 않는다)
8. **Windows 메모** — UTF-8, `os.replace` 재시도, CRLF, stale `.tmp-*`
9. **보안** — 비밀 미기록, `--insecure` 경고, 마스킹 규칙
10. **개발** — 테스트 명령, selftest, doctor, CI(루트 `ci.yml`)

---

## 2. 데이터 흐름

```
 wire bytes ──► [HTTPResponse.read1] ──► [gzip/deflate 해제(상한)] ──► [UTF-8 증분 디코더]
                                                                          │
                                                                          ▼
                                                                 [SSEParser: 줄 스캔]
                                                                   │            │
                                                             완성 이벤트      미완성 꼬리
                                                                   │            (pending)
                                                                   ▼
                                                 ┌───────────┬───────────┬──────────────┐
                                                 ▼           ▼           ▼              ▼
                                            화면/NDJSON   텍스트 수집   events.jsonl   PartialStore
                                                 │           │                     (체크포인트·text.part)
                                                 ▼           ▼
                                            --out 파일    --text-path 추출
```

핵심은 **두 개의 경계**다.

1. **바이트 → 텍스트 경계**: 증분 디코더가 문자 중간 절단을 흡수한다.
2. **텍스트 → 이벤트 경계**: 파서가 빈 줄을 볼 때만 디스패치하고, 못 본 텍스트는 꼬리로 남긴다.

### 2.1 스트림 상태 전이표

상태는 `StreamClient` 내부의 `_StreamState`(§5.8)이며, 외부에는 `StreamResult.stop_reason`으로만 보인다. 상태 전이는 **`_read_events`(유일한 읽기 루프)가 일으키고**, `fetch`는 그 상태를 읽어 텍스트·저장을 엮는다(M-21). **종단 상태**(DONE·EOF·CANCELLED·DEADLINE·TRANSPORT·PROTOCOL·STORE·INTERNAL)에 들어가면 제너레이터의 `finally`가 소켓을 닫고, `fetch`의 `finally`가 `tail` 확정 → 최종 저장 → 반환 순서로 끝난다.

| 현재 상태 | 사건 | 조건 | 다음 상태 | 부수 효과 |
|---|---|---|---|---|
| `INIT` | `fetch()` 시작 | — | `CONNECTING` | `run_id` 확정(`store`가 있으면 `ensure_run`) |
| `INIT` | `ensure_run` 실패(권한/경로) | `StoreError` | `STORE` | `SG-S001`, 소켓을 **열지 않는다** |
| `INIT` | 취소 토큰이 이미 취소됨 | `cancel.is_cancelled` | `CANCELLED` | 연결 시도 **안 함**, `SG-C001` |
| `INIT` | 데드라인 이미 만료 | `deadline.expired()` | `DEADLINE` | 연결 시도 안 함, `SG-D001` |
| `CONNECTING` | TCP/TLS 성공, 요청 전송 | — | `HEADERS` | 소켓 timeout을 헤더 상한으로 설정 |
| `CONNECTING` | 연결 실패 | `OSError`/`ssl.SSLError` | `TRANSPORT` | `SG-T001`/`SG-T002` |
| `CONNECTING` | 취소 | 토큰 | `CANCELLED` | `SG-C001`, 소켓 close |
| `CONNECTING` | 연결 timeout(데드라인으로 클램프된 값) | `deadline.expired()` | `DEADLINE` | `SG-D001` |
| `HEADERS` | 2xx + 본문 | — | `STREAMING` | `Content-Encoding`에 따라 리더 선택 |
| `HEADERS` | `204 No Content` | `status == 204` | `DONE` | 이벤트 0, `complete=True`, exit 0 |
| `HEADERS` | 3xx + `Location` | `redirects_left > 0` | `CONNECTING` | 메서드 재작성(§5.3) |
| `HEADERS` | 4xx/5xx | — | `TRANSPORT` | 본문 4 KiB까지 읽어 **마스킹 후** 메시지에 포함, `SG-T003` |
| `HEADERS` | 헤더 대기 중 취소 감지 | 토큰(폴링 옵션 또는 SIGINT) | `CANCELLED` | `SG-C001`/`SG-C002` |
| `HEADERS` | 헤더 대기 중 데드라인 | — | `DEADLINE` | `SG-D001` |
| `HEADERS` | 헤더 대기 timeout | 취소/데드라인 아님 | `TRANSPORT` | `SG-T005` |
| `STREAMING` | 청크 도착 | 길이 > 0 | `STREAMING` | `bytes_read += n`, 파서에 feed, 이벤트 emit |
| `STREAMING` | 읽기 poll timeout | 취소/데드라인 아님, 진행 있음 | `STREAMING` | 계속 |
| `STREAMING` | 취소 감지 | — | `CANCELLED` | `SG-C001`/`SG-C002`, 부분 저장 |
| `STREAMING` | 데드라인 만료 | — | `DEADLINE` | `SG-D001`, 부분 저장 |
| `STREAMING` | `[DONE]` 디스패치 | — | `DONE` | 남은 바이트는 읽지 않고 닫음, `complete=True` |
| `STREAMING` | EOF, 꼬리 없음 | `require_done=False` | `DONE` | **정상 완료 경로**(`complete=True`, exit 0) |
| `STREAMING` | EOF, 꼬리 없음 | `require_done=True` | `EOF` | `SG-T011` |
| `STREAMING` | EOF, 꼬리 있음 | — | `EOF` | `SG-T006`, 꼬리 저장 |
| `STREAMING` | `IncompleteRead`/reset | — | `TRANSPORT` | `SG-T006`, 부분 저장 |
| `STREAMING` | 버퍼 상한 초과 | `pending_bytes > max_event_bytes` | `PROTOCOL` | `SG-P001`, 부분 저장 |
| `STREAMING` | UTF-8 오류(최종 flush) | — | `PROTOCOL` | `SG-P004`, 그때까지 이벤트·꼬리 보존 |
| `STREAMING` | gzip/deflate 팽창 상한 | — | `PROTOCOL` | `SG-P007`, 부분 저장 |
| `STREAMING` | 체크포인트 실패 | `StoreError` | `STORE` | `SG-S002`, **즉시 중단**(소켓은 `finally`에서 닫힘) |
| `STREAMING` | EOF/전송 오류 + 재연결 남음 | `max_reconnects > attempt` | `RECONNECTING` | `Last-Event-ID` 갱신 |
| `RECONNECTING` | 대기 종료 | — | `CONNECTING` | 백오프, 시도 횟수 +1 |
| `RECONNECTING` | 취소/데드라인 | — | `CANCELLED`/`DEADLINE` | 부분 저장 |
| `DONE` | 이후 `feed` 호출 | — | `DONE` | 이벤트를 만들지 않고 바이트만 센다 |
| 임의 | `KeyboardInterrupt` | CLI(`catch_keyboard=True`) | `CANCELLED` | `SG-C002`, 부분 저장 후 exit 4 |
| 임의 | `KeyboardInterrupt` | 라이브러리(`catch_keyboard=False`) | — | `finally` 저장 후 **원 예외 재전파** |
| 임의 | 최종 저장 실패 | `StoreError`/`OSError` | `STORE` | `SG-S001`/`SG-S002` + 비상 경로(§8.6), **소켓은 이미 닫힘** |
| 임의 | 예상 못 한 예외 | — | `INTERNAL` | `SG-X001`, 부분 저장 시도 |

> **전이 금지**: `DONE`에서 `RECONNECTING`으로 가지 않는다. `[DONE]`을 본 뒤의 바이트는 읽지 않는다(서버가 keep-alive로 연결을 붙잡고 있어도 즉시 닫는다).
> **전이 금지**: `EOF`는 "깨끗한 EOF지만 완료 조건을 못 채움"일 때만 쓴다. 꼬리도 없고 `require_done`도 아니면 `DONE`이다(C-1).

---

## 3. 공개 API — 정확한 시그니처

> **규칙**: 여기 적힌 이름·매개변수·기본값을 바꾸지 않는다. 구현 중 필요하면 이 문서를 먼저 고친다. `...`는 구현부 생략 표시다.

### 3.1 `models.py`

```python
from __future__ import annotations

import enum
from dataclasses import dataclass, field
from typing import Any, Mapping


class StopReason(str, enum.Enum):
    DONE = "done"            # [DONE] 센티넬, 정상 EOF(꼬리 없음, require_done=False), 204
    EOF = "eof"              # 깨끗한 EOF지만 완료 조건 미충족(require_done 필요 또는 꼬리 있음)
    CANCELLED = "cancelled"
    DEADLINE = "deadline"
    TRANSPORT = "transport"
    PROTOCOL = "protocol"
    STORE = "store"
    INTERNAL = "internal"


@dataclass(frozen=True, slots=True)
class SSEEvent:
    index: int                  # run 전체 기준 0부터 증가(재연결·재개를 넘어 누적)
    event: str                  # 기본 "message"; [DONE]은 "done"
    data: str                   # data 줄들을 "\n"으로 합친 값(끝 개행 없음)
    event_id: str | None        # 이 이벤트에 id 필드가 있었으면 그 값
    retry_ms: int | None        # 이 이벤트에 retry 필드가 있었으면 그 값
    last_event_id: str | None   # 디스패치 시점의 last event ID 버퍼
    bytes_offset: int           # 빈 줄까지 소비한 누적 바이트(디코드 후 재인코딩 기준, BOM 제외)
    is_done: bool = False           # data.strip()이 [DONE]이면 True
    comments: tuple[str, ...] = ()   # 이 블록의 주석 줄(최대 8개, 디버깅용)

    def to_dict(self, *, include_data: bool = True) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class StreamRequest:
    url: str
    method: str = "GET"
    headers: Mapping[str, str] = field(default_factory=dict)
    body: bytes | None = None
    last_event_id: str | None = None

    def fingerprint(self) -> str: ...   # §8.9 (헤더는 넣지 않는다)


def mask_url(url: str) -> str:
    """userinfo 제거, 쿼리 값 `***`, fragment 제거. 로그·저장·요약용."""


@dataclass
class StreamResult:
    request: StreamRequest
    run_id: str | None
    status: int | None
    content_type: str | None
    stop_reason: StopReason
    complete: bool
    events: int              # run 전체 이벤트 수(재개·재연결 포함, start_index 기준)
    bytes_read: int          # 와이어 바이트(압축 해제 전, chunked 프레이밍 포함)
    bytes_decoded: int       # 압축 해제 후 · UTF-8 디코드 전 바이트(리더가 센 값)
    text_chars: int          # 수집한 data 문자 수(꼬리 제외, text_prefix 포함)
    last_event_id: str | None
    elapsed_sec: float
    tail: str                # 디스패치되지 않은 꼬리(최대 64 KiB)
    tail_kind: str           # "none"|"incomplete"|"invalid"|"truncated"
    partial_path: str | None
    error: StreamGuardError | None
    resumed_from: str | None
    reconnects: int
    warnings: list[str] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=dict)   # CLI는 항상 {"path":n,"invalid_json":m}을 채운다

    # ok=None이면 (complete and error is None)로 계산한다.
    # CLI는 최종 종료 코드에서 ok를 정해 넘긴다.
    def to_dict(self, *, ok: bool | None = None) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class JSONPiece:
    value: Any
    start: int     # 원문 문자 오프셋(포함)
    end: int       # 원문 문자 오프셋(배타)
    text: str      # value를 만든 원문 조각


@dataclass(frozen=True, slots=True)
class PartialJSONResult:
    pieces: tuple[JSONPiece, ...]   # finish() 시점에 확정된 전체 조각
    tail: str
    tail_kind: str            # "none"|"incomplete"|"invalid"
    preview: Any | None       # 꼬리를 닫아 복구한 값(추정). tail_kind != "incomplete"면 None
    repaired: bool            # preview가 원문 그대로가 아니라 복구된 것인지
```

**규칙**
- `models.py`는 `errors.py`를 import하지 않는다. `StreamResult.error`의 타입은 `from __future__ import annotations` + `if TYPE_CHECKING: from .errors import StreamGuardError`로만 참조한다(순환 방지).
- `SSEEvent`는 불변(frozen). 파서가 만든 뒤 수정하지 않는다.
- `to_dict()`는 **키 순서를 고정**한다(테스트가 `json.dumps` 결과를 비교할 수 있게). 직렬화는 `sort_keys=True`.
- `StreamResult.text`는 두지 않는다. 텍스트는 `on_event` 콜백 또는 CLI의 수집기가 소유하고, 저장은 `store.append_text()`가 한다(메모리 중복 방지).
- `warnings`·`error.message`·`error.hint`에 들어가는 URL은 **반드시 `mask_url()`을 거친다**(§12.2).
- `bytes_decoded`는 §5.4의 리더가 센 값 하나만 쓴다(§4.5의 "디코드된 텍스트의 UTF-8 바이트" 서술은 폐기 — L-2).

### 3.2 `errors.py`

```python
from __future__ import annotations

from typing import Any

from .models import StopReason

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_TRANSPORT = 2
EXIT_PROTOCOL = 3
EXIT_CANCELLED = 4
EXIT_DEADLINE = 5
EXIT_JSON = 6
EXIT_STORE = 7
EXIT_SELFTEST = 8
EXIT_INTERNAL = 9
EXIT_NOT_FOUND = 10
EXIT_INTERRUPTED = 130


class StreamGuardError(Exception):
    code: str = "SG-X001"
    exit_code: int = EXIT_INTERNAL

    def __init__(self, message: str, *,
                 code: str | None = None,
                 detail: dict[str, Any] | None = None,
                 hint: str | None = None) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code          # 인스턴스 오버라이드(M-17)
        self.detail: dict[str, Any] = dict(detail or {})
        self.hint = hint

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": str(self),
                "hint": self.hint, "detail": dict(self.detail)}


class UsageError(StreamGuardError):
    code = "SG-U001"; exit_code = EXIT_USAGE

class TransportError(StreamGuardError):
    code = "SG-T001"; exit_code = EXIT_TRANSPORT

class ProtocolError(StreamGuardError):
    code = "SG-P001"; exit_code = EXIT_PROTOCOL

class EventTooLargeError(ProtocolError):
    code = "SG-P001"

class LineTooLongError(ProtocolError):
    code = "SG-P002"

class DecodeError(ProtocolError):
    code = "SG-P004"

class TooManyEventsError(ProtocolError):
    code = "SG-P005"

class CancelError(StreamGuardError):
    code = "SG-C001"; exit_code = EXIT_CANCELLED

class DeadlineExceeded(CancelError):
    code = "SG-D001"; exit_code = EXIT_DEADLINE

class PartialJSONError(StreamGuardError):
    code = "SG-J001"; exit_code = EXIT_JSON

class StoreError(StreamGuardError):
    code = "SG-S001"; exit_code = EXIT_STORE

class ResumeMismatchError(StoreError):
    code = "SG-S003"

class NotFoundError(StoreError):
    code = "SG-S005"; exit_code = EXIT_NOT_FOUND

class InternalError(StreamGuardError):
    code = "SG-X001"; exit_code = EXIT_INTERNAL


_REASON_EXIT: dict[StopReason, int] = {
    StopReason.DONE: EXIT_OK,
    StopReason.EOF: EXIT_TRANSPORT,
    StopReason.CANCELLED: EXIT_CANCELLED,
    StopReason.DEADLINE: EXIT_DEADLINE,
    StopReason.TRANSPORT: EXIT_TRANSPORT,
    StopReason.PROTOCOL: EXIT_PROTOCOL,
    StopReason.STORE: EXIT_STORE,
    StopReason.INTERNAL: EXIT_INTERNAL,
}

_REASON_CODE: dict[StopReason, str] = {
    StopReason.DONE: "",
    StopReason.EOF: "SG-T011",
    StopReason.CANCELLED: "SG-C001",
    StopReason.DEADLINE: "SG-D001",
    StopReason.TRANSPORT: "SG-T006",
    StopReason.PROTOCOL: "SG-P001",
    StopReason.STORE: "SG-S001",
    StopReason.INTERNAL: "SG-X001",
}


def exit_code_for(reason: StopReason) -> int:
    """stop_reason → 종료 코드. **종료 코드의 단일 소스**(cli는 이 함수만 쓴다)."""
    return _REASON_EXIT.get(reason, EXIT_INTERNAL)


def error_code_for(reason: StopReason) -> str:
    """stop_reason의 기본 오류 코드(오류 객체가 없을 때 표시용)."""
    return _REASON_CODE.get(reason, "SG-X001")
```

**예외 계층 규칙**
- `DeadlineExceeded`는 `CancelError`의 하위다("시간이 다 됐다"도 취소의 한 종류, 정리 경로 동일). 종료 코드만 5로 구분한다.
- `ProtocolError` 하위는 **모두 같은 정리 경로**를 쓴다. 코드만 다르다.
- `KeyboardInterrupt`/`SystemExit`은 **절대 잡지 않는다**. `fetch()`가 `catch_keyboard=True`일 때만 `KeyboardInterrupt`를 잡아 `CancelError(SG-C002)`로 변환한다(CLI가 130이 아니라 4로 처리).
- `except Exception: pass` 금지. 정리 중 예외는 원 예외에 `__context__`로 붙이고 원 예외를 우선한다.
- 모든 호출부는 `code=` 키워드를 쓸 수 있다(M-17). `to_dict()`는 **인스턴스**의 `code`를 쓴다.

### 3.3 `cancel.py`

```python
from __future__ import annotations

import threading
import time
from typing import Callable

from .errors import CancelError, DeadlineExceeded


class CancelToken:
    """스레드 안전한 일회성 취소 신호."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._reason: str | None = None
        self._lock = threading.Lock()

    def cancel(self, reason: str = "cancel") -> bool:
        """처음 취소면 True, 이미 취소였으면 False. 예외를 던지지 않는다. 첫 사유 보존."""
    @property
    def is_cancelled(self) -> bool: ...
    @property
    def reason(self) -> str | None: ...
    def check(self) -> None:
        """취소였으면 CancelError(code="SG-C001", detail={"reason": self.reason})."""
    def wait(self, timeout: float | None) -> bool:
        """취소될 때까지 최대 timeout초. 취소됐으면 True."""
    def reset(self) -> None:
        """테스트 전용."""


class Deadline:
    """전체 벽시계 상한. monotonic 기준이라 시스템 시계 변경에 흔들리지 않는다."""

    def __init__(self, seconds: float | None, *,
                 clock: Callable[[], float] = time.monotonic) -> None:
        # None: 상한 없음. 0: 즉시 만료(테스트용, CLI에서는 SG-U004로 거부).
        # 음수: UsageError(SG-U004).
    @property
    def remaining(self) -> float | None:
        """남은 초. 상한 없으면 None. 만료면 0.0(음수 아님)."""
    def expired(self) -> bool: ...
    def check(self) -> None:
        """만료면 DeadlineExceeded("deadline exceeded", code="SG-D001")."""
    def timeout_for(self, per_op: float, *, floor: float = 0.001) -> float:
        """per_op과 남은 시간 중 작은 값. 만료면 DeadlineExceeded. floor 미만이면 floor."""
    @property
    def elapsed(self) -> float: ...
```

**정확한 의미**
- `timeout_for(per_op)`는 **매 소켓 작업 직전**(연결·헤더·read) 호출한다. 남은 시간이 0.002초면 0.002를 돌려주고, 그 작업이 timeout 나면 `expired()`가 참이 되어 `DeadlineExceeded`로 간다. 이것이 "소켓 timeout과 별도인 전체 deadline"의 구현이다.
- `Deadline(0)`은 즉시 만료(테스트용). CLI의 `--deadline`은 **0보다 커야** 하며, `0`·음수·`NaN`·`inf`는 `SG-U004`로 거부한다(판정은 CLI에서 `args.deadline is not None` — M-3, §9.2).
- `CancelToken.cancel()`은 **여러 번 불려도 안전**하고 첫 사유를 보존한다.
- `CancelToken.wait(t)`는 `Event.wait`를 쓴다. `KeyboardInterrupt`는 메인 스레드에서만 뜨므로, 백그라운드 스레드 취소는 이 메서드로 한다.

### 3.4 `sse.py`

```python
from __future__ import annotations

import codecs
from collections.abc import Iterable, Iterator

from .models import SSEEvent

DEFAULT_MAX_EVENT_BYTES = 2 * 1024 * 1024   # 2 MiB
DONE_SENTINEL = "[DONE]"


class SSEParser:
    def __init__(self, *,
                 max_event_bytes: int = DEFAULT_MAX_EVENT_BYTES,
                 max_events: int | None = None,
                 start_index: int = 0,
                 encoding: str = "utf-8",
                 strict_utf8: bool = True) -> None: ...

    def feed(self, chunk: bytes) -> list[SSEEvent]:
        """바이트 청크를 넣고 이번에 완성된 이벤트를 순서대로 돌려준다.
        완성되지 않은 텍스트는 내부 pending에 남긴다. 절대 버리지 않는다."""

    def close(self) -> list[SSEEvent]:
        """디코더를 final flush하고 남은 완성 이벤트를 돌려준다(멱등).
        꼬리는 pending_tail로 남으며 이벤트로 디스패치하지 않는다.
        final flush에서 잘린 멀티바이트가 있으면 **던지지 않고** close_error에 담는다
        (호출자가 이벤트를 먼저 emit한 뒤 확인한다 — E21)."""

    @property
    def pending_tail(self) -> str: ...
    @property
    def pending_event(self) -> SSEEvent | None: ...
    @property
    def pending_bytes(self) -> int: ...
    @property
    def last_event_id(self) -> str | None: ...
    @property
    def retry_ms(self) -> int | None: ...        # 마지막으로 본 retry 값(재연결 백오프용)
    @property
    def done_seen(self) -> bool: ...
    @property
    def close_error(self) -> DecodeError | None: ...
    @property
    def bytes_received(self) -> int: ...   # feed에 들어간 총 바이트
    @property
    def bytes_consumed(self) -> int: ...   # 줄로 소비한 바이트(<= received)
    @property
    def events_seen(self) -> int: ...
    @property
    def decode_errors(self) -> int: ...   # strict_utf8=False에서 대체한 문자 수
    def reset(self) -> None: ...


def iter_sse_events(chunks: Iterable[bytes], *,
                    parser: SSEParser | None = None,
                    stop_on_done: bool = True) -> Iterator[SSEEvent]: ...


def parse_sse_bytes(data: bytes, *,
                    parser: SSEParser | None = None) -> list[SSEEvent]: ...


def sse_tail_kind(tail: str) -> str:
    """SSE 수준 꼬리 분류: "none" | "incomplete" | "invalid" (최대 64 KiB면 "truncated"는 저장기가 붙인다)."""
```

**`feed` 계약**
- 반환 리스트는 **이번 호출에서 디스패치된 이벤트만** 담는다.
- `feed(b"")`는 no-op이며 `[]`를 돌려준다. EOF는 `close()`로 알린다.
- `feed`는 소켓·시간·스레드를 모른다. 같은 입력 순서면 항상 같은 출력이다(결정적).
- `max_event_bytes` 초과 → `EventTooLargeError`, `max_events` 초과 → `TooManyEventsError`. `max_events`가 `0` 또는 음수면 **무제한(`None`)** 으로 정규화한다.
- `start_index`는 이 파서가 만드는 첫 이벤트의 `index`다. 재연결·재개에서 `n`을 주면 `index`가 run 전체에서 이어진다(M-8, L-11). `events_seen`은 **이 파서가 만든 개수**(`0`부터)이고 `max_events` 검사도 파서 인스턴스 기준이므로, **`_read_events`**는 `start_index=state.next_index`, `max_events=max(0, limit - state.next_index)`로 매 연결마다 새로 만든다(§5.8).
- `strict_utf8=False`면 `errors="replace"`로 디코드하고 대체 문자 수를 `decode_errors`로 센다(기본 strict).
- `[DONE]`을 디스패치한 뒤에는 `done_seen=True`가 되고, **그 청크의 남은 줄도 처리하지 않는다**. 이후 `feed`는 이벤트를 만들지 않는다(입력은 세기만 한다).
- `done_seen=True`인 상태의 `close()`는 UTF-8 미완성 오류를 기록하지 않는다(서버가 `[DONE]` 직후 연결을 닫는 것이 정상).
- **`pending_tail`은 "줄을 다 읽었지만 빈 줄을 못 만난 이벤트"도 포함한다.** 예: `data: a\n`만 오고 EOF → `"data: a"`(§4.4.1의 `_raw_lines`).
- `parse_sse_bytes()`는 한 번에 파싱하는 편의함수다. `close()` 뒤 `close_error`가 있으면 `DecodeError`를 던진다(이벤트 반환 후).
- `pending_bytes = 미소비 버퍼 + 현재 이벤트 원문 줄`의 UTF-8 바이트. 둘 다 상한에 포함된다.
- `close_error`는 **첫 `close()`에서만** 설정되고 이후 `None`으로 지워지지 않는다(멱등).

**`iter_sse_events` 계약**
- `[DONE]`을 만나면 `return`한다(뒤의 청크는 소비하지 않음).
- 반복자가 정상 소진되면 `parser.close()`를 부르고 남은 이벤트를 낸 뒤, `close_error`가 있으면 `DecodeError`를 던진다.
- 제너레이터가 일찍 닫히면(`break`) `close()`는 호출되지 않는다. 부분 저장은 호출자(`StreamClient`)가 한다.
- `parser`를 넘기면 카운터·`last_event_id`를 호출자가 계속 볼 수 있다.

### 3.5 `client.py`

```python
from __future__ import annotations

# 필수 import (N-1): 아래 목록은 완전하다. 하나라도 빠지면 첫 오류 경로·체크포인트에서
# NameError가 난다. 정적 테스트(test_no_third_party_imports)는 화이트리스트만 보므로
# 누락을 잡지 못한다.
import http.client
import os                      # os.getpid() — _checkpoint
import socket
import ssl
import time
import zlib
from collections import OrderedDict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path      # _checkpoint·_emergency_save 반환 타입
from typing import Protocol

from .cancel import CancelToken, Deadline
from .errors import (CancelError, DeadlineExceeded, InternalError, ProtocolError,
                     StoreError, StreamGuardError, TooManyEventsError,
                     TransportError, UsageError)
from .models import SSEEvent, StreamRequest, StreamResult, mask_url
from .sse import SSEParser, sse_tail_kind
from .store import PartialStore


class ConnectionFactory(Protocol):
    def __call__(self, scheme: str, host: str, port: int | None,
                 timeout: float, context: ssl.SSLContext | None) -> http.client.HTTPConnection: ...


class StreamClient:
    def __init__(self, *,
                 connect_timeout: float = 10.0,
                 read_timeout: float = 30.0,
                 header_timeout: float = 10.0,
                 deadline: Deadline | None = None,
                 deadline_sec: float | None = None,   # 편의: Deadline(deadline_sec)
                 cancel: CancelToken | None = None,
                 max_event_bytes: int = 2 * 1024 * 1024,
                 max_events: int | None = None,
                 max_total_bytes: int | None = None,          # None=무제한
                 max_decoded_bytes: int | None = 256 * 1024 * 1024,
                 header_cancel_poll: bool = False,
                 poll_interval: float = 0.25,
                 gzip: bool = True,
                 max_reconnects: int = 0,
                 reconnect_delay: float = 0.5,
                 require_done: bool = False,
                 require_sse: bool = False,
                 user_agent: str = "stream-guard/0.1",
                 connection_factory: ConnectionFactory | None = None,
                 ssl_context: ssl.SSLContext | None = None,
                 insecure: bool = False,
                 allow_auth_redirect: bool = False,
                 clock: Callable[[], float] = time.monotonic,
                 sleeper: Callable[[float], None] = time.sleep) -> None: ...

    # deadline과 deadline_sec를 둘 다 주면 deadline이 이긴다.
    def fetch(self, request: StreamRequest, *,
              store: PartialStore | None = None,
              run_id: str | None = None,
              text_prefix: str = "",
              resumed: bool = False,          # §8.7 재개 경로. `resumed_from` 계산용(N-6)
              on_event: Callable[[SSEEvent], None] | None = None,
              catch_keyboard: bool = False) -> StreamResult: ...

    def iter_events(self, request: StreamRequest) -> Iterator[SSEEvent]: ...


def default_state_dir() -> str: ...   # §8.1
```

**`fetch` 계약**
- **원칙적으로 던지는 예외는 `UsageError`뿐**이다(URL 오류, 옵션 조합 오류). 그 외 실패는 `StreamResult.stop_reason`·`error`로 접힌다. 예외 세 가지:
  1. `on_event` 콜백의 예외는 **저장을 마친 뒤 그대로 전파**한다(M-1). `InternalError`로 감싸지 않는다.
  2. `catch_keyboard=False`(라이브러리 기본)일 때 `KeyboardInterrupt`는 정리·저장 후 재전파한다.
  3. `store`가 `None`인데 `run_id`만 준 경우는 `UsageError(SG-U003)`다(§9.2가 먼저 막지만 라이브러리도 지킨다 — L-12).
- `store`가 주어지면 `run_id`를 확정하고(없으면 생성), `ensure_run` 후 이벤트를 `events.jsonl`에 append하며 주기적으로 체크포인트한다.
- `text_prefix`는 `--resume` 때 앞선 시도의 텍스트다. `text_chars` 계산에 포함하고, 저장은 `text.part`에 이미 있으므로 **다시 append하지 않는다**.
- `resumed=True`는 "이 호출이 재개다"라는 표시다(텍스트가 0자여도 참). `StreamResult.resumed_from`은 **이 플래그로만** 정해진다(N-6). CLI는 `--resume`이면 `resumed=True`를 넘긴다.
- `on_event`는 이벤트마다 **디스패치 직후** 불린다. 중복 제거로 건너뛴 이벤트에는 불리지 않는다.
- `catch_keyboard=True`면 `KeyboardInterrupt`를 잡아 `stop_reason=CANCELLED`, `error=SG-C002`인 **결과로 반환한다**(CLI가 요약·JSON을 출력하고 exit 4).
- `fetch`는 `finally`에서 **항상 최종 저장을 한 번** 시도한다(`store`가 있을 때). 완료면 `complete=true` + `result.txt`, 중단이면 부분 레코드.

**수명 규칙**: `StreamClient` 한 개는 **스트림 한 번**에 쓴다. `Deadline`은 생성 시점에 시작되고, `CancelToken`·재연결 카운터는 호출 간에 공유되지 않는다. 두 번째 스트림에는 새 클라이언트를 만든다(CLI는 명령마다 새로 만든다).

**`iter_events` 계약**
- 스트림이 중단되면 `CancelError`/`DeadlineExceeded`/`TransportError`/`ProtocolError`를 던진다. 정리(소켓 close)는 `finally`에서 보장한다.
- 재연결은 `iter_events`에도 적용된다. `max_reconnects`를 넘으면 `TransportError(SG-T006/SG-T011)`.
- **`fetch`와 같은 `_read_events`를 소비한다**(M-21). 따라서 `id` 중복 제거·`Last-Event-ID`·index 증가·C-1 정상 EOF/204 판정·`max_events`/`max_total_bytes` 검사가 **양쪽에서 동일**하다. 차이는 표(§5.8)의 세 줄뿐이다: 실패를 예외로 던지고(결과로 접지 않음), 부분 저장을 하지 않고, `StreamResult`를 만들지 않는다.
- 중복 제거로 건너뛴 이벤트는 **yield되지 않는다**(`seen_ids`는 `_StreamState` 소유).

### 3.6 `partialjson.py`

```python
from __future__ import annotations

import json
from typing import Any

from .models import JSONPiece, PartialJSONResult


class PartialJSONParser:
    def __init__(self, *,
                 max_buffer_chars: int = 4 * 1024 * 1024,
                 decoder: json.JSONDecoder | None = None) -> None: ...

    def feed(self, text: str) -> list[JSONPiece]:
        """**확정된** 조각만 돌려준다. 버퍼 끝에서 끝난 값은 보류한다(§7.2).
        보류 중인 값은 pending으로 보이고, 다음 feed 또는 finish()에서 확정된다."""

    def finish(self) -> PartialJSONResult:
        """보류 값을 확정하고, 남은 꼬리를 분류한다. 멱등(두 번째 호출은 같은 결과)."""

    @property
    def pending(self) -> str: ...     # 보류 중인 값 원문 + 아직 값이 아닌 꼬리
    def reset(self) -> None: ...


def classify_tail(tail: str) -> tuple[str, Any | None, bool]:
    """(kind, preview, repaired). kind: "none"|"incomplete"|"invalid"."""


def is_complete_json(text: str) -> bool:
    """앞뒤 공백을 제외한 전체가 정확히 하나의 JSON 값이면 True."""


def loads_strict(text: str) -> Any:
    """완전한 JSON만 허용. 아니면 PartialJSONError(SG-J002)."""
```

**`feed`/`finish` 계약 (A안 — M-6)**
- `feed`는 `raw_decode`로 조각을 찾되, 조각의 `end == len(self._buf)`면 **소비하지 않고 보류**한다(값이 다음 청크에서 이어질 수 있으므로). 조각이 버퍼 끝 전에 끝나면(`end < len(buf)`) 즉시 확정한다.
- `finish()`는 보류 값이 정확히 하나의 완전한 JSON 값이고 뒤에 남은 문자가 공백뿐이면 조각으로 확정한다. 아니면 꼬리로 분류한다.
- 따라서 **`PartialJSONResult.pieces`는 `finish()` 이후 전체 조각**이고, `feed()`의 반환은 "확정된 것"만이다. §7.4의 표는 `finish()` 이후 값을 적는다.
- 이 규칙으로 `123`+`456`(두 feed)은 **한 조각 `123456`** 이 되고, `1e`처럼 잘린 숫자는 `1`로 새지 않고 꼬리로 남는다.
- `feed`는 `json.JSONDecodeError`와 `RecursionError`를 모두 잡아 `break`한다(L-13). 깊은 중첩은 `finish()`에서 `invalid`로 분류된다.
- `max_buffer_chars` 초과 → `PartialJSONError(SG-J003)`.

### 3.7 `store.py`

```python
from __future__ import annotations

# 필수 import (N-1): json·hashlib·datetime은 save()·증분 해시·created_at에 반드시 쓰인다.
import hashlib
import json
import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from .errors import NotFoundError, StoreError, UsageError
from .models import SSEEvent, StreamRequest


@dataclass
class PartialMeta:
    # schema 2: 텍스트 본문은 text.part에 있고, 여기에는 카운터·해시만 둔다(M-9).
    schema: int
    run_id: str
    created_at: str
    updated_at: str
    url: str                      # mask_url()을 거친 값
    method: str
    fingerprint: str
    status: int | None
    content_type: str | None
    stop_reason: str
    complete: bool
    error_code: str | None
    error_message: str | None
    last_event_id: str | None
    events: int                   # run 전체 이벤트 수(재개 포함)
    bytes_read: int
    bytes_decoded: int
    text_chars: int
    text_bytes: int
    text_sha256: str
    text_truncated: bool
    tail: str                     # 최대 64 KiB
    tail_kind: str
    attempts: int                 # 재개 횟수(1부터). update_meta가 보존한다
    pid: int
    resume_offsets: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]: ...
    @classmethod
    def from_dict(cls, obj: dict[str, Any]) -> "PartialMeta": ...


class PartialStore:
    def __init__(self, root: str | os.PathLike[str], *,
                 max_text_bytes: int = 16 * 1024 * 1024,
                 tail_max_bytes: int = 64 * 1024,
                 replace_retries: int = 6,
                 replace_delay: float = 0.02,
                 stale_tmp_sec: float = 24 * 3600,
                 clock: Callable[[], float] = time.time) -> None: ...
    # clock은 '벽시계 epoch 초'다(created_at/updated_at용). 구간 측정에는 쓰지 않는다.

    def new_run_id(self) -> str: ...
    def run_dir(self, run_id: str) -> Path: ...            # 검증 실패는 UsageError(SG-U006)
    def ensure_run(self, run_id: str) -> Path: ...         # mkdir 0700 + stale .tmp-* 정리
    def begin_run(self, run_id: str, request: "StreamRequest") -> PartialMeta: ...
    def append_text(self, run_id: str, text: str) -> tuple[int, bool]:
        """text.part에 append + flush. (추가된 바이트, 상한으로 잘렸는지). 상한 이후는 버린다."""
    def append_events(self, run_id: str, events: Iterable[SSEEvent], *,
                      start_index: int) -> None: ...
    def next_index(self, run_id: str) -> int:
        """events.jsonl의 **다음 index** = 마지막 줄의 index + 1 (줄이 없으면 0).
        중복 제거로 생긴 구멍은 매꾸지 않는다(번호 재사용 금지 — M-21)."""
    def update_meta(self, run_id: str, **changes: Any) -> PartialMeta:
        """직전 partial.json을 읽어 병합한다. created_at·attempts·resume_offsets는
        changes에 없으면 그대로 둔다. updated_at은 clock()으로 갱신.
        **text_bytes·text_sha256·text_truncated는 이 함수가 text.part 기준으로 직접 채운다**(N-4).
        값은 **run별 증분 hasher(현재 파일 끝까지)와 현재 파일 크기**로 잡는다(전체 재해시 금지).
        호출자가 넘긴 값은 무시된다(단일 소스)."""
    def append_resume_offset(self, run_id: str, *, attempt: int, stop_reason: str,
                             last_event_id: str | None, text_chars: int) -> PartialMeta: ...
    def save(self, meta: PartialMeta, *, final: bool = False) -> Path: ...
    def load_meta(self, run_id: str) -> PartialMeta: ...
    def load_text(self, run_id: str) -> str:
        """text.part의 **커밋된 접두**(`text_bytes`바이트)를 strict UTF-8로 디코드해 돌려준다.
        커밋 경계는 항상 문자 경계이므로 디코드 실패는 손상이다(SG-S004).
        해시 검증은 호출자(§8.7)가 한다."""
    def resume_text(self, run_id: str) -> tuple[str, int]:
        """M-19 재개 경계: (이어붙일 접두 텍스트, 채택한 미커밋 꼬리 **바이트 수**).
        ① raw = text.part 바이트, committed = raw[:meta.text_bytes], tail = raw[meta.text_bytes:]
        ② sha256(committed) != meta.text_sha256 → StoreError(SG-S004)   (tail은 검사 대상이 아니다)
        ③ prefix = committed.decode("utf-8")  (strict. 실패해도 SG-S004 — 커밋 경계가 문자 중간이면 손상이다)
        ④ tail이 있으면 errors="replace"로 디코드해 prefix 뒤에 붙이고 그 바이트 수를 돌려준다.
           다음 체크포인트가 해시·text_bytes·text_chars를 지금 파일 기준으로 다시 커밋한다.
        """
    def list_runs(self) -> list[dict[str, Any]]: ...


def atomic_write(path: str | os.PathLike[str], data: bytes, *,
                 retries: int = 6, delay: float = 0.02,
                 mode: int = 0o600) -> None:
    """같은 디렉터리의 tmp에 쓰고 fsync한 뒤 os.replace.
    Windows PermissionError는 지수 백오프로 재시도하고, 소진하면 StoreError(SG-S002)를 던진다."""
```

**계약 요점**
- `save()`는 내부의 `OSError`를 `StoreError(SG-S001)`로 감싼다(C-2). `atomic_write`는 재시도 소진 시 반드시 `StoreError(SG-S002)`를 던진다.
- `append_events`의 각 줄 `index`는 `start_index + 순번`(첫 이벤트가 `start_index`)이다. `fetch`는 이벤트 하나를 넣을 때마다 **그 이벤트의 `ev.index`를 그대로** 넘긴다(파서가 run 전체 번호를 이미 부여했으므로 `count`로 다시 계산하지 않는다 — M-21). 중복 제거로 빈 번호가 생길 수 있고, 그 번호는 **재사용하지 않는다**. 그래서 재개 시작점은 `next_index()`(마지막 index+1)이지 줄 수가 아니다.
- `meta.events`(결과의 `events`)는 **실제로 남긴(emit한) 이벤트 수**이고, `next_index()`는 **번호 공간의 다음 값**이다. 둘은 중복 제거가 없으면 같다.
- `update_meta`는 **직전 meta를 병합**한다. 새 `PartialMeta`를 매번 만들면 `created_at`·`attempts`·`resume_offsets`가 사라진다(M-18).
- `ensure_run`은 run 디렉터리 안의 `.tmp-*` 중 ① `stale_tmp_sec`보다 오래됐거나 ② 이름에 든 pid가 죽은 것을 지운다(M-13). 살아 있는 다른 프로세스의 tmp는 건드리지 않는다.
- `text.part`의 SHA-256은 `PartialStore`가 **증분 해시**로 유지한다(최초 1회 파일을 읽어 초기화, 이후 append마다 갱신). 체크포인트마다 전체를 다시 해시하지 않는다(M-9).
- **커밋 경계(M-19)**: `text_bytes`·`text_sha256`·`text_truncated`는 **`update_meta`가 `text.part`를 기준으로 직접 채운다**(N-4). 구체적으로는 **run별 증분 hasher**(append마다 갱신, 최초 1회만 파일을 읽어 초기화)와 **현재 파일 크기**를 쓴다 — 체크포인트마다 전체를 다시 해시하지 않는다. 이 값들은 `partial.json` 교체 순간에만 바뀌고, append된 바이트는 교체 전까지 "미커밋"이다.
- `append_text()`는 **바이트 수와 잘림 플래그만** 돌려준다(`tuple[int, bool]`). 메타의 텍스트 필드를 채우는 일은 스토어 안에서만 일어난다.

---

## 4. `SSEParser` 상세 명세

### 4.1 왜 줄 스캐너인가

`buf.split(b"\n\n")`는 **틀리는 경우가 네 가지** 있다.

1. `\r\n\r\n` 구분자를 못 본다.
2. `\r`과 `\n`이 청크 경계에서 갈라지면 빈 줄을 잘못 만든다.
3. `\r` 단독 줄바꿈(구식 서버)을 못 본다.
4. 이벤트 안에 `\n\n`이 **문자열 데이터로** 들어 있으면(드물지만 `data:` 여러 줄) 이벤트를 쪼갠다 — 이건 `data:` 줄 단위 파싱으로만 막을 수 있다.

그래서 파서는 **줄 단위 상태 기계**다. 빈 줄이 디스패치 신호다.

### 4.2 처리 순서

```
feed(chunk):
  1. done_seen이면 길이만 세고 [] 반환
  2. text = decoder.decode(chunk, final=False)
  3. BOM(U+FEFF) 하나 제거 — 단, 아래 규칙을 지킨다:
     - 아직 BOM을 판정하지 않았고(_bom_checked=False) text가 비어 있지 않을 때만 판정한다.
     - text의 첫 문자가 U+FEFF면 버퍼에 넣지 않고 _bom_checked=True.
     - 첫 문자가 U+FEFF가 아니면 _bom_checked=True(이후 다시 보지 않는다).
     - text가 ""인 청크(멀티바이트 조각만 온 경우)에서는 _bom_checked를 그대로 둔다.
  4. buf += text; buf_bytes += utf8_len(text)
  5. 완성된 줄들을 소비하며 _process_line()
  6. 소비 후 pending 크기 검사: pending_bytes > max_event_bytes → EventTooLargeError
  7. 이번에 디스패치된 이벤트 리스트 반환
```

> **T-1 (BOM 분할)**: `\xef` `\xbb` `\xbf`가 세 청크로 나뉘어 오면, 2번째·3번째 청크에서는 `text`가 비어 있지 않고(문자 하나) 첫 문자는 U+FEFF다. 위 규칙대로면 2번째 청크에서 BOM을 제거하고 `_bom_checked=True`가 되므로, **세 조각이 합쳐진 U+FEFF는 한 번만 제거**된다. `_bom_checked`를 "첫 feed 호출"에서 세우면 3번째 조각에서 U+FEFF가 버퍼에 남아 첫 이벤트가 사라진다(실측된 함정). 테스트 `test_bom_split`이 1+1+1 분할을 확인한다.

### 4.3 버퍼와 줄 찾기 (정확한 규칙)

버퍼는 `str` 하나와 인덱스 두 개로 관리한다.

```python
self._buf: str          # 디코드된 텍스트
self._pos: int          # 아직 소비하지 않은 첫 문자
self._scan: int         # 다음 줄 종결자를 찾기 시작할 위치(>= _pos)
self._buf_bytes: int    # _buf[_pos:]의 UTF-8 바이트 수(정확히 유지)
```

- 줄마다 `self._buf = self._buf[n:]` 슬라이스를 하면 이벤트 수만큼 O(n²) 복사가 생긴다. **`_pos > 65536`일 때만** `_buf = _buf[_pos:]`, `_scan -= _pos`, `_pos = 0`으로 압축한다.
- `_scan`은 "이미 훑었는데 종결자가 없던 구간"을 다시 훑지 않게 한다. 1바이트씩 feed해도 전체 스캔 비용이 O(n)이다.

```python
def _next_line(self, *, final: bool = False) -> tuple[str, int] | None:
    """_pos에서 시작하는 완성된 줄 하나. 없으면 None.
    반환: (줄 텍스트, 소비할 문자 수) — 소비는 호출자가 _consume으로 한다."""
    buf = self._buf
    n = len(buf)
    i = max(self._scan, self._pos)
    while i < n:
        ch = buf[i]
        if ch == "\n":
            self._scan = i + 1
            return buf[self._pos:i], i + 1 - self._pos
        if ch == "\r":
            if i + 1 == n and not final:
                # CR이 청크 끝이다. 다음 청크가 LF일 수 있으므로 기다린다.
                self._scan = i
                return None
            if i + 1 < n and buf[i + 1] == "\n":
                self._scan = i + 2
                return buf[self._pos:i], i + 2 - self._pos
            self._scan = i + 1
            return buf[self._pos:i], i + 1 - self._pos
        i += 1
    self._scan = n
    return None

def _consume(self, chars: int) -> int:
    removed = self._buf[self._pos:self._pos + chars]
    removed_bytes = len(removed.encode("utf-8"))
    self._pos += chars
    self._buf_bytes -= removed_bytes
    if self._pos > 65536:
        self._buf = self._buf[self._pos:]
        self._scan = max(0, self._scan - self._pos)
        self._pos = 0
    return removed_bytes
```

- **CR이 버퍼 끝일 때 기다리는 것**이 `\r\n` 분할의 핵심이다. 성급히 CR을 종결자로 보면 다음 청크의 `\n`이 **빈 줄**로 보여 이벤트가 조기 디스패치된다.
- `close()`에서는 `final=True`로 같은 함수를 불러 CR 단독을 종결자로 처리한다.
- 줄 텍스트는 개행 문자를 포함하지 않는다.
- `_buf_bytes`는 줄을 소비할 때마다 그 줄의 UTF-8 바이트 수를 빼 정확히 유지한다(§4.6의 상한 검사에 쓴다).

### 4.4 필드 파싱 (WHATWG SSE 소비 규칙)

| 줄 | 처리 |
|---|---|
| `""` (빈 줄) | **디스패치**. `data` 버퍼가 비어 있으면(데이터 줄이 하나도 없었으면) 이벤트를 만들지 않고 `event` 타입만 리셋 |
| `":"`로 시작 | 주석. 무시. `comments`에 원문 저장(최대 8개, 디버깅용) |
| `"data"` | 값 `""` 추가 |
| `"data:..."` | 콜론 뒤 **공백 하나만** 제거한 값을 data 줄로 추가 |
| `"event:..."` | 이벤트 타입 설정(빈 값이면 기본 `message`) |
| `"id:..."` | 값에 `\x00`이 없으면 `last_event_id` 갱신. 빈 값이면 `""`로 리셋 |
| `"retry:..."` | 값이 ASCII 숫자 전체면 정수(ms) 저장. 아니면 무시 |
| 그 외 필드 | 무시(미래 확장) |
| 콜론이 없는 줄 | 필드 이름 = 줄 전체, 값 = `""` (예: `data` 한 줄) |

**디스패치 규칙**
- **빈 줄을 만나 디스패치하기 직전에** `_event_bytes > max_event_bytes`면 `EventTooLargeError(SG-P001)`를 던진다(빈 줄이 끝에 있는 거대 이벤트도 막는다).
- `data = "\n".join(data_lines)` — 마지막 개행 없음.
- `event = event_type or "message"`.
- `data.strip() == "[DONE]"`이면 `event="done"`, `is_done=True`, `data`는 **원문 유지**(E18의 `" [DONE] "` 그대로), `done_seen=True`. (`event` 이름이 `done`인 사용자 정의 이벤트와 구분하려면 반드시 `is_done`을 본다.)
- 이벤트를 만든 뒤 `data_lines=[]`, `event_type=""`로 리셋. `last_event_id`와 `retry`는 유지.
- **`event:`만 있고 `data:`가 없는 블록은 디스패치하지 않는다**(스펙). `id:`/`retry:`만 있는 블록도 마찬가지지만 값은 갱신된다.
- `bytes_offset`은 그 이벤트를 끝낸 **빈 줄까지 소비한** 누적 바이트다(`_consume`이 돌려준 바이트의 합, 청크 길이가 아니다). 이 값은 **디코드 후 재인코딩한 바이트** 기준이며 **BOM 3바이트와 `strict_utf8=False`의 대체 문자 차이는 포함하지 않는다**(L-1). 테스트도 `raw.index(b"\r\n\r\n", start) + 4`처럼 같은 식으로 기대값을 만든다. 같은 청크에 다음 이벤트가 들어 있어도 오프셋이 정확하다.
- **`[DONE]`을 본 뒤 `close()`** 는 UTF-8 미완성 오류를 `close_error`에 담지 않는다. 꼬리는 이벤트로 만들지 않는다.

### 4.4.1 현재 이벤트 원문 누적 (`_raw_lines`)

줄을 소비한 뒤 `data_lines`만 남기면 **빈 줄 없이 끝난 이벤트의 원문을 잃는다**. 또 `data:` 줄을 아무리 많이 쌓아도 `_buf`는 비어 있어 크기 상한이 뚫린다. 그래서 파서는 현재 이벤트의 **원문 줄**을 따로 들고 있는다.

```python
self._raw_lines: list[str] = []   # 이번 이벤트에서 소비한 줄들(개행 제외)
self._event_bytes: int = 0        # 그 줄들 + 종결자의 UTF-8 바이트
```

- 줄을 소비할 때마다 `_raw_lines.append(line)`, `_event_bytes += _consume()`가 돌려준 바이트 수(줄 + 종결자, LF 1·CRLF 2·CR 1).
- 디스패치하면 `_raw_lines=[]`, `_event_bytes=0`.
- **빈 줄에서는 데이터가 없어도** `_raw_lines=[]`, `_event_bytes=0`으로 리셋한다(주석·`id`만 있는 블록이 다음 이벤트의 꼬리에 섞이지 않게). `last_event_id`/`retry`는 유지한다.
- `pending_bytes = _buf_bytes + _event_bytes`.
- **한 청크의 완성 줄을 모두 소비·디스패치한 뒤** `pending_bytes > max_event_bytes`를 검사한다. 줄마다 검사하면 "한 청크에 작은 이벤트 3000개"처럼 정상적인 큰 청크를 거짓으로 막는다. 디스패치가 끝난 뒤에는 `_event_bytes`가 0으로 리셋되므로 남은 것만 센다. `data:` 100만 줄로 빈 줄 없이 메모리를 채우는 공격은 이 검사로 막힌다(최대 2 MiB + 한 청크).
- `pending_tail`:

```python
parts = list(self._raw_lines)
rem = self._buf[self._pos:]
if rem:
    parts.append(rem)
return "\n".join(parts)
```

  - `data: a\n` + EOF → `raw_lines=["data: a"]`, rem `""` → `"data: a"`.
  - `data: a\n` + `data: b`(개행 없음) → `"data: a\ndata: b"`.
  - 이벤트가 디스패치된 뒤에는 `raw_lines=[]`이고 rem만 남는다(다음 이벤트의 꼬리).
- `pending_event`는 `event_type`/`data_lines`/`event_id`/`retry_ms`/`last_event_id`로 만든 `SSEEvent`다(`index=start_index + events_seen`, `bytes_offset=bytes_consumed`). 디스패치되지 않은 값이므로 저장용이다.

### 4.5 UTF-8 증분 디코드와 `close_error`

```python
self._decoder = codecs.getincrementaldecoder("utf-8")(
    errors="strict" if strict_utf8 else "replace")
```

- `decode(chunk, final=False)`는 문자 중간에서 끊긴 바이트를 **내부에 보관**한다. 다음 청크가 오면 이어 붙인다. 그래서 `b"\xed\x95"` + `b"\x9c"`가 `"한"`이 된다.
- `close()`의 `decode(b"", final=True)`는 **끝나지 않은 멀티바이트**에서 `UnicodeDecodeError`를 낸다. `close()`는 이 예외를 잡아 `DecodeError(SG-P004, detail={"unfinished_bytes": decoder.getstate()[0].__len__()})`로 만들어 **`close_error`에 담고**, 그때까지 버퍼에 있던 완성 줄은 계속 처리해 이벤트로 돌려준다. 예외를 던지지 않으므로 호출자는 **이벤트를 먼저 emit한 뒤** `close_error`를 확인해 실패로 전환할 수 있다(앞 이벤트 보존, E21).
- `close()`는 멱등이다: 두 번째 호출은 `[]`를 돌려주고 `close_error`를 바꾸지 않는다.
- `bytes_decoded`는 `StreamResult`에서 **리더가 센 값**(압축 해제 후·UTF-8 디코드 전)만 쓴다. 파서는 이 값을 계산하지 않는다(L-2).

### 4.6 크기 상한 (DoS/메모리 폭주 방어)

| 상한 | 기본값 | 초과 시 | 검사 지점 |
|---|---:|---|---|
| `max_event_bytes` | 2 MiB | `EventTooLargeError(SG-P001)` | 디스패치 직전(이벤트 크기) + 각 feed 후(남은 꼬리) |
| `max_events` | None(무제한) | `TooManyEventsError(SG-P005)` | 이벤트 디스패치 직후 |
| `max_total_bytes` (client) | None(무제한) | `TransportError(SG-T009)` | 청크 누적 |
| `max_decoded_bytes` (client) | 256 MiB | `ProtocolError(SG-P007)` | 압축 해제 누적(리더가 호출당 상한을 지킴) |

- 상한은 **버퍼 전체가 아니라 "아직 디스패치되지 않은 양"**(미소비 버퍼 + 현재 이벤트 원문 줄)에 건다.
- `max_event_bytes` 하나가 **이벤트 상한과 버퍼 꼬리 상한을 겸한다**. 별도 `max_buffer_bytes`를 두지 않는다(두 상한이 어긋나면 어느 쪽이 먼저 터지는지 예측할 수 없다).
- 빈 줄이 없는 3 MiB 쓰레기 스트림은 **3 MiB를 다 받기 전에** 예외로 끝난다(마지막 청크 크기만큼만 초과). 테스트가 `pending_bytes <= max_event_bytes + 64 KiB`를 확인한다.
- **재연결·재개에서 `max_events`는 연결별로 리셋되지 않는다**(L-11). `fetch`는 매 연결마다 `start_index=result.events`, `max_events=max(0, limit - result.events)`로 파서를 만든다.
- `tracemalloc` 기준 파서의 피크 메모리는 **12 MiB를 넘지 않아야 한다**(실측 4.19 MiB, `max_event_bytes`의 약 6배 여유 — L-19).

### 4.7 엣지 케이스 표 (구현자가 그대로 테스트로 옮긴다)

| # | 입력(바이트) | 기대 |
|---|---|---|
| E1 | `data: a\n\n` | 이벤트 1, data `"a"` |
| E2 | `data: a\r\n\r\n` | E1과 동일 |
| E3 | `data: a\r\r` | E1과 동일(CR 단독) |
| E4 | `data: a\n\r\n` | E1과 동일(혼합 구분자) |
| E5 | `data: a` + `\n` + `\n` (두 청크) | E1과 동일 |
| E6 | `data: a\r` + `\n\r\n` | E1과 동일, **조기 디스패치 없음** |
| E7 | `data: a\ndata: b\n\n` | data `"a\nb"` |
| E8 | `data:a\n\n` | data `"a"` (공백 없음) |
| E9 | `data:  a\n\n` | data `" a"` (공백 하나만 제거) |
| E10 | `data:\n\n` | 이벤트 1, data `""` |
| E11 | `: ping\n\n` | 이벤트 0 |
| E12 | `event: x\n\ndata: a\n\n` | 첫 블록 이벤트 0, 둘째 event `"message"`(타입 리셋) |
| E13 | `id: 7\ndata: a\n\n` | event_id `"7"`, last_event_id `"7"` |
| E14 | `id: a\x00b\ndata: x\n\n` | event_id `None`, last_event_id 이전 값 유지 |
| E15 | `retry: 1500\ndata: a\n\n` | retry_ms `1500` |
| E16 | `retry: 1x\ndata: a\n\n` | retry_ms `None` |
| E17 | `data: [DONE]\n\n` | event `"done"`, done_seen True |
| E18 | `data:  [DONE] \n\n` | E17과 동일(`is_done=True`)하되 **data는 원문 `" [DONE] "` 유지** |
| E19 | BOM + `data: a\n\n` | data `"a"` (BOM 제거), `bytes_offset`은 BOM 3바이트를 세지 않는다 |
| E20 | `data: 한😀\n\n` 1바이트씩 | data `"한😀"`, 대체문자 없음 |
| E21 | `data: 한` 에서 바이트 중간 EOF | `close_error`가 `SG-P004`, **앞 이벤트 보존**, 꼬리 보존 |
| E22 | `data: a\n` (빈 줄 없음) | 이벤트 0, pending_tail `"data: a"` |
| E22b | `data: a\ndata: b` (빈 줄 없음, b는 개행도 없음) | 이벤트 0, pending_tail `"data: a\ndata: b"` |
| E23 | `data: a\n\n` 뒤 3 MiB 빈 줄 없음 | `EventTooLargeError` |
| E24 | `data: a\n\ndata: b` | 이벤트 1(a), tail `"data: b"` |
| E25 | BOM 3바이트를 1+1+1 청크로 + `data: a\n\n` | 이벤트 1, data `"a"`(T-1) |

### 4.8 `sse_tail_kind()` — 꼬리 종류 판정 (정식 함수)

`parse --stats`와 `StreamResult.tail_kind`가 **같은 함수**를 쓴다(§9.3).

```python
def sse_tail_kind(tail: str) -> str:
    if tail == "":
        return "none"
    s = tail.lstrip("\ufeff")
    for line in s.splitlines():
        if line.strip() == "":
            return "incomplete"      # 빈 줄이 있으면 다음 줄부터 새 이벤트
        if line.startswith(":"):
            continue
        name = line.split(":", 1)[0]
        if name in {"data", "event", "id", "retry"}:
            continue
        return "invalid"
    return "incomplete"
```

- `tail_kind`의 `"truncated"`는 **저장기**가 64 KiB 상한으로 자를 때 붙인다(§8.3). 함수는 이 값을 만들지 않는다.
- 꼬리가 공백으로 시작하는 SSE 접두(`" data: ..."`)는 `invalid`다(부록 B.2).

---

## 5. 전송 계층 상세 (`StreamClient`)

### 5.1 연결 (데드라인 클램프 포함)

```python
scheme, host, port, path = _split_url(url)   # http/https만. userinfo는 경고 후 무시

timeout = self.connect_timeout
if self.deadline is not None:
    timeout = self.deadline.timeout_for(self.connect_timeout)   # M-3 ①

factory = self._connection_factory or _default_factory
conn = factory(scheme, host, port, timeout, self._ssl_context)

headers = self._request_headers(request)     # Host 무시, CR/LF 거부, Accept-Encoding 등
conn.request(method, path, body=body, headers=headers)
resp = self._get_response(conn)              # §5.2
```

- `HTTPSConnection(context=...)` 기본은 `ssl.create_default_context()`. `insecure=True`면 `check_hostname=False`, `verify_mode=CERT_NONE` + `warnings.append("TLS verification disabled by --insecure")`(마스킹된 URL만).
- `Host` 헤더는 `http.client`가 만든다. 사용자 헤더에 `Host`가 있으면 **무시**한다(요청 분할 공격 방지).
- 헤더 이름·값에 `\r`/`\n`이 있으면 `UsageError(SG-U002)`.
- `Accept: text/event-stream`, `Cache-Control: no-cache`, `Accept-Encoding: gzip, deflate`(gzip 끄면 `identity`), `User-Agent: stream-guard/0.1`.
- `Last-Event-ID`가 있으면 헤더로 보낸다.
- `Content-Length`는 `http.client`가 body로 계산한다. body가 없으면 보내지 않는다.
- **DNS 해석은 상한 밖이다.** `getaddrinfo`는 표준 라이브러리로 중단할 수 없다(§16.1 "알려진 한계"). 연결 timeout은 TCP connect에만 걸린다. IP·`/etc/hosts`를 쓰면 우회된다. 이 사실을 README 한계표에 적는다.
- **소켓 timeout의 단일 창구**: 연결·헤더·read 모두 `Deadline.timeout_for()`로 클램프한 값을 `settimeout`에 넣는다. 데드라인을 "별도 타이머 스레드"로 만들지 않는다(자원·종료 문제).

### 5.2 헤더 대기와 취소·데드라인

`getresponse()`는 블로킹이다. 다음 순서로 상한을 건다.

```python
limit = self.header_timeout
if self.deadline is not None:
    limit = self.deadline.timeout_for(limit)
if self.cancel is not None and self.header_cancel_poll:
    limit = min(limit, self.poll_interval)
conn.sock.settimeout(max(limit, 0.001))
try:
    resp = conn.getresponse()
except (socket.timeout, TimeoutError):
    if self.cancel is not None and self.cancel.is_cancelled:
        raise CancelError("cancelled while waiting for headers", code="SG-C001")
    if self.deadline is not None and self.deadline.expired():
        raise DeadlineExceeded("deadline exceeded while waiting for headers", code="SG-D001")
    raise TransportError("header timeout", code="SG-T005",
                         detail={"timeout_sec": round(limit, 3)})
```

- **`getresponse()`를 timeout 후 재호출하지 않는다.** `http.client`의 응답 파서 상태가 부분 소비되어 신뢰할 수 없다. 헤더 대기는 한 번의 상한 안에서 끝나야 한다.
- 기본값 `header_cancel_poll=False`. `True`면 `poll_interval`마다 timeout이 나는데, **같은 응답에서 다시 기다릴 수 없으므로** 취소가 아닌 poll timeout은 `SG-T005`로 끝난다. 이 옵션은 "프로그램 취소를 0.25초 안에 반영"과 "헤더를 한 번만 기다림"을 맞바꾼다. 기본은 안정성 우선.
- **SIGINT는 이 옵션과 무관하게 즉시다**(M-2). 핸들러가 `KeyboardInterrupt`를 던져 블로킹 호출을 끊는다(§6.2).
  - 정리: **SIGINT는 연결·헤더·본문 어디서나 즉시, 프로그램 취소는 본문 ≤ `poll_interval`(0.25초)·헤더 ≤ `header_timeout`(기본 10초, 옵션으로 단축), 데드라인은 모든 단계 ≤ `poll_interval`.**

### 5.3 리다이렉트

| 상태 | 처리 |
|---|---|
| 301/302/303 | 다음 요청은 `GET`, body 제거(303은 명시적, 301/302는 관례) |
| 307/308 | 메서드·body 유지 |
| `Location` 없음 | `TransportError(SG-T007)` |
| 5회 초과 | `TransportError(SG-T007)` |
| `Location` 스킴이 http/https 아님 | `TransportError(SG-T007, hint="redirect target must be http or https")` (L-10) |
| `https → http` | 허용하되 경고(`warnings`, 마스킹 URL) |
| 상대 URL | `urllib.parse.urljoin`으로 해석 |
| **`(scheme, host, port)` 변경** | `Authorization`·`Cookie`·`Proxy-Authorization` 헤더를 **제거**한다(자격 증명 탈취 방지, L-9). `allow_auth_redirect=True`일 때만 유지하고 경고 |

리다이렉트마다 연결을 닫고 새로 연다. `Last-Event-ID`는 유지한다.

### 5.4 응답 검사

```python
if resp.status == 204:
    return _OpenResponse.no_content(status=204, headers=...)     # C-1: 완료 경로
if resp.status < 200 or resp.status >= 300:
    snippet = _mask_secrets(resp.read(4096).decode("utf-8", "replace"))   # S-8
    raise TransportError(f"HTTP {resp.status}", code="SG-T003",
                         detail={"status": resp.status, "body": snippet})
```

- **`204 No Content`는 성공이다.** 이벤트 0, `stop_reason=DONE`, `complete=True`, exit 0. 본문을 읽지 않고 응답을 닫는다(§2.1 `HEADERS → DONE`).
- `Content-Type`이 `text/event-stream`이 아니면 **경고만** 남기고 계속 읽는다(`--require-sse`/`require_sse=True`면 `ProtocolError(SG-P006)`). 많은 서버가 `text/event-stream; charset=utf-8`을 보낸다.
- `Content-Encoding`:
  - 없음/`identity` → raw
  - `gzip` → `_ZlibReader(mode="gzip")`
  - `deflate` → `_ZlibReader(mode="deflate")` — **첫 2바이트로 zlib 래퍼/raw를 판정**하고, 첫 `decompress`가 실패하면 후보를 한 번 뒤집는다(§5.5, M-5)
  - `br`/`zstd`/그 외 → `TransportError(SG-T004)` + hint "Accept-Encoding: identity로 재시도"
- `Transfer-Encoding: chunked`는 `http.client`가 처리한다. 우리가 만지는 것은 **해제된 본문 바이트**다.
- 4xx 본문 스니펫은 `detail["body"]`에 넣기 전에 `_mask_secrets()`를 거친다: `Bearer <token>`, `sk-...`, 쿼리 값, `user:pass@`를 마스킹한다(S-8). `detail`에는 비밀을 넣지 않는다는 §12.2 규칙의 구체 적용이다.

**`_OpenResponse` (내부 객체, `_open`이 돌려준다)**

```python
class _OpenResponse:
    status: int
    content_type: str | None
    headers: dict[str, str]
    empty: bool             # 204 등 본문 없이 완료되는 응답
    wire_bytes: int         # 소켓에서 읽은 원시 바이트(청크 프레이밍·gzip 포함)
    decoded_bytes: int      # read()가 돌려준 바이트(gzip 해제 후, UTF-8 디코드 전)
    def read(self) -> bytes | None: ...   # b""=EOF, None=poll timeout
    def close(self) -> None: ...          # 멱등

    @classmethod
    def no_content(cls, *, status: int,
                   headers: dict[str, str]) -> "_OpenResponse": ...
```

- `_RawReader`는 `wire_bytes`를, `_ZlibReader`는 `decoded_bytes`를 갱신한다. `StreamResult.bytes_read`/`bytes_decoded`는 이 값을 그대로 읽는다(L-2).
- `close()`는 `resp.close()` → `conn.close()` 순서, `_closed` 플래그로 멱등.

### 5.5 `_ZlibReader` (gzip/deflate 스트리밍 해제 — 호출당 상한)

**목표**: ① gzip 멤버 연결 지원 ② 헤더 분할 흡수 ③ 잘림 감지 ④ **한 번의 `decompress()`가 상한을 넘겨 팽창하지 않는다**(M-4).

```python
_MAX_OUT = 64 * 1024          # decompress 한 번이 돌려줄 최대 바이트

class _ZlibReader:
    def __init__(self, raw: _RawReader, *,
                 mode: str,                     # "gzip" | "deflate"
                 max_decoded_bytes: int) -> None:
        self._raw = raw
        self._mode = mode
        self._limit = max_decoded_bytes
        self._decoded_total = 0          # 이 리더가 돌려준 바이트 합
        self._pending_input = b""        # 아직 decompress에 못 넣은 입력(≤ 64 KiB + 2)
        self._first = True               # deflate 후보 판정/재시도용
        self._wbits: int | None = 16 + zlib.MAX_WBITS if mode == "gzip" else None
        self._d = zlib.decompressobj(self._wbits) if self._wbits is not None else None
        self._alt_tried = False

    def read(self) -> bytes | None:
        """최대 _MAX_OUT 바이트를 돌려준다. None=poll timeout, b""=EOF(정상)."""
```

**정확한 동작**

1. `mode=="gzip"`이면 `wbits=16+MAX_WBITS`로 즉시 디코더를 만든다.
2. `mode=="deflate"`이면 첫 입력의 **앞 2바이트**를 모아 zlib 헤더인지 본다: `(cmf & 0x0F) == 8 and ((cmf << 8) | flg) % 31 == 0` → `wbits=MAX_WBITS`, 아니면 `-MAX_WBITS`. 2바이트가 아직 없으면 `None`을 돌려주고 다음 `read()`에서 이어 모은다(최대 2바이트 보관). 호출자는 이 `None`을 poll timeout과 구분하지 않는다(둘 다 다음 `read()`).
3. 입력을 얻으면 `_expand(data)`로 넘긴다. `_expand`는 **호출당 출력 상한(`_MAX_OUT`)과 전체 상한(`_limit`)을 동시에** 지키는 루프다. 출력이 `_MAX_OUT`에 닿으면 남은 입력을 `_pending_input`에 보관하고 돌려준다(다음 `read()`가 이어서 처리).

```python
def _expand(self, data: bytes) -> bytes:
    out: list[bytes] = []
    produced = 0
    while data and produced < _MAX_OUT:
        room = min(_MAX_OUT - produced, self._limit - self._decoded_total)
        if room <= 0:
            raise ProtocolError("compressed expansion limit exceeded", code="SG-P007",
                                detail={"decoded_bytes": self._decoded_total})
        try:
            piece = self._d.decompress(data, room)
        except zlib.error as exc:
            raise TransportError("invalid compressed stream", code="SG-T008",
                                 detail={"encoding": self._mode}) from exc
        self._decoded_total += len(piece)
        produced += len(piece)
        out.append(piece)
        if self._d.eof:
            data = self._d.unused_data          # gzip 멤버 연결
            if data:
                self._d = zlib.decompressobj(self._wbits)
            continue
        data = self._d.unconsumed_tail          # max_length로 남은 입력
    self._pending_input = data                  # 다음 read가 이어서 처리
    return b"".join(out)
```

4. `read()`는 `_pending_input`이 있으면 **그것부터** 처리하고, 없으면 `raw.read()`를 부른다. `out`이 비면(헤더만 온 경우) 더 읽는다. `raw.read()`가 `None`이면 `None`을 그대로 돌려준다.
5. EOF(`raw.read() == b""`)에서는 `tail = self._d.flush()` 후 `self._d.eof`가 아니면 **`TransportError("truncated gzip stream", code="SG-T008")`**. 그때까지 나온 이벤트는 호출자가 이미 보존했다. 정상 EOF에서는 `flush()` 결과를 돌려주고 `_finished=True`를 세운다. 이후 `read()`는 `raw`를 다시 읽지 않고 즉시 `b""`를 돌려준다.
6. `deflate`의 후보 재시도: **첫 `_expand` 호출에서만** `zlib.error`가 나면 `_alt_tried`를 확인하고 후보 wbits를 뒤집어 디코더를 새로 만든 뒤 **같은 입력으로 한 번만** 다시 시도한다. 두 번째도 실패하면 `SG-T008`. (무한 재시도 금지, M-5)
7. **누적 검사는 `_expand` 안에서만** 한다. `read()` 한 번이 돌려주는 바이트는 `_MAX_OUT`(64 KiB) 이하이고, 그 안에서 `min(64 KiB, 남은 상한)`을 `decompress(..., max_length)`로 넘긴다. 실측: 1 MiB 상한에서 64 MiB gzip 폭탄의 **첫 `read()`는 65,536바이트**만 돌려주고 `SG-P007`은 상한에 닿을 때 난다.
8. gzip 헤더가 청크 중간에서 갈라져도 zlib이 흡수한다.

- **`max_decoded_bytes` 기본 256 MiB**. 65 KiB 압축 청크 하나가 64 MiB로 팽창하는 실측(감사 §1.2)을 막는 것이 `max_length`의 목적이다. `test_gzip_bomb_peak_memory`가 `tracemalloc` 피크 < `max_decoded_bytes + 4 MiB`를 확인한다.
- `deflate`는 사양상 zlib 래퍼가 표준이지만, raw deflate를 보내는 서버가 흔하다. 두 경우 모두 지원하되 **판정 불가는 `SG-T008`로 끝낸다**(추측으로 계속 읽지 않는다). 이 사실을 §16.1 한계표에도 적는다.

### 5.6 `_RawReader` — 소켓 timeout과 deadline

```python
class _RawReader:
    def read(self) -> bytes | None:
        self._apply_timeout()
        try:
            data = self._resp.read1(_CHUNK)          # 최대 64 KiB
        except (socket.timeout, TimeoutError):
            if self._cancel is not None:
                self._cancel.check()                  # SG-C001
            if self._deadline is not None and self._deadline.expired():
                raise DeadlineExceeded("deadline exceeded during body", code="SG-D001")
            if self._clock() - self._last_data >= self._read_timeout:
                raise TransportError("read timeout", code="SG-T005",
                                     detail={"idle_sec": round(self._clock() - self._last_data, 3)})
            return None                               # poll: 루프 계속
        except (http.client.IncompleteRead, ConnectionError, OSError) as exc:
            raise TransportError("connection lost", code="SG-T006",
                                 detail={"reason": type(exc).__name__}) from exc
        if data:
            self._last_data = self._clock()
        return data

    def _apply_timeout(self) -> None:
        limit = self._read_timeout
        if self._deadline is not None:
            limit = min(limit, self._deadline.timeout_for(limit))
        if self._cancel is not None:
            limit = min(limit, self._poll_interval)
        self._conn.sock.settimeout(max(limit, 0.001))
```

- `read1`은 **가능한 만큼** 돌려주며 `b""`는 EOF다. `read(n)`은 n바이트를 채울 때까지 블로킹할 수 있어 쓰지 않는다.
- `socket.timeout`은 `TimeoutError`의 별칭이다(Python 3.10+). 둘 다 잡는다.
- `_last_data`는 마지막으로 **데이터가 온** 시각이다. heartbeat(주석)만 와도 데이터로 친다. 진짜 read timeout은 `read_timeout` 동안 **바이트가 하나도 안 왔을 때**다.
- `conn.sock`이 None이면(연결 전) `TransportError(SG-T001)`.
- **강제 종료**: `close()`는 `resp.close()` → `conn.close()` 순서. POSIX에서는 `sock.shutdown(SHUT_RDWR)`을 best-effort로 먼저 시도하고 `OSError`는 무시한다. Windows에서는 `shutdown`이 `OSError(10057)`을 낼 수 있으므로 같은 방식으로 무시한다. **다른 스레드에서 소켓을 닫지 않는다** — 읽기 스레드가 poll 사이에 스스로 닫는다.
- 취소 확인 순서는 `cancel.check()` → `deadline.expired()`다(취소가 먼저 보이게).

### 5.7 재연결 (`Last-Event-ID`)

재연결은 **`_read_events` 안의 바깥 루프**다(§5.8). 별도의 재연결 함수·구조(`_open_and_stream`)를 두지 않는다(M-21).

```python
# _read_events 의 뼈대 (전문은 §5.8). 연결 1회 = try/finally 1회
while True:
    opened = self._open(request)                 # §5.1~§5.4. 리다이렉트·상태·리더 선택
    try:
        ... 읽기 + parser.feed → (중복 제거) → yield ...
    finally:
        opened.close()                           # L-4
    if parser.done_seen:                      stop = DONE; return
    if not parser.pending_tail and not self.require_done:
                                                  stop = DONE; return      # C-1
    if state.reconnects >= self.max_reconnects:
                                                  stop = EOF; return       # SG-T006/T011
    state.reconnects += 1
    self._cancellable_sleep(self._backoff(state.reconnects, parser.retry_ms))
    request = replace(request, last_event_id=parser.last_event_id)
```

- **백오프**: `base = retry_ms/1000`(서버가 준 값) 또는 `reconnect_delay`; `delay = min(base * 2**(attempt-1), 30.0)`.
- **취소 가능한 대기**: `_cancellable_sleep(delay)`의 **반환값을 검사하지 않는다**(N-2). 이 함수는 `None`을 돌려주고, 취소됐으면 다음 `_check_stop()`(루프 선두)이 `SG-C001`을 던진다. 데드라인은 `min(delay, remaining)`으로 자고, 자고 나서 `deadline.check()`. **함수 이름은 `_cancellable_sleep` 하나만 쓴다**(M-18).
- **중복 제거**: `seen_ids: OrderedDict[str, None]`(최대 10,000)를 **`_StreamState`가 소유**하고, 필터링은 `_read_events`가 한다(M-21). `event_id`가 이미 본 id면 **yield하지 않는다**(`fetch`·`iter_events` 공통). `id`가 없는 이벤트는 중복 제거할 수 없다(문서화). 재개를 넘어서는 집합이 아니다(§16.1).
- **인덱스 연속성**: 파서를 만들 때 `start_index=state.next_index`를 준다. `state.next_index`는 yield되는 이벤트마다 `ev.index + 1`로 갱신되므로 재연결 후에도 `index`가 run 전체에서 이어진다(M-8). 중복 제거로 건너뛴 이벤트의 번호는 **비지만**(구멍) 재사용되지 않는다.
- **재개 텍스트**: 이전 시도의 텍스트는 `text_prefix`로 들어오고, 새 이벤트는 뒤에 붙는다. `text_chars`는 누적이다.
- `max_reconnects=0`이면 재연결하지 않는다(기본). 꼬리가 있는 EOF는 `SG-T006`, `--require-done`인데 `[DONE]`이 없으면 `SG-T011`이다.

### 5.8 `iter_events` vs `fetch`

| | `iter_events` | `fetch` |
|---|---|---|
| 실패 | 예외 | `StreamResult.error` |
| 부분 저장 | 호출자 몫 | `store`가 있으면 자동 |
| 재연결 | 적용 | 적용 |
| 중복 제거 | 적용(같은 루프) | 적용(같은 루프) |
| CLI | 쓰지 않음 | 씀 |
| 라이브러리 | 스트리밍 소비 | 결과 요약이 필요할 때 |

**읽기 루프의 주인은 `_read_events` 하나다(M-21).** `fetch`와 `iter_events`는 같은 제너레이터를 소비하는 두 소비자일 뿐이고, 연결 열기/닫기·읽기·재연결·`Last-Event-ID`·`id` 중복 제거·index 증가·`max_events`/`max_total_bytes` 검사·C-1 종단 판정은 **모두 그 제너레이터 안에** 있다. `fetch`는 그 위에 ① `emit`(텍스트·`on_event`·`events.jsonl`·체크포인트) ② 예외 → `StreamResult` 접기 ③ `finally` 최종 저장 1회를 얹는다. **`_open_and_stream`은 없다**(v1.1의 미정의 함수 — 삭제).

```python
@dataclass
class _StreamState:
    """`_read_events`가 소유하고 `fetch`가 읽는 상태. 연결·재연결을 넘어 유지된다."""
    next_index: int = 0                  # 다음 파서가 부여할 index(= 지금까지 부여한 수). M-8
    parser: SSEParser | None = None      # 마지막 연결의 파서(꼬리·retry_ms·done_seen)
    opened: _OpenResponse | None = None  # 열려 있는 응답(소비자가 일찍 끝나도 닫기 위해)
    status: int | None = None
    content_type: str | None = None
    wire_bytes: int = 0                  # 닫힌 연결들의 누적
    decoded_bytes: int = 0
    reconnects: int = 0
    stop_reason: StopReason | None = None  # 생성기가 정한 종단 판정(C-1). 예외는 던진다
    error: StreamGuardError | None = None  # 결과로 접는 오류(EOF 계열만)
    seen_ids: OrderedDict[str, None] = field(default_factory=OrderedDict)   # 중복 제거

    def wire(self) -> int: ...           # wire_bytes + (열린 연결의 wire_bytes)
    def decoded(self) -> int: ...        # decoded_bytes + (열린 연결의 decoded_bytes)
    def is_duplicate(self, ev: SSEEvent) -> bool: ...   # id가 있으면 등록, 이미 있으면 True
```

```python
def _read_events(self, request: StreamRequest,
                 state: _StreamState) -> Iterator[SSEEvent]:
    """**유일한 읽기 루프.** 열기→읽기→닫기→재연결.
    이벤트를 yield하고(중복 제거 후), 실패는 예외로 던지며,
    정상 종료 판정(DONE/EOF)은 state.stop_reason·state.error에 남긴다."""
    try:
        while True:
            self._check_stop()                       # cancel.check() → deadline.check()
            opened = self._open(request)             # §5.1~§5.4 (204면 empty)
            state.opened = opened
            state.status = opened.status
            state.content_type = opened.content_type
            try:
                if opened.empty:                     # 204: C-1 완료 경로
                    state.stop_reason = StopReason.DONE
                    return
                remaining = (None if self.max_events is None
                             else max(0, self.max_events - state.next_index))
                if remaining == 0:
                    raise TooManyEventsError("max_events exceeded", code="SG-P005",
                                             detail={"max_events": self.max_events})
                parser = SSEParser(max_event_bytes=self.max_event_bytes,
                                   max_events=remaining,
                                   start_index=state.next_index)
                state.parser = parser
                while True:
                    self._check_stop()
                    chunk = opened.read()
                    if chunk is None:                # poll timeout
                        continue
                    if chunk == b"":
                        break
                    for ev in parser.feed(chunk):
                        state.next_index = ev.index + 1
                        if state.is_duplicate(ev):   # 재전송 중복
                            continue
                        yield ev
                    if parser.done_seen:
                        break
                    if self.max_total_bytes and state.wire() > self.max_total_bytes:
                        raise TransportError("stream too large", code="SG-T009",
                                             detail={"bytes_read": state.wire()})
                for ev in parser.close():
                    state.next_index = ev.index + 1
                    if state.is_duplicate(ev):
                        continue
                    yield ev
                if parser.close_error is not None:
                    raise parser.close_error         # SG-P004 (앞 이벤트는 이미 emit됨)
            finally:
                state.wire_bytes += opened.wire_bytes
                state.decoded_bytes += opened.decoded_bytes
                state.opened = None
                opened.close()                       # L-4: 읽기 중단 직후 소켓 close
            if parser.done_seen:
                state.stop_reason = StopReason.DONE
                return
            if not parser.pending_tail and not self.require_done:
                state.stop_reason = StopReason.DONE  # C-1: 깨끗한 EOF = 완료
                return
            if state.reconnects >= self.max_reconnects:
                state.stop_reason = StopReason.EOF
                state.error = (TransportError("stream ended inside an event", code="SG-T006",
                                              detail={"tail_bytes": len(parser.pending_tail)})
                               if parser.pending_tail else
                               TransportError("missing [DONE]", code="SG-T011"))
                return
            state.reconnects += 1
            self._cancellable_sleep(self._backoff(state.reconnects, parser.retry_ms))
            request = replace(request, last_event_id=parser.last_event_id)
    finally:
        if state.opened is not None:                 # 소비자가 일찍 닫힌 경우의 안전망
            state.opened.close()
            state.opened = None
```

```python
def iter_events(self, request: StreamRequest) -> Iterator[SSEEvent]:
    state = _StreamState()
    yield from self._read_events(request, state)     # 실패는 예외로 나간다

def fetch(self, request, **kw) -> StreamResult:
    state = _StreamState(next_index=start_index)     # start_index는 §5.9에서 확정
    try:
        for ev in self._read_events(request, state):
            emit(ev)                                 # 소비자: 텍스트·on_event·저장·체크포인트
        result.stop_reason = state.stop_reason or StopReason.DONE
        result.error = state.error
    except ...:                                      # §5.9의 예외 매핑
        ...
    finally:
        ...                                          # §5.9의 최종 저장 1회
```

- **제너레이터가 정상으로 끝나는 세 길은 모두 C-1 판정이다**: `[DONE]`, 꼬리 없는 깨끗한 EOF(`require_done=False`), 204. 예외 경로에서는 종단 판정을 하지 않고, `fetch`의 `except` 블록이 예외 종류로 `stop_reason`을 정한다(§5.9).
- **`state.opened`의 안전망 close**는 소비자가 `break`하거나 예외로 빠져나갈 때 남은 소켓을 닫는다. 정상 경로에서는 연결별 `finally`가 먼저 닫으므로 이미 `None`이다.
- **`fetch`가 `state`에서 읽는 것**: `status`·`content_type`·`wire()`/`decoded()`·`reconnects`·`parser`(꼬리·`retry_ms`)·`stop_reason`·`error`. 체크포인트 시점의 `bytes_read`는 `state.wire()`다.
- **`iter_events`는 store·`text_prefix`·`on_event`를 갖지 않는다.** 같은 이유로 부분 저장·체크포인트·`StreamResult`도 없다.
- **`yield` 위치**: 이벤트 하나를 `yield`하는 순간 소비자의 `emit`이 끝나야 다음 바이트를 읽는다. 그래서 `fetch`가 저장 실패(`StoreError`)로 예외를 던지면 제너레이터가 그 자리에서 닫히고(연결별 `finally`) 소켓이 즉시 닫힌다.

### 5.9 `fetch()` — 정확한 순서 (C-1·M-1·M-8·M-18·L-4·M-21 반영)

> 아래는 **의사코드**다. 변수 초기화·타입·로그는 구현에서 채운다. 그러나 **판정 순서**(`[DONE]` → 정상 EOF → 미완료 EOF), **예외별 `stop_reason`**, **`finally`의 최종 저장 1회**는 바꾸지 않는다.
>
> **v1.2(M-21)**: `fetch`는 **읽기 루프를 갖지 않는다.** §5.8의 `_read_events`가 연결·읽기·재연결·중복 제거·C-1 종단 판정을 모두 마치고, `fetch`는 그 이벤트를 받아 텍스트·`on_event`·저장·체크포인트를 하고, 예외를 `StreamResult`로 접고, `finally`에서 최종 저장을 한 번 한다.

```python
def fetch(self, request, *, store=None, run_id=None, text_prefix="",
          resumed=False, on_event=None, catch_keyboard=False):
    if store is not None and run_id is None:
        run_id = store.new_run_id()
    if store is None and run_id is not None:
        raise UsageError("--run-id requires partial saving", code="SG-U003")   # L-12
    started = self._clock()
    result = StreamResult(request=request, run_id=run_id, status=None,
                          content_type=None, stop_reason=StopReason.INTERNAL,
                          complete=False, events=0, bytes_read=0, bytes_decoded=0,
                          text_chars=len(text_prefix),
                          last_event_id=request.last_event_id, elapsed_sec=0.0,
                          tail="", tail_kind="none", partial_path=None, error=None,
                          resumed_from=run_id if resumed else None,   # N-6: 재개 여부 플래그
                          reconnects=0)
    start_index = 0            # 다음 파서가 쓸 index(번호 공간). M-8
    base_events = 0            # 지금까지 실제로 남긴 이벤트 수(재개면 meta.events)
    count = 0                  # 이번 실행에서 emit한 수
    last_cp_events = 0
    last_cp_chars = result.text_chars
    pending_text: list[str] = []      # 체크포인트 사이 새 텍스트
    emergency_text: list[str] = []    # 비상 저장용(최근 4 MiB만)
    emergency_chars = 0
    state = _StreamState()      # emit 클로저가 먼저 볼 수 있게 바인딩(try에서 start_index로 재바인딩)

    def emit(ev: SSEEvent) -> None:
        nonlocal count, last_cp_events
        count += 1
        result.events = base_events + count
        result.status = state.status            # 열린 연결의 상태를 체크포인트마다 반영
        result.content_type = state.content_type
        result.bytes_read = state.wire()
        result.bytes_decoded = state.decoded()
        if ev.last_event_id is not None:
            result.last_event_id = ev.last_event_id
        if not ev.is_done:
            result.text_chars += len(ev.data)
            pending_text.append(ev.data)
            # 비상용은 최근 4 MiB만 유지(§8.6)
            emergency_text.append(ev.data); emergency_chars += len(ev.data)
            while emergency_chars > 4 * 1024 * 1024 and emergency_text:
                emergency_chars -= len(emergency_text.pop(0))
        if on_event is not None:
            try:
                on_event(ev)
            except (KeyboardInterrupt, SystemExit):
                raise
            except BaseException as exc:
                raise _CallbackError(exc) from exc     # M-1
        if store is not None:
            store.append_events(run_id, [ev], start_index=ev.index)   # 번호는 파서가 준 값
            if (count - last_cp_events >= 25
                    or result.text_chars - last_cp_chars >= 262144):
                _checkpoint(store, run_id, request, result,
                            pending_text=pending_text, complete=False, error=None)
                last_cp_events = count
                last_cp_chars = result.text_chars

    try:
        if store is not None:
            store.begin_run(run_id, request)             # 최초면 meta 생성, 재개면 그대로
            start_index = store.next_index(run_id)       # M-8: 마지막 index + 1
            base_events = store.load_meta(run_id).events
            result.events = base_events
        state = _StreamState(next_index=start_index)
        for ev in self._read_events(request, state):     # §5.8: 유일한 읽기 루프
            emit(ev)                                     # 중복 제거는 이미 끝났다
        result.stop_reason = state.stop_reason or StopReason.DONE   # C-1
        result.error = state.error
    except UsageError:
        raise                                   # 설정 오류는 결과로 접지 않는다
    except _CallbackError as wrapped:
        # 호출자 버그: 결과로 접지 않는다. 남기는 부분 기록에는 원인을 표시하고
        # finally 저장을 거친 뒤 **원 예외**를 그대로 올린다(M-1).
        result.stop_reason = StopReason.INTERNAL
        result.error = InternalError("on_event callback failed")
        result.error.__cause__ = wrapped.original
        raise wrapped.original
    except CancelError as exc:
        result.stop_reason = (StopReason.DEADLINE if isinstance(exc, DeadlineExceeded)
                              else StopReason.CANCELLED)
        result.error = exc
    except TransportError as exc:
        result.stop_reason = StopReason.TRANSPORT
        result.error = exc
    except ProtocolError as exc:
        result.stop_reason = StopReason.PROTOCOL
        result.error = exc
    except StoreError as exc:
        result.stop_reason = StopReason.STORE
        result.error = exc
    except KeyboardInterrupt:
        if not catch_keyboard:
            raise                               # finally 저장은 실행된다
        result.stop_reason = StopReason.CANCELLED
        result.error = CancelError("interrupted by keyboard", code="SG-C002")
    except Exception as exc:                    # 마지막 안전망
        result.stop_reason = StopReason.INTERNAL
        result.error = InternalError(_mask_secrets(str(exc)))
        result.error.__cause__ = exc
    finally:
        result.elapsed_sec = round(self._clock() - started, 3)
        result.reconnects = state.reconnects
        result.bytes_read = state.wire()
        result.bytes_decoded = state.decoded()
        parser = state.parser
        raw_tail = parser.pending_tail if (parser is not None and not parser.done_seen) else ""
        result.tail = raw_tail[:TAIL_CAP]
        result.tail_kind = ("truncated" if len(raw_tail) > TAIL_CAP
                            else sse_tail_kind(result.tail))
        result.complete = (result.stop_reason is StopReason.DONE
                           and result.error is None)
        if self.deadline is not None and self.deadline.expired():
            result.warnings.append("deadline exceeded; final save still ran "
                                   "(data preservation wins over the deadline)")
        if store is not None:
            try:
                path = _checkpoint(store, run_id, request, result,
                                   pending_text=pending_text,
                                   complete=result.complete, error=result.error,
                                   final=True)
                result.partial_path = str(path)
            except (StoreError, OSError) as exc:
                err = exc if isinstance(exc, StoreError) else StoreError(
                    str(exc), code="SG-S001")
                result.stop_reason = StopReason.STORE
                result.complete = False           # 기록 없는 완료는 완료가 아니다
                result.error = err
                _emergency_save(store, run_id, "".join(emergency_text), err)
    return result
```

**`_checkpoint` — 확정 시그니처 (M-18 · N-4 · M-19)**

```python
def _checkpoint(store: PartialStore, run_id: str, request: StreamRequest,
                result: StreamResult, *,
                pending_text: list[str], complete: bool,
                error: StreamGuardError | None,
                final: bool = False) -> Path:
    text = "".join(pending_text)
    if text:
        appended, truncated = store.append_text(run_id, text)   # append + flush + fsync
        pending_text.clear()
        if truncated and not any("max_text_bytes" in w for w in result.warnings):
            result.warnings.append("partial text hit max_text_bytes; "
                                   "full text stays in events.jsonl")
    meta = store.update_meta(          # ← text_bytes·text_sha256·text_truncated를 스토어가 채운다(N-4)
        run_id,
        url=mask_url(request.url),
        method=request.method,
        fingerprint=request.fingerprint(),
        status=result.status,
        content_type=result.content_type,
        stop_reason=("running" if not final else result.stop_reason.value),
        complete=complete,
        error_code=(error.code if error is not None else None),
        error_message=(_mask_secrets(str(error))[:400] if error is not None else None),
        last_event_id=result.last_event_id,
        events=result.events,
        bytes_read=result.bytes_read,
        bytes_decoded=result.bytes_decoded,
        text_chars=result.text_chars,
        tail=result.tail[:store.tail_max_bytes],
        tail_kind=result.tail_kind,
        pid=os.getpid(),
    )
    if final and error is not None:
        store.append_resume_offset(run_id, attempt=meta.attempts,
                                   stop_reason=result.stop_reason.value,
                                   last_event_id=result.last_event_id,
                                   text_chars=result.text_chars)
        meta = store.load_meta(run_id)
    return store.save(meta, final=final)      # ← 커밋 지점
```

- **커밋 경계(M-19)**: `text.part` append(flush+fsync)는 "바이트가 디스크에 있다"만 뜻하고, `text_bytes`·`text_sha256`·`text_truncated`는 **`save()`가 `partial.json`을 원자 교체하는 순간**에만 바뀐다. 두 파일은 원자적으로 묶이지 않으므로 그 사이에 죽으면 `text.part`가 `text_bytes`보다 **최대 1체크포인트 앞선다**. 이 초과분은 **미커밋 꼬리**이며 손상이 아니다(§8.7이 채택한다). 그래서 순서는 반드시 **① append → ② `update_meta`(파일 기준 값 확정) → ③ `save`(교체)** 이고, ③이 커밋이다.
- `_checkpoint`는 **`update_meta`로 병합**한다. `created_at`·`attempts`·`resume_offsets`는 `update_meta`가 보존하므로 최종 저장에서도 사라지지 않는다.
- `_checkpoint`의 중간 호출은 `final=False`다(`text.part` flush + `partial.json` 교체). `finally`의 호출만 `final=True`(필요하면 `result.txt` 생성 + `resume_offsets` 추가 + `events.jsonl`·`text.part` fsync).
- `_emergency_save()`는 `StoreError`를 **던지지 않는다**(이미 실패 경로다). `error.detail["emergency_path"]`에 결과를 적는다(§8.6).
- **저장 순서(L-4)**: 읽기 루프 중단 → 응답/소켓 close(제너레이터의 연결별 `finally`) → 파서 final flush(이미 끝났으면 no-op) → 저장. 이미 읽은 바이트는 `_RawReader`/파서 메모리에 있으므로 **소켓을 먼저 닫아도 손실이 없다**. 소켓을 먼저 닫는 편이 "서버가 토큰 생성을 멈추는" 시간을 앞당긴다. §6.5가 이 순서를 그대로 적는다.
- `--allow-partial`로 exit 0이 되어도 `partial.json`의 `complete`는 **false**다. 종료 코드와 완료 플래그는 별개다(§9.7).
- **`resumed_from`(N-6)**: `text_prefix`의 길이가 아니라 `resumed` 플래그로 정한다. 텍스트가 0자인 run을 재개해도 `run_id`가 남는다.
- **`state.next_index`와 `result.events`**: 전자는 번호 공간(중복 제거로 빈 번호 포함), 후자는 실제로 남긴 이벤트 수다. `max_events`는 전자로 센다(L-11).

### 5.10 내부 함수 계약 (M-18 · M-21 — `fetch`가 부르는 것들)

문서가 정한 공개 API 밖이지만, **이름·역할·실패 방식이 고정**되어야 구현자가 추측하지 않는다.

```python
class _CallbackError(Exception):
    """on_event 콜백 예외를 finally 저장까지 끌고 가기 위한 내부 표식."""
    def __init__(self, original: BaseException) -> None:
        super().__init__(type(original).__name__)
        self.original = original

@dataclass
class _StreamState:
    """§5.8. 읽기 상태의 단일 소유자."""

def _read_events(self, request: StreamRequest,
                 state: _StreamState) -> Iterator[SSEEvent]:
    """§5.8. **유일한 읽기 루프.** 열기·읽기·닫기·재연결·중복 제거·C-1 판정.
    이벤트는 중복 제거 후 yield하고, 실패는 예외로 던진다.
    정상 종료는 state.stop_reason(DONE|EOF)+state.error로 나타낸다."""

def _split_url(url: str) -> tuple[str, str, int | None, str]:
    """(scheme, host, port, path). http/https 아니면 UsageError(SG-U001).
    userinfo는 경고 후 버리고 Host에 넣지 않는다."""

def _default_factory(scheme: str, host: str, port: int | None,
                     timeout: float,
                     context: ssl.SSLContext | None) -> http.client.HTTPConnection: ...

def _request_headers(self, request: StreamRequest) -> dict[str, str]:
    """Accept/Cache-Control/Accept-Encoding/User-Agent/Last-Event-ID를 넣고
    사용자 Host를 버린다. CR/LF는 UsageError(SG-U002)."""

def _get_response(self, conn) -> http.client.HTTPResponse:
    """§5.2의 상한·취소·데드라인 처리. 재호출하지 않는다."""

def _open(self, request: StreamRequest) -> _OpenResponse:
    """리다이렉트(최대 5회)·상태 검사·리더 선택·204 처리. 실패는 예외."""

def _check_stop(self) -> None:
    """cancel.check() → deadline.check() 순서. 매 루프 선두에서 부른다."""

def _backoff(self, attempt: int, retry_ms: int | None) -> float:
    """base = retry_ms/1000 또는 reconnect_delay; min(base * 2**(attempt-1), 30.0)."""

def _cancellable_sleep(self, delay: float) -> None:
    """`delay`초를 자되 취소·데드라인을 poll_interval마다 본다. **반환값 없음(N-2).**
    데드라인은 min(delay, remaining)으로 자고 자고 나서 deadline.check()가 SG-D001을 던진다.
    취소는 잠에서 깨면 바로 돌아오고, 다음 `_check_stop()`이 SG-C001을 던진다.
    이름은 이것 하나만 쓴다(v1.0의 _sleep_cancellable 금지)."""

def _mask_secrets(text: str) -> str:
    """Bearer <token>, sk-…, user:pass@, 쿼리 값을 마스킹. 4xx 본문·경고용."""

def _emergency_save(store: PartialStore, run_id: str, text: str,
                    error: StreamGuardError) -> None:
    """§8.6. **예외를 던지지 않는다.** 결과는 error.detail["emergency_path"]에."""
```

- `_open`은 204를 만나면 `no_content()`를 돌려주고, `_read_events`가 `HEADERS → DONE`으로 끝낸다. `_open`이 직접 완료를 만들지 않는다(저장·집계는 `fetch`의 몫).
- `_open` 안의 `_split_url` 실패는 **첫 URL이면 `UsageError`, 리다이렉트 대상이면 `TransportError(SG-T007)`** 로 감싼다(L-10).
- `parser.retry_ms`는 파서가 마지막으로 본 `retry:` 값이다(§3.4). 없으면 `reconnect_delay`.
- **`_read_events`가 읽기 루프의 단일 소유자다(M-21).** `fetch`·`iter_events`·`_checkpoint` 중 어느 것도 `opened.read()`/`parser.feed()`를 직접 부르지 않는다.
- **`_checkpoint`는 파서를 받지 않는다**(M-21). 꼬리·카운터는 이미 `StreamResult`에 있고, 텍스트 필드는 `update_meta`가 파일 기준으로 채운다(N-4).

---

## 6. 취소 전파 상세

### 6.1 네 가지 취소원

| 취소원 | 감지 | 지연 | 종료 코드 |
|---|---|---|---|
| 사용자 `Ctrl+C` (CLI) | SIGINT 핸들러 → `token.cancel("signal")` + **`raise KeyboardInterrupt`** | **즉시**(연결·헤더·본문 모두) | 4 |
| 프로그램 `token.cancel()` | read poll마다 `check()` | ≤ `poll_interval`(0.25초) | 4 |
| 데드라인 | 연결·헤더·read마다 `expired()` | ≤ `poll_interval` | 5 |
| 두 번째 `Ctrl+C` | 핸들러가 `os._exit(130)` | 즉시(정리 없음) | 130 |

> v1.0은 "핸들러 설치 → `KeyboardInterrupt` 없음 → 헤더에서 최대 10초"라는 모순이 있었다(M-2). v1.1은 **핸들러가 예외를 던진다**. PEP 475는 시그널 핸들러가 예외를 던지면 인터럽트된 호출을 재시도하지 않으므로, 블로킹 소켓 호출이 **즉시** `KeyboardInterrupt`로 끝난다. `fetch(catch_keyboard=True)`가 이를 `SG-C002`로 접어 저장·exit 4를 보장한다.

### 6.2 CLI 시그널 처리 (정확한 코드)

```python
# cli.py 안, main()에서만
def install_cancel_handlers(token: CancelToken) -> Callable[[], None]:
    if threading.current_thread() is not threading.main_thread():
        return lambda: None
    previous: dict[int, Any] = {}
    state = {"count": 0}

    def handler(signum, frame):
        state["count"] += 1
        if state["count"] == 1:
            token.cancel("signal")
            try:
                print("\nstream-guard: finishing (partial will be saved); "
                      "press Ctrl+C again to abort", file=sys.stderr)
            except Exception:
                pass
            # 블로킹 소켓 호출을 즉시 끊는다(PEP 475 재시도 없음). fetch가 SG-C002로 접는다.
            raise KeyboardInterrupt
        # 두 번째 Ctrl+C: 즉시 종료. 마지막 체크포인트까지만 보존된다.
        os._exit(130)

    for sig in (signal.SIGINT,):
        previous[sig] = signal.signal(sig, handler)
    if hasattr(signal, "SIGTERM"):
        try:
            previous[signal.SIGTERM] = signal.signal(signal.SIGTERM, handler)
        except (ValueError, OSError):
            pass
    def restore() -> None:
        for sig, old in previous.items():
            try: signal.signal(sig, old)
            except (ValueError, OSError): pass
    return restore
```

- **첫 신호**: `token.cancel()`로 다른 스레드·다음 poll에도 취소를 알리고, `KeyboardInterrupt`를 던져 지금 블로킹된 호출을 끊는다. 출력은 stderr 한 줄(파일 저장·락 금지 — 시그널 컨텍스트).
- **두 번째 신호**: `os._exit(130)`으로 **정리 없이** 끝낸다. "지금 당장 멈춰라"는 뜻이며, 마지막 체크포인트(최대 25이벤트/256 KiB 전)까지만 보존된다. **이 방식 하나로 통일**한다(L-3). `signal.raise_signal(SIGINT)`나 `SIG_DFL` 복원은 쓰지 않는다(복원 시점 경쟁이 생긴다).
- `SIGTERM`도 같은 핸들러를 쓴다. 첫 `SIGTERM`은 `KeyboardInterrupt`로 취소(exit 4), 두 번째는 `os._exit(130)`. Windows에서 등록이 실패하면 무시한다.
- `restore()`는 `finally`에서 부른다. CLI가 직접 `SIGINT`를 처리하므로 `KeyboardInterrupt`가 `fetch` 밖으로 새지 않는다(`catch_keyboard=True`).

### 6.3 `fetch`의 `KeyboardInterrupt` 처리

```python
except KeyboardInterrupt:
    if not catch_keyboard:
        raise                      # finally의 저장은 실행된다(라이브러리 기본)
    result.stop_reason = StopReason.CANCELLED
    result.error = CancelError("interrupted by keyboard", code="SG-C002")
```

- `catch_keyboard=False`(라이브러리 기본)여도 **`finally`의 최종 저장은 실행**된다. 그 뒤 `KeyboardInterrupt`가 그대로 올라간다.
- CLI는 `catch_keyboard=True`로 부르고, 반환된 결과의 `SG-C002`를 exit 4로 매핑한다. `SG-C002`는 **CLI에서 실제로 발생하는 경로**다(§9.7 표).

### 6.4 "취소했는데 서버는 계속 돈다"를 막는 지점

이 도구가 보장하는 것은 **클라이언트 쪽 연결 종료**다. 서버가 `req.signal`/`res.on('close')`/`is_disconnected()`를 업스트림 LLM 호출에 전파하는지는 **서버의 몫**이다. 도구는 다음을 한다.

1. `[DONE]` 또는 취소 시 **즉시** 응답을 닫는다(`resp.close()`, `conn.close()`, `shutdown`).
2. 부분 저장을 마치고 프로세스를 끝낸다(좀비 스레드 없음).
3. 서버가 연결 종료를 늦게 알아도, 클라이언트가 더 이상 바이트를 읽지 않으므로 **프록시 버퍼가 차면** 서버 write가 막힌다(TCP backpressure). 이는 보조 효과이지 보장이 아니다.
4. `docs/RUNBOOK.md`에 "서버 쪽 전파(`res.on('close')`, `is_disconnected`)를 반드시 구현하라"고 적는다.

### 6.5 중단 시 처리 순서 (확정 — L-4)

```
취소/데드라인/오류 감지
  → 읽기 루프 중단 (더 이상 feed하지 않음)
  → resp.close(); conn.close()          # 제너레이터의 연결별 finally(M-21). 이미 읽은 바이트는 메모리에 있다
  → parser.close()                      # 정상 경로에서만(§5.8). 이미 끝났으면 no-op — 중단 경로는 꼬리를 pending_tail로 보존
  → store.save(final=True)              # text.part flush + partial.json 원자 교체 (+ 결과면 result.txt)
  → StreamResult 반환
```

- **소켓을 먼저 닫아도 데이터가 사라지지 않는 이유**: 마지막 `read()`가 돌려준 바이트는 파서 버퍼에 있고, 디코더의 미완성 바이트도 메모리에 있다. 커널 수신 버퍼에 남은 바이트는 **어차피 읽지 않기로 한 바이트**다(취소·데드라인 경로). 정상 EOF 경로는 EOF까지 읽은 뒤 닫는다.
- 저장이 실패하면 `stop_reason=STORE`, `error=SG-S001/002`로 바꾸고, stderr에 "부분 저장 실패 — 메모리에 있던 마지막 N자"를 출력하며 §8.6 비상 경로를 시도한다.

---

## 7. `PartialJSONParser` 상세

### 7.1 목적 분리

| 용도 | 함수 | 실패 허용 |
|---|---|---|
| 스트리밍 중 UI 미리보기 | `feed()` + `pending`/`classify_tail()` | 예, 복구값 |
| 완료 후 저장·등록 | `is_complete_json()` / `loads_strict()` | 아니오, 엄격 |
| 연속 JSON 조각 추출 | `feed()`/`finish()`의 `JSONPiece` | 조각 단위 |

**미완성 JSON은 절대 "완료"로 취급하지 않는다.** `preview`는 화면용이며 `repaired=True`로 표시된다.

### 7.2 조각 추출 알고리즘 (A안 — 버퍼 끝 값 보류)

**문제(M-6)**: `raw_decode`는 버퍼에 보이는 만큼만 소비한다(`raw_decode("123",0) → (123,3)`, `raw_decode("1e",0) → (1,1)`). 그래서 "보이는 즉시 확정"하면 ① `123`+`456`이 두 조각이 되고(J9 실패) ② `1e`가 `1`로 조용히 잘린다. 반대로 "버퍼 끝 숫자면 보류"만 넣으면 `12345` 한 번(J8)이 조각 0개가 된다. **입력 바이트가 같고 다른 것은 "더 오는가"뿐**이므로 두 규칙은 동시에 성립할 수 없다.

**A안(채택)**: **값의 끝이 버퍼 끝이거나, 값 뒤에 "값 경계"가 아직 확인되지 않으면 확정하지 않는다.** 확정은 다음 `feed()` 또는 `finish()`에서. 대가는 마지막 조각의 확정 지연 1회이며, 미리보기는 `pending`/`preview`가 덮는다.

```python
_NEXT_BOUNDARY = set(" \t\r\n,]}") | set('{["-0123456789tfn')   # 공백·구분자·새 값의 시작

def _boundary_ok(self, end: int) -> bool:
    if end >= len(self._buf):
        return False                     # 버퍼 끝: 더 이어질 수 있다 → 보류
    return self._buf[end] in _NEXT_BOUNDARY

def feed(self, text: str) -> list[JSONPiece]:
    self._buf += text
    out: list[JSONPiece] = []
    while True:
        i = self._pos
        n = len(self._buf)
        while i < n and self._buf[i] in " \t\r\n":
            i += 1
        self._pos = i                    # 앞 공백은 소비(꼬리에 남기지 않는다)
        if i >= n:
            break
        try:
            value, end = self._decoder.raw_decode(self._buf, i)
        except (json.JSONDecodeError, RecursionError):
            break                        # 보류: 다음 feed에서 다시 시도(L-13)
        if not self._boundary_ok(end):
            break                        # 값 경계 미확인 → 보류
        piece = JSONPiece(value=value,
                          start=self._offset + i,
                          end=self._offset + end,
                          text=self._buf[i:end])
        out.append(piece)
        self._pieces.append(piece)
        self._pos = end
    # 앞부분 압축: 64 KiB 이상 소비했으면 버린다(오프셋 유지)
    if self._pos > 65536:
        self._offset += self._pos
        self._buf = self._buf[self._pos:]
        self._pos = 0
    if len(self._buf) - self._pos > self._max_buffer_chars:
        raise PartialJSONError("partial JSON buffer exceeded", code="SG-J003",
                               detail={"chars": len(self._buf) - self._pos})
    return out
```

```python
def finish(self) -> PartialJSONResult:
    if self._finished is not None:
        return self._finished
    i = self._pos
    n = len(self._buf)
    while i < n and self._buf[i] in " \t\r\n":
        i += 1
    self._pos = i
    if i < n:
        try:
            value, end = self._decoder.raw_decode(self._buf, i)
        except (json.JSONDecodeError, RecursionError):
            value = end = None
        if end is not None:
            rest = self._buf[end:]
            if rest.strip() == "":
                piece = JSONPiece(value=value, start=self._offset + i,
                                  end=self._offset + end, text=self._buf[i:end])
                self._pieces.append(piece)
                self._pos = n
    tail = self._buf[self._pos:].strip()
    kind, preview, repaired = classify_tail(tail)
    self._finished = PartialJSONResult(pieces=tuple(self._pieces), tail=tail,
                                       tail_kind=kind, preview=preview,
                                       repaired=repaired)
    return self._finished

@property
def pending(self) -> str:
    """아직 확정되지 않은 원문(보류 값 + 꼬리). finish 이후에는 ""."""
    if self._finished is not None:
        return ""
    return self._buf[self._pos:].lstrip()
```

- `raw_decode(buf, i)`는 **i 위치에서 시작하는 완전한 JSON 값 하나**만 소비한다. 연속 JSON(`{...}{...}`)에 정확히 맞는다.
- **숫자는 "경계가 확인된 뒤" 확정된다.** `123`+`456`은 `123456` 한 조각, `1e`는 `1`이 아니라 꼬리(`incomplete`, preview `1.0`)다.
- 공백은 값 사이에서만 건너뛴다. 꼬리 앞 공백은 `finish()`가 `strip()`한다.
- `max_buffer_chars`는 **문자 수** 기준이다. 4 MiB면 한글 4 MiB자(최대 12 MiB 메모리)까지 허용. 상한 초과는 `SG-J003`.
- `feed()`는 **확정된 조각만** 돌려준다. `finish()`는 누적된 전체 조각을 `PartialJSONResult.pieces`로 돌려준다.
- `finish()`는 멱등이다(같은 결과 반환). `reset()`은 버퍼·오프셋·조각·`_finished`를 모두 비운다.

### 7.3 꼬리 분류 (`classify_tail`)

```python
def classify_tail(tail: str) -> tuple[str, Any | None, bool]:
    s = tail.strip()
    if not s:
        return ("none", None, False)
    repaired_text = _repair(s)
    if repaired_text is None:
        return ("invalid", None, False)
    try:
        value = json.loads(repaired_text)
    except (json.JSONDecodeError, RecursionError):
        return ("invalid", None, False)
    return ("incomplete", value, repaired_text != s)
```

`_repair(s)` 규칙 (순서대로):

1. **구조 스캔**: 문자열/이스케이프 상태를 추적하며 `{`/`[` 스택을 만든다. 닫는 괄호가 스택 top과 다르면 `None`(invalid).
2. 문자열 안에서 끝났으면 닫는 따옴표를 붙인다. 마지막 문자가 홀로 남은 `\`면 `\\`를 먼저 붙인다.
3. 후행 쉼표를 제거한다: `re.sub(r",(\s*[}\]])", r"\1", s)`를 반복 적용하고, 그래도 마지막 의미 문자가 `,`면 제거한다. (`{"a":1,}`와 `[1,2,]`를 살린다.)
4. 잘린 리터럴 복구: `t`/`tr`/`tru` → `true`, `f`/`fa`/`fals` → `false`, `n`/`nu`/`nul` → `null`.
5. 잘린 숫자 복구: 끝이 `-`/`.`/`e`/`E`/`e+`/`e-`면 `0`을 붙인다(`1e` → `1e0`, `-` → `-0`).
6. 스택을 역순으로 닫는다(`}`/`]`).
7. 결과가 원문과 같으면(이미 완전) 원문을 돌려준다 — 호출자가 `tail_kind`를 "none"으로 볼 수 있게 `finish()`가 먼저 공백을 걸러낸다.

**복구 불가 예시**: `{"a":}`, `{"a" 1}`, `[1,2}}`, `{"a": trux}`, 제어문자가 문자열 안에 있는 경우, `1.2.3`.

### 7.4 엣지 케이스 표 (`pieces`는 **`finish()` 이후** 값)

| # | 입력 | `feed` 직후 | `finish()` 후 pieces | tail | kind | preview |
|---|---|---|---|---|---|---|
| J1 | `{"a":1}` | 0(보류) | 1 | `""` | none | None |
| J2 | `{"a":1} \n` | 1 | 1 | `""` | none | None |
| J3 | `{"a":1}{"b":2` | 1 | 1 | `{"b":2` | incomplete | `{"b": 2}` |
| J4 | `{"items":[1,2,` | 0 | 0 | 전체 | incomplete | `{"items": [1, 2]}` |
| J5 | `{"q":"hel` | 0 | 0 | 전체 | incomplete | `{"q": "hel"}` |
| J6 | `{"q":"a\` | 0 | 0 | 전체 | incomplete | `{"q": "a\\"}` |
| J7 | `{"a":}` | 0 | 0 | 전체 | invalid | None |
| J8 | `12345` | 0(보류) | **1** | `""` | none | None |
| J9 | `123` + `456` (두 feed) | 0 / 0 | **1**(값 `123456`) | `""` | none | None |
| J10 | `true` | 0(보류) | 1 | `""` | none | None |
| J11 | `tru` | 0 | 0 | `tru` | incomplete | `True` |
| J12 | `[1,2,]` | 0 | 0 | 전체 | incomplete | `[1, 2]`, repaired True |
| J13 | `{"a":1} garbage` | 1 | 1 | `garbage` | invalid | None |
| J14 | 공백만 | 0 | 0 | `""` | none | None |
| J15 | 4 MiB 초과 꼬리 | — | — | — | `SG-J003` | — |
| J16 | `1e` | 0 | 0 | `1e` | incomplete | `1.0`, repaired True |
| J17 | `1.2.3` | 0 | 0 | `1.2.3` | invalid | None |

> J12는 "후행 쉼표"를 복구하므로 `invalid`가 아니라 `incomplete`로 분류된다. 표의 표기는 **복구 전 원문이 유효 JSON이 아님**을 강조한 것이다. 구현은 `("incomplete", [1,2], True)`를 돌려준다.
> J2는 값 뒤에 공백이 있으면 **경계가 확인된 것**으로 보고 `feed`에서 확정한다. J1·J8·J10은 버퍼 끝이라 보류하고 `finish()`에서 확정한다(같은 바이트, 다른 시점).
> **모든 분할 불변성**: J3·J4·J8·J9·J11·J12·J16 원문을 **어떤 위치에서 두 조각으로 나눠 feed해도** `finish()` 결과(조각 값·오프셋·tail·kind)가 같아야 한다(`test_feed_split_every_position`).

### 7.5 `PartialJSONParser`를 `fetch`에 붙이는 방법 (선택 기능)

CLI `fetch --json-events`는 각 이벤트의 `data`를 `PartialJSONParser`에 넣어 조각을 NDJSON으로 출력한다. 이때 **조각은 `feed()`가 확정한 것만 즉시 출력하고, `finish()` 전에는 "완료"로 표시하지 않는다.** 꼬리는 stderr에 요약한다. 이 기능은 §9.2/§9.3의 `--events`와 별개다. **v0.1 범위에서는 구현하지 않는다**(§16.3 후속). `client.py`가 `partialjson.py`를 import하지 않는 이유다.

---

## 8. `PartialStore` 상세

### 8.1 위치

```
Windows:  %LOCALAPPDATA%\stream-guard\partials\<run_id>\
Linux:    $XDG_STATE_HOME/stream-guard/partials/<run_id>/   (기본 ~/.local/state/...)
macOS:    ~/Library/Application Support/stream-guard/partials/<run_id>/
```

- `STREAM_GUARD_STATE_DIR` 환경변수가 있으면 그 아래 `partials/`.
- `--state-dir`가 최우선.
- 디렉터리 권한: POSIX `0o700`, 파일(`partial.json`·`events.jsonl`·`text.part`·`result.txt`) `0o600`. `umask`는 무시하고 생성 직후 `os.chmod`로 맞춘다(Windows는 `try/except OSError`로 무시). 스트림 내용에는 모델 출력·URL이 들어갈 수 있으므로 같은 사용자만 읽게 한다.
- 임시 `.tmp-*`도 0600으로 만든다(`tempfile.mkstemp`는 기본 0600).

### 8.2 `run_id`

```
YYYYMMDDTHHMMSS-<6 hex>       예: 20261206T213012-a1b2c3
```

- 정규식 `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`만 허용. 추가로 **거부**:
  - `..` 포함, `/`·`\`·드라이브 문자(`C:`) 포함,
  - **끝이 `.` 또는 공백**(Windows 경로 축약),
  - **Windows 예약 이름**(대소문자 무시, 확장자 무시): `CON`, `PRN`, `AUX`, `NUL`, `COM1`~`COM9`, `LPT1`~`LPT9`.
  - 위반은 `UsageError(SG-U006)`. 경로 탈출·디렉터리 축약 방지(L-8).
- `new_run_id()`는 같은 초에 충돌하면 hex를 다시 뽑는다(최대 10회).

### 8.3 파일 4개 (스키마 2)

```
<run_dir>/
├── partial.json     # 메타데이터 + 카운터 + 해시(텍스트 본문 없음). 원자적 교체
├── events.jsonl     # 디스패치된 이벤트 1줄 1개. append + flush
├── text.part        # 지금까지의 텍스트(상한까지). append + 체크포인트 때 fsync
└── result.txt       # (완료 시에만) 최종 텍스트. text.part 사본
```

`partial.json`의 정확한 스키마(`schema: 2`):

```json
{
  "schema": 2,
  "run_id": "20261206T213012-a1b2c3",
  "created_at": "2026-12-06T12:30:12.345Z",
  "updated_at": "2026-12-06T12:30:14.001Z",
  "url": "https://api.example.com/v1/chat?key=***",
  "method": "POST",
  "fingerprint": "sha256:...",
  "status": 200,
  "content_type": "text/event-stream",
  "stop_reason": "cancelled",
  "complete": false,
  "error_code": "SG-C001",
  "error_message": "cancelled by signal",
  "last_event_id": "evt_42",
  "events": 42,
  "bytes_read": 12345,
  "bytes_decoded": 12000,
  "text_chars": 3400,
  "text_bytes": 8900,
  "text_sha256": "sha256:...",
  "text_truncated": false,
  "tail": "data: {\"delta\":\"hel",
  "tail_kind": "incomplete",
  "attempts": 1,
  "pid": 12345,
  "resume_offsets": [
    {"attempt": 1, "text_chars": 3400, "last_event_id": "evt_42",
     "stop_reason": "cancelled", "at": "2026-12-06T12:30:14.001Z"}
  ]
}
```

- **`text` 필드는 없다**(M-9). 본문은 `text.part`에 있고, `text_bytes`·`text_sha256`·`text_chars`만 `partial.json`이 안다. 이로써 체크포인트마다 최대 16 MiB를 다시 쓰지 않는다.
- `text.part`는 `max_text_bytes`(기본 16 MiB)까지 append한다. 넘으면 **더 append하지 않고** `text_truncated=true`로 표시한다(전체는 `events.jsonl`에 남는다). **조용히 자르지 않는다**: CLI가 경고를 출력하고 `StreamResult.warnings`에 넣는다.
- **`text_bytes`는 "커밋된 길이"다(M-19).** `partial.json` 교체 순간에만 갱신되고, `text.part`가 그보다 앞서 있을 수 있다(초과분 ≤1체크포인트 = **미커밋 꼬리**). 초과분은 손상이 아니며 재개가 채택한다(§8.7).
- `text_sha256`은 **`text.part[:text_bytes]`(커밋된 접두)의 SHA-256**(`sha256:` 접두)이다. `PartialStore`가 증분 해시로 유지하되, **메타에 쓰는 값은 커밋 시점의 길이까지의 해시**다. 재개 시 무결성 확인도 이 범위로만 한다(§8.7).
- `text_truncated=true`면 `result.txt`도 `text.part`와 같은 상한까지만 쓴다. 전체 텍스트는 `events.jsonl`의 `index` 순서로 `data`를 이어 붙여 복원한다(`test_events_jsonl_text_reconstruct`).
- `created_at`/`updated_at`은 `datetime.fromtimestamp(clock(), timezone.utc)`로 만든 UTC ISO-8601(`...Z`)이다. `clock`은 `time.time`(벽시계)이고, 스트림 구간 측정의 `time.monotonic`과 섞지 않는다.
- `tail`도 별도 상한 **64 KiB**(`tail_max_bytes`). 넘으면 `tail`을 자르고 `tail_kind="truncated"`로 표시한다(스키마에 `tail_truncated`를 추가하지 않는다).
- `attempts`는 **재개할 때마다 +1**이며 `update_meta`가 보존한다. `resume_offsets`는 append만 한다.
- **중간 체크포인트의 `stop_reason`은 `"running"`** 이다(아직 끝나지 않았다). 종단 저장(`final=True`)에서만 `done`/`cancelled`/… 가 된다. 프로세스가 죽으면 `"running"`인 채로 남아 "중단됨"을 구분할 수 있다.

`events.jsonl` 한 줄:

```json
{"index":0,"event":"message","id":null,"retry":null,"data":"...","bytes":123}
```

- `bytes`는 그 이벤트 `data`의 UTF-8 바이트 수다(누적 오프셋이 아니다. 누적은 `index`로 재구성한다).
- **`index`는 그 run 전체의 순번**이다(재개·재연결 포함). `append_events(..., start_index=)`가 `start_index + 순번`을 쓰고, `fetch`는 이벤트 하나에 `ev.index`를 그대로 넘긴다. 파서의 `SSEEvent.index`도 `start_index`에서 시작하므로 둘이 일치한다(M-8). **중복 제거로 건너뛴 이벤트의 번호는 비어 있을 수 있고(구멍), 그 번호는 재사용하지 않는다** — 그래서 재개 시작점은 줄 수가 아니라 `next_index()`(마지막 index+1)다(M-21).
- `data`는 그대로(개행은 `\n` 이스케이프). 한 줄이 너무 길면(> `max_event_bytes`) 쓰지 않고 `{"index":n,"omitted":true,"bytes":n}`만 남긴다.
- append는 `open(path, "a", encoding="utf-8", newline="\n")` + `flush()`. **`fsync`는 체크포인트 때만**(매 이벤트 fsync는 너무 비싸다). 생성 직후 `chmod 0600`(L-17).

### 8.4 원자적 쓰기 (`atomic_write`) — C-2 수정판

```python
def atomic_write(path, data: bytes, *, retries=6, delay=0.02,
                 mode: int = 0o600) -> None:
    path = os.fspath(path)
    directory = os.path.dirname(os.path.abspath(path)) or "."
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(tmp, mode)              # L-17 (Windows는 제한적: 무시)
        except OSError:
            pass
        for attempt in range(retries + 1):
            try:
                os.replace(tmp, path)
                break
            except PermissionError as exc:   # Windows 잠금(백신/인덱서)
                if attempt == retries:
                    raise StoreError(f"atomic replace failed: {path}",
                                     code="SG-S002",
                                     detail={"attempts": attempt + 1}) from exc
                time.sleep(delay * (2 ** attempt))
        if os.name == "posix":
            dfd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass
```

- **`os.replace`는 같은 볼륨 안에서 원자적이다.** tmp를 반드시 대상과 같은 디렉터리에 만든다(`tempfile.mkstemp(dir=...)`).
- **재시도 소진 시 `StoreError(SG-S002)`** 를 던진다. `raise`만 하면 `PermissionError`가 새어 나가 `fetch`의 `finally`가 잡지 못하고 exit 9가 된다(감사 C-2 재현). `for ... else`는 쓰지 않는다(도달 불가 dead code).
- Windows에서 대상이 잠겨 있으면 6회, 0.02·0.04·0.08·0.16·0.32·0.64초(총 ~1.26초) 재시도.
- **`os.replace` 전에 대상을 지우지 않는다.** 지우면 원자성이 깨져 창이 생긴다.
- POSIX 디렉터리 fsync는 rename의 내구성을 보장한다. Windows는 지원하지 않으므로 생략.
- `tmp` 이름이 남지 않도록 `finally`에서 정리(정상 경로·예외 경로 모두). `SIGKILL`은 `finally`를 실행하지 않으므로 남을 수 있다(§8.5의 stale 정리, §13.3 G).

### 8.5 체크포인트 정책 (선형 I/O — M-9)

| 시점 | 저장 내용 |
|---|---|
| 이벤트 25개마다 | `events.jsonl` flush, `text.part`에 새 텍스트 append + flush + fsync(추가분이 있을 때만), `partial.json` 교체 |
| 새 텍스트 256 KiB마다 | 위와 동일 |
| 중단 확정 시 (`final=True`) | 위 + `resume_offsets` 추가 + `events.jsonl`·`text.part` fsync |
| 완료 시 (`complete=True`) | `result.txt` = `text.part` 사본(원자적), `partial.json`은 `complete=true`로 마지막 갱신 |

**한 체크포인트의 순서(고정)**

```
① store.append_text(...)      # text.part append + flush + fsync  (추가분이 있을 때만)
② store.update_meta(...)      # text.part 기준으로 text_bytes·text_sha256·text_truncated를 스토어가 채운다(N-4)
③ store.save(meta)            # partial.json 원자 교체 = **커밋 지점**
```

- ③이 끝나야 "이 바이트까지는 재개로 복구 가능"이 된다. ②와 ③ 사이에 죽으면 `text.part`가 `text_bytes`보다 앞서고, 그 초과분은 **미커밋 꼬리**다(손상 아님, §8.7).

- **비용은 스트림 길이에 선형이다**: 체크포인트마다 쓰는 텍스트는 **직전 체크포인트 이후 새 바이트뿐**이고, `partial.json`은 수 KB다. 100 MB 스트림에서도 총 쓰기 ≈ 스트림 크기 + 수 MB(`test_checkpoint_cost_is_linear`).
- `text_sha256`은 증분 해시다(`PartialStore`가 run별 hasher를 유지). 체크포인트마다 전체를 다시 해시하지 않는다. 재개로 미커밋 꼬리를 채택하면 다음 체크포인트가 **파일 끝까지** 다시 커밋하므로 해시·`text_bytes`는 자동으로 맞는다.
- 체크포인트 사이에 프로세스가 죽으면 최대 25개 이벤트/256 KiB를 잃는다. `events.jsonl`·`text.part`는 append라 그 사이 것도 남아 있을 수 있다(`text.part`는 `text_bytes`보다 최대 1체크포인트 앞선다).
- `save()`는 `PartialMeta` → `json.dumps(ensure_ascii=False, sort_keys=True, indent=2)` → UTF-8 → `atomic_write(mode=0o600)`. **내부의 `OSError`는 `StoreError(SG-S001)`로 감싼다**(C-2). `final=True`면 호출자가 `stop_reason=STORE`로 바꾼다.
- `ensure_run()`은 디렉터리 생성(0700) 후 **stale `.tmp-*` 정리**(M-13): ① mtime이 `stale_tmp_sec`(기본 24시간)보다 오래됐거나 ② 이름에 든 pid가 죽은 것. 살아 있는 pid의 tmp는 건드리지 않는다.
- **동시에 두 프로세스가 같은 `run_id`에 쓰지 않는다.** `run_id`는 실행마다 새로 만들고, `--resume`은 사용자가 명시한다. `save()`에 `fcntl`/`msvcrt` 락은 두지 않는다(단일 소유자 가정). `partial.json`에 `pid`를 남겨 진단에 쓴다.

### 8.6 최종 저장 실패 시 비상 경로 (M-12)

```
store.save(final=True) 실패 (StoreError/OSError)
  → stop_reason=STORE, error=SG-S001/SG-S002
  → 메모리의 최근 텍스트(최대 4 MiB)를 임시 파일에 한 번 쓴다:
     1순위: <state_dir>/<run_id>/.emergency-<run_id>-<rand>.txt
     2순위: tempfile.gettempdir()/stream-guard-emergency-<run_id>-<rand>.txt
     파일은 tempfile.mkstemp(prefix=..., suffix=".txt")로 만들고 0600, 예측 불가 이름
  → 그 경로를 stderr와 StreamResult.error.detail["emergency_path"]에 남김
  → exit 7
```

- **`$TMPDIR` 문자열을 쓰지 않는다.** Windows에는 보통 없고(`TEMP`), POSIX 다중 사용자 `/tmp`에서 umask 022로 쓰면 0644가 되어 모델 출력이 남에게 읽힌다. `tempfile.gettempdir()` + `mkstemp`(0600)를 쓴다.
- `--state-dir` 아래를 먼저 시도해 같은 디스크·같은 권한을 얻는다.
- 비상 경로도 실패하면 `detail["emergency_path"]=None`으로 두고 **텍스트 길이와 마지막 200자**를 stderr에 남긴다. 조용히 잃지 않는다.
- `result.txt`가 이미 있으면(완료 저장 성공) 비상 경로를 부르지 않는다.

### 8.7 재개

```python
meta = store.load_meta(run_id)                    # 없으면 NotFoundError(SG-S005)
if request.fingerprint() != meta.fingerprint and not force:
    raise ResumeMismatchError("resume target does not match request", code="SG-S003")
prefix, adopted = store.resume_text(run_id)       # M-19: 커밋 접두 검증 + 미커밋 꼬리 채택
request = replace(request, last_event_id=meta.last_event_id or request.last_event_id)
meta = store.update_meta(run_id, attempts=meta.attempts + 1)   # 재개 이력 보존
result = client.fetch(request, store=store, run_id=run_id,
                      text_prefix=prefix, resumed=True)        # N-6
# CLI: if adopted: result.warnings.append(f"미커밋 꼬리 {adopted}바이트를 재개 접두에 붙였습니다")
```

**커밋 경계 검사(M-19) — `store.resume_text()`의 정확한 규칙**

```text
raw       = text.part 전체 바이트
committed = raw[: meta.text_bytes]          # 커밋된 접두
uncommitted = raw[meta.text_bytes:]         # 미커밋 꼬리 (0 ≤ len ≤ 1체크포인트)

① sha256(committed) != meta.text_sha256  →  StoreError(SG-S004)   # 진짜 손상
② prefix  = committed.decode("utf-8")     # strict. 커밋 경계는 항상 문자 경계다 → 실패는 SG-S004(외부 손상)
③ tail    = uncommitted.decode("utf-8", "replace")   # 꼬리는 잘린 문자를 용서한다
④ return (prefix + tail, len(uncommitted))           # 채택. 다음 체크포인트가 커밋한다
```

- **초과분을 버리지 않는다.** 꼬리에는 `events.jsonl`에는 이미 남았지만 `partial.json` 교체 직전에 죽은 마지막 텍스트가 들어 있다(데이터 보존이 이 도구의 요지다). 채택하면 `text_chars`는 `len(prefix)`에서 시작하고, 다음 체크포인트가 파일 끝까지 해시·`text_bytes`를 다시 커밋한다.
- **`--force-resume`은 `SG-S003`(fingerprint)만 우회하고 `SG-S004`는 우회하지 않는다**(§8.9). 미커밋 꼬리는 `SG-S004`가 아니므로 애초에 `--force-resume`이 필요 없다.
- `text.part`가 없거나 0바이트면 `prefix=""`, `adopted=0`이다(텍스트 0자인 run 재개 포함).
- `--resume`은 **같은 `run_id` 디렉터리**에 이어 쓴다. `events.jsonl`·`text.part`도 append다.
- **이벤트 index는 이어진다**: `fetch`가 `start_index = store.next_index(run_id)`(마지막 index+1, 구멍 포함)로 시작하고 `result.events`는 `meta.events`(실제로 남긴 수)에서 시작한다. 재개 후에도 `events.jsonl`의 `index`는 중복되지 않는다(M-8, M-21). `meta.events`도 `base_events + 새 이벤트 수`로 갱신된다.
- `text_prefix`는 `text.part`에 **이미 있으므로 다시 append하지 않는다**(채택한 미커밋 꼬리도 파일에 있으므로 마찬가지다). `text_chars`만 `len(prefix)`에서 시작한다.
- 서버가 `Last-Event-ID`를 무시하고 처음부터 보내면 `id` 중복 제거가 막아 준다. `id`가 없으면 중복이 생길 수 있음을 출력 경고로 알린다.
- 재개 오프셋(`resume_offsets`)은 **사람이 읽는 정보**다. 바이트 재개에 쓰지 않는다.
- **재개 힌트는 실행 가능한 형태로 출력한다**(M-16): 마스킹된 URL + `--resume <id>` + "1차 실행과 같은 `-X`/`-H`/`--data-file`/`--text-path`를 다시 지정하세요"(요청은 저장하지 않으므로).

### 8.8 `PartialStore` 엣지 표

| # | 상황 | 기대 |
|---|---|---|
| S1 | 새 `run_id` 저장 | 4개 파일 생성(`result.txt`는 완료 시), `partial.json` 파싱 가능, `schema=2` |
| S2 | 저장 중 SIGKILL(자식 프로세스) | `partial.json`이 **항상** 유효 JSON(교체 전/후 중 하나). `text.part[:text_bytes]`의 해시는 **항상** `text_sha256`과 일치하고, 초과분은 ≤1체크포인트의 미커밋 꼬리다(M-19). `.tmp-*`는 남을 수 있고, 다음 `ensure_run`이 정리한다 |
| S3 | `os.replace`가 `PermissionError` 2회 | 재시도 후 성공 |
| S4 | `os.replace`가 항상 `PermissionError` | `StoreError(SG-S002)`, tmp 없음 |
| S5 | 정의되지 않은 `run_id` 로드 | `SG-S005`, `exit 10` |
| S6 | 손상된 `partial.json` | `SG-S004` |
| S7 | 텍스트가 `max_text_bytes` 초과 | `text_truncated=true`, 경고, `text.part`가 상한에서 멈춤 |
| S8 | 재개 fingerprint 불일치 | `SG-S003` |
| S9 | `run_id="../../etc"` 또는 `"CON"` | `SG-U006`(경로 거부) |
| S10 | 이벤트 1000개 append | 줄 수 1000, `index` 0..999, 마지막 줄 개행 |
| S11 | 재개 후 append | `index`가 `next_index()`(마지막 index+1)부터 이어짐, `text.part`에 prefix 중복 없음 |
| S12 | **커밋된 접두**(`text.part[:text_bytes]`)와 `text_sha256` 불일치 | `SG-S004`. 미커밋 꼬리와의 차이는 손상이 아니다 |
| S13 | 오래된 `.tmp-*`가 있는 디렉터리에 `ensure_run` | stale tmp만 삭제, 살아 있는 pid의 tmp는 유지 |
| S14 | `text.part`에 미커밋 꼬리(≤1체크포인트)가 있다 | 재개가 `resume_text()`로 채택(경고 출력), 다음 체크포인트에서 커밋. `SG-S004` 아님(M-19) |

### 8.9 `StreamRequest.fingerprint()` 정의 (M-7)

`§3.1`의 `fingerprint`는 **재개 대상이 같은 요청인지**를 판정한다. 규칙:

```text
fingerprint = "sha256:" + sha256(
    method.encode("utf-8") + b"\n" +
    url.encode("utf-8") + b"\n" +
    sha256(body if body is not None else b"").hexdigest().encode("ascii")
).hexdigest()
```

- **헤더는 넣지 않는다.** `Authorization` 토큰 갱신만으로 재개가 `SG-S003`으로 막히면 안 된다(가장 흔한 상황).
- **URL은 원문(마스킹 전)으로 해싱**하되, 원문은 **저장하지 않는다**. `partial.json.url`은 `mask_url()`을 거친 값이고 `fingerprint`는 단방향 해시다.
- **본문은 2차 해시**로 넣는다(길이·내용 노출 없이 변경만 감지). 다른 본문으로 재개하면 `SG-S003`이다 — "앞부분 + 다른 질문"이 섞이는 것을 막는다.
- `--force-resume`은 **이 검사만** 우회한다(손상 검사 `SG-S004`는 우회하지 않는다).
- `tests/test_models.py`가 ① 헤더만 바뀌면 같은 지문 ② 본문이 바뀌면 다른 지문 ③ 지문 문자열에 URL 조각이 없다 를 확인한다.

---

## 9. CLI 상세

### 9.1 공통

```python
def main(argv: Sequence[str] | None = None) -> int:
    configure_stdio()
    argv_list = list(sys.argv[1:] if argv is None else argv)
    json_mode = "--json" in argv_list          # 오류 출력 형식 판정(파싱 전)
    args = None
    try:
        args = build_parser().parse_args(argv_list)
        return _dispatch(args)
    except StreamGuardError as exc:
        _print_error(exc, json_mode=json_mode)
        return exc.exit_code
    except KeyboardInterrupt:
        return EXIT_INTERRUPTED
    except BrokenPipeError:
        _silence_stdout()
        return EXIT_INTERRUPTED
    except SystemExit:
        raise                                   # --version/--help
    except Exception as exc:                    # 마지막 안전망. traceback은 --debug에서만.
        _print_internal(exc, debug=bool(getattr(args, "debug", False)))
        return EXIT_INTERNAL
```

- `--version`·`--help`는 argparse가 `SystemExit(0)`을 던진다. `main`은 잡지 않고 `__main__.py`의 `raise SystemExit(main())`이 그대로 전달한다. 테스트는 `assertRaises(SystemExit)`를 쓴다(L-16c).
- `_silence_stdout()`은 `os.dup2(os.open(os.devnull, os.O_WRONLY), 1)`로 flush 시점의 "Exception ignored" 노이즈를 막는다(L-16d).
- `--json`이면 오류도 **stdout**에 JSON 한 개로 쓴다(스크립트가 파싱). 아니면 stderr에 사람용.

`configure_stdio()` (모든 진입점에서 첫 줄):

```python
def configure_stdio() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass
```

- **바이트 입력은 `sys.stdin.buffer`에서 읽는다.** 텍스트 래퍼의 줄바꿈 변환을 타지 않는다.
- `BrokenPipeError`(예: `| head`)는 오류가 아니다. 130으로 조용히 끝낸다.

```python
def _print_error(exc: StreamGuardError, *, json_mode: bool) -> None:
    if json_mode:
        json.dump({"ok": False, **exc.to_dict()}, sys.stdout,
                  ensure_ascii=False, sort_keys=True)
        sys.stdout.write("\n")
    else:
        print(f"stream-guard: error: {exc.code}: {exc}", file=sys.stderr)
        if exc.hint:
            print(f"  hint: {exc.hint}", file=sys.stderr)
```

#### 전역 옵션 — 서브커맨드 앞/뒤 모두 (C-4 수정판)

| 옵션 | 기본 | 의미 |
|---|---|---|
| `--version` | — | `stream-guard 0.1.0` (부모 파서에만) |
| `--json` | off | 기계 판독 출력 |
| `--quiet` | off | 사람용 요약 억제(오류는 유지) |
| `--debug` | off | 내부 예외 traceback |
| `--no-color` | off | 색 없음(색은 쓰지 않지만 호환용) |
| `--state-dir PATH` | 플랫폼 기본 | 부분 저장 루트 |

**argparse 바인딩 규칙**: 전역 옵션은 부모 파서와 **모든 서브파서**에 같은 이름으로 추가하되, 서브파서 사본은 `default=argparse.SUPPRESS`로 둔다. `SUPPRESS`면 서브파서가 그 속성을 **아예 쓰지 않으므로** 부모가 세팅한 값이 살아남는다. 서브파서에 `default=False`를 주면 뒤에 병합되며 부모 값을 덮어써 조용히 사라진다(감사 재현: `["--json","fetch","u"] → Namespace(json=False)`).

```python
_GLOBAL_DEFAULTS = {"json": False, "quiet": False, "debug": False,
                    "no_color": False, "state_dir": None}

def _add_global_options(p: argparse.ArgumentParser, *, on_parent: bool) -> None:
    def dflt(name):
        return _GLOBAL_DEFAULTS[name] if on_parent else argparse.SUPPRESS

    p.add_argument("--json", action="store_true", default=dflt("json"),
                   help="기계 판독 출력(오류 포함)")
    p.add_argument("--quiet", action="store_true", default=dflt("quiet"),
                   help="사람용 요약 억제")
    p.add_argument("--debug", action="store_true", default=dflt("debug"),
                   help="내부 예외 traceback")
    p.add_argument("--no-color", action="store_true", default=dflt("no_color"),
                   help="색 없음(호환용)")
    p.add_argument("--state-dir", metavar="PATH", default=dflt("state_dir"),
                   help="부분 저장 루트")

def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="stream-guard",
                     description="SSE stream guard: keep the tail, propagate cancel")
    _add_global_options(parser, on_parent=True)
    parser.add_argument("--version", action="version", version=f"stream-guard {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    for name, add, func in _SUBCOMMANDS:          # fetch, parse, partial-json, selftest, doctor
        sp = sub.add_parser(name, help=_HELP[name])
        _add_global_options(sp, on_parent=False)  # SUPPRESS
        add(sp)
        sp.set_defaults(func=func)
    return parser
```

- `_dispatch(args)`는 `getattr(args, "json", False)`처럼 **없을 수 있는 속성**으로 읽는다.
- 회귀 테스트 2개가 필수다: `test_global_option_before_subcommand`(`["--json","fetch",...]` → JSON 한 개), `test_global_option_after_subcommand`(같은 결과). `--quiet`·`--state-dir`도 같은 방식으로 확인한다.

`cli.py`의 import 블록은 다음과 같다(N-1 — 빠진 것이 없어야 첫 오류 경로·`--out`·재개에서 `NameError`가 안 난다).

```python
import argparse
import json
import math
import os
import signal
import sys
import threading
import time
from dataclasses import replace
from typing import Any, Callable, Sequence

from .cancel import CancelToken, Deadline
from .client import StreamClient, default_state_dir
from .errors import (EXIT_INTERNAL, EXIT_INTERRUPTED, EXIT_OK, PartialJSONError,
                     StreamGuardError, UsageError, exit_code_for)
from .models import SSEEvent, StreamRequest, StreamResult, mask_url
from .store import PartialStore
```

- 파일은 `pathlib`·`tempfile`을 직접 쓰지 않고 `PartialStore`에 맡긴다(`--out`만 `os.replace`).
- 같은 목록을 `tests/test_static.py`의 화이트리스트와 맞춰 둔다(테스트는 **허용** 목록만 보므로 누락을 잡지 못한다).

argparse의 기본 오류는 `UsageError(SG-U001)`로 바꾼다:

```python
class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        raise UsageError(message, code="SG-U001")
```

### 9.2 `stream-guard fetch`

```
stream-guard fetch URL [options]
```

| 옵션 | 기본 | 의미 |
|---|---|---|
| `-X`, `--method` | GET | HTTP 메서드 |
| `-H`, `--header "K: V"` | — | 반복 가능. CR/LF 금지 |
| `-d`, `--data TEXT` | — | 요청 본문(UTF-8) |
| `--data-file PATH` | — | 본문 파일. `-`는 stdin |
| `--last-event-id ID` | — | 재개 헤더 |
| `--deadline SEC` | 없음 | 전체 벽시계 상한. **0보다 큰 유한수**여야 함 |
| `--connect-timeout SEC` | 10 | 연결 상한(데드라인으로 클램프됨) |
| `--read-timeout SEC` | 30 | 바이트가 하나도 안 올 때의 상한 |
| `--header-timeout SEC` | 10 | 응답 헤더 대기 상한 |
| `--poll-interval SEC` | 0.25 | 취소·데드라인 확인 주기 |
| `--header-cancel-poll` | off | 헤더 대기 중 프로그램 취소를 poll 간격으로 확인(비취소 timeout은 `SG-T005`) |
| `--max-event-bytes N` | 2097152 | 이벤트/꼬리 상한 |
| `--max-events N` | 0(무제한) | 이벤트 수 상한. 0은 `None`으로 변환 |
| `--max-total-bytes N` | 0(무제한) | 와이어 바이트 총량 상한. 0은 `None` |
| `--max-decoded-bytes N` | 268435456 | 압축 해제 후 총량 상한(폭탄 방어) |
| `--max-reconnects N` | 0 | `Last-Event-ID` 재연결 횟수 |
| `--reconnect-delay SEC` | 0.5 | 백오프 기준 |
| `--require-done` | off | `[DONE]` 없이 EOF면 미완료(`SG-T011`) |
| `--require-sse` | off | `Content-Type`이 `text/event-stream`이 아니면 실패 |
| `--no-gzip` | off | `Accept-Encoding: identity` |
| `--insecure` | off | TLS 검증 끔(경고) |
| `--text` | **기본** | 각 이벤트 `data`를 이어 붙여 stdout에 출력. `--events`와 함께 **명시**하면 `SG-U003`(M-20) |
| `--no-text` | — | 텍스트 출력 끔(`--json` 단독 실행용, M-11). `--events`는 **stdout에 관해** 이 옵션을 함의한다 |
| `--events` | — | 이벤트마다 NDJSON 한 줄(`SSEEvent.to_dict()`)을 stdout에. **stdout 텍스트 출력을 끈다**(M-20). `--out`을 주면 텍스트는 파일로만 간다 |
| `--data-join STR` | `""` | `--text`에서 이벤트 사이 구분자 |
| `--text-path PATH` | — | 각 이벤트 data를 JSON으로 보고 경로의 문자열 추출(예: `choices.0.delta.content`) |
| `--out PATH` | — | 텍스트를 파일로(원자적 교체). stdout에는 요약만 |
| `--run-id ID` | 자동 | 부분 저장 디렉터리 이름 |
| `--resume RUN_ID` | — | 이전 부분에서 재개 |
| `--force-resume` | off | fingerprint 불일치 무시 |
| `--no-save-partial` | off | 부분 저장 안 함(메모리만) |
| `--allow-partial` | off | 부분이 저장됐으면 중단(2/3/4/5)도 exit 0 |
| `--json` | off | 결과 JSON을 stdout에 |

**옵션 조합 검증** (`UsageError`)

| 조합 | 코드 |
|---|---|
| `--json` + 텍스트 출력이 켜져 있음(`--text` 명시 또는 기본값) + `--out` 없음 + `--no-text` 없음 | `SG-U003` |
| `--json` + `--events` | `SG-U003` (stdout을 두 형식이 다툰다) |
| `--events` + `--text`(명시) | `SG-U003` (`--events`는 stdout 텍스트를 끈다 — M-20) |
| `--text-path` + `--events` | `SG-U003` |
| `--text-path` + `--no-text` | `SG-U003` (추출한 텍스트를 버릴 이유가 없다) |
| `--resume` + `--run-id`(다른 값) | `SG-U003` |
| `--resume` + `--no-save-partial` | `SG-U003` |
| `--run-id` + `--no-save-partial` | `SG-U003` (L-12) |
| `--data` + `--data-file` | `SG-U003` |
| `--deadline`이 0 이하/`NaN`/`inf` | `SG-U004` |
| URL 스킴이 http/https 아님 | `SG-U001` |
| 헤더에 CR/LF | `SG-U002` |

> `--resume`과 `--last-event-id`를 같이 주면 **명시한 `--last-event-id`가 이긴다**(경고 출력).
> `--json --no-text`가 **스크립트의 기본형**이다. `--json`만 쓰면 텍스트가 stdout의 JSON을 덮으므로 `SG-U003`이고, `--out`을 주면 텍스트는 파일로 간다.
> `--events`의 기본형은 **`--events` 단독**이다(텍스트를 원하면 `--out PATH`).

**실행 흐름**

```python
def _validate_fetch_args(args) -> None:
    if args.deadline is not None and not (math.isfinite(args.deadline) and args.deadline > 0):
        raise UsageError("--deadline must be a finite number > 0", code="SG-U004")
    if args.json and not args.no_text and not args.out:
        raise UsageError("--json prints the JSON result on stdout; add --no-text "
                         "(or --out PATH to send the text to a file)", code="SG-U003")
    if args.json and args.events:
        raise UsageError("--json and --events both write stdout", code="SG-U003")
    if args.events and args.text_explicit:
        raise UsageError("--events writes NDJSON on stdout and turns stdout text off; "
                         "drop --text (use --out PATH if you want the text as a file)",
                         code="SG-U003")
    if args.text_path and (args.events or args.no_text):
        raise UsageError("--text-path needs the text output", code="SG-U003")
    if args.data is not None and args.data_file is not None:
        raise UsageError("--data and --data-file are exclusive", code="SG-U003")
    if args.no_save_partial and (args.resume or args.run_id):
        raise UsageError("--no-save-partial cannot be combined with --resume/--run-id",
                         code="SG-U003")
    if args.resume and args.run_id and args.resume != args.run_id:
        raise UsageError("--resume and a different --run-id", code="SG-U003")
```

`--text`/`--no-text`는 같은 dest(`args.no_text`)를 쓰는 `store_true`/`store_false` 쌍으로 정의하고, 기본값은 `False`(텍스트 켬)다. `--text`가 **명시**되면 `args.text_explicit=True`도 세운다(작은 `argparse.Action` 하나). 이 플래그가 `--events`와의 충돌을 판정하는 **유일한 근거**다 — 기본값으로 켜져 있는 `--text`와 `--events`는 충돌이 아니다(M-20).

**`--events` 출력 규칙(M-20 — 확정)**

| 조합 | stdout | `--out` 파일 | 판정 |
|---|---|---|---|
| `--events` | NDJSON 이벤트 줄만 | — | 정상(텍스트는 버린다. 메모리에도 쌓지 않는다) |
| `--events --no-text` | 위와 같음 | — | 정상(같은 뜻을 명시) |
| `--events --out f` | NDJSON만 | 텍스트 | 정상(텍스트는 파일로만) |
| `--events --text` | — | — | `SG-U003` |
| `--events --json` / `--events --text-path` | — | — | `SG-U003` |

- NDJSON은 **이벤트마다 정확히 한 줄**이고 사이에 텍스트 조각이 끼지 않는다. `data`는 항상 포함한다(`to_dict(include_data=True)`).
- 구현은 하나다: `sink.stdout_enabled = (not no_text and not events and not json and not out)`. `--events`를 위해 `args.no_text`를 바꾸지 않는다(바꾸면 `--out` 텍스트까지 꺼진다).

```python
def _cmd_fetch(args) -> int:
    _validate_fetch_args(args)                 # 위 표. 실패는 UsageError
    request = _build_request(args)
    deadline = Deadline(args.deadline) if args.deadline is not None else None
    token = CancelToken()
    restore = install_cancel_handlers(token)
    store = None if args.no_save_partial else PartialStore(args.state_dir or default_state_dir())
    collector = TextCollector(join=args.data_join, path=args.text_path,
                              emit_text=not args.no_text)
    # M-20: --events가 stdout을 차지하면 텍스트는 stdout으로 나가지 않는다. --out은 그대로 쓴다.
    text_to_stdout = (not args.no_text and not args.events
                      and not args.json and not args.out)
    sink = OutputSink(args.out, stdout_enabled=text_to_stdout)
    run_id = args.resume or args.run_id
    prefix = ""
    adopted_tail = 0
    if args.resume:
        prefix, adopted_tail = _verify_resume(store, args.resume, request,
                                              force=args.force_resume)   # §8.7, M-19
    def handle(ev):
        chunk = collector.add(ev)              # 이 이벤트가 만든 텍스트(없으면 "")
        if chunk:
            sink.write(chunk)
        if args.events:
            _emit_event(ev)
    try:
        client = _build_client(args, deadline=deadline, cancel=token)
        result = client.fetch(request, store=store, run_id=run_id,
                              text_prefix=prefix, resumed=args.resume is not None,
                              on_event=handle, catch_keyboard=True)
    finally:
        restore()
        sink.close()                           # --out 최종 교체(중단이어도)
    if adopted_tail:
        result.warnings.append(
            f"미커밋 꼬리 {adopted_tail}B를 재개 접두에 붙였습니다 "
            "(마지막 체크포인트 이후, 파일에 이미 있던 텍스트)")   # M-19
    if args.text_path and result.events > 0 and collector.found == 0:
        result.error = PartialJSONError(
            "--text-path matched no event", code="SG-J004",
            detail={"events": result.events, "path": args.text_path},
            hint="이벤트 스키마와 경로를 확인하세요(예: choices.0.delta.content)")
        result.warnings.append(f"0/{result.events} 이벤트에서 경로를 찾지 못했습니다 — "
                               "--text-path를 확인하세요")
    elif collector.skipped_path or collector.skipped_invalid_json:
        result.warnings.append(
            f"text-path: {collector.skipped_path} missing, "
            f"{collector.skipped_invalid_json} invalid JSON")
    result.skipped = {"path": collector.skipped_path,
                      "invalid_json": collector.skipped_invalid_json}
    code = exit_code_for_result(result, allow_partial=args.allow_partial)
    _print_summary(result, quiet=args.quiet)
    if args.json:
        json.dump(result.to_dict(ok=(code == 0)), sys.stdout,
                  ensure_ascii=False, sort_keys=True)
        sys.stdout.write("\n")
    return code
```

- `--out` 파일은 **임시 파일(`.<name>.sg-tmp`, 같은 디렉터리, 0600)에 쓰고 마지막에 `os.replace`**한다(T-9). 부분 중단 시에도 지금까지의 텍스트를 `--out`에 남긴다. 두 번째 Ctrl+C(`os._exit`)에서는 tmp가 남을 수 있고, 다음 실행이 같은 이름을 덮어쓴다. `--events --out`에서도 같다.
- `TextCollector`는 **`is_done=True`인 이벤트를 텍스트에 넣지 않는다**(`event` 이름이 `done`인 사용자 이벤트는 넣는다). `--text-path`가 있으면 각 `data`를 `json.loads`하고 경로를 따라간다. 값이 문자열이 아니면 `json.dumps(value, ensure_ascii=False)`로 넣는다. 경로가 없으면 건너뛰고 `skipped_path`를 올린다. JSON 파싱 실패는 `skipped_invalid_json`. **`found`(N-3)는 경로에서 값을 찾은 이벤트 수다** — `--text-path` 전량 미스 판정(`found == 0`)에 쓴다.
- `--events`는 `ev.to_dict()`를 `json.dumps(..., sort_keys=True)`로 한 줄씩. `data`는 항상 포함한다. **stdout에는 이것만 나간다**(M-20).
- `_verify_resume(store, run_id, request, *, force) -> tuple[str, int]`는 §8.7의 절차를 그대로 하고 **`(prefix, adopted)`** 를 돌려준다. `SG-S003`/`SG-S004`는 예외로 올린다(exit 7).
- `--insecure` 경고는 `result.warnings`에 **강제로** 남긴다(S-7).
- `--text-path` 전량 미스는 **스트림 완료와 별개**다: `result.complete=True`(서버는 끝까지 왔다), `result.error=SG-J004`, exit 6이고, 부분 파일의 `complete`도 true다. 사용자는 "답이 비었다"를 종료 코드로 안다.

**경로 해석 규칙** (`--text-path`)

```
path := segment ("." segment)*
segment := key | integer
```

- `choices.0.delta.content` → `obj["choices"][0]["delta"]["content"]`
- 리스트 인덱스는 10진 정수. 음수·범위 초과는 없음으로 본다.
- dict 키에 점이 있으면 표현할 수 없다(문서화).
- **전 이벤트 미스는 실패(exit 6, `SG-J004`)**, 일부 미스는 경고 + exit 0. "조용한 빈 답"을 만들지 않는다(M-10).

**사람용 요약 (stderr)**

성공:
```
stream-guard: done 42 events, 12345 B, 1.23s, last_event_id=evt_42
```
중단:
```
stream-guard: stopped (cancelled) after 12 events, 3456 B, 0.31s
  error:   SG-C001: cancelled by signal
  partial: C:\Users\me\AppData\Local\stream-guard\partials\20261206T213012-a1b2c3\partial.json
  resume:  stream-guard fetch "https://api.example.com/v1/chat?key=***" --resume 20261206T213012-a1b2c3
  note:    재개 시 -X/-H/--data-file/--text-path를 1차 실행과 동일하게 다시 지정하세요
           (헤더·본문은 저장하지 않습니다)
```

`--quiet`는 위 요약을 억제한다. 오류(`error:`)와 `note:`는 항상 남긴다. URL은 `mask_url()`을 거친다(M-16).

### 9.3 `stream-guard parse` (오프라인)

```
stream-guard parse [--file PATH | -] [options]
```

| 옵션 | 기본 | 의미 |
|---|---|---|
| `--file PATH` | `-`(stdin) | 입력 파일(바이너리로 읽음) |
| `--max-event-bytes N` | 2097152 | 파서 상한 |
| `--max-events N` | 0 | 이벤트 수 상한 |
| `--lenient-utf8` | off | 잘못된 UTF-8을 대체 문자로 |
| `--events` | **기본** | 이벤트 NDJSON |
| `--text` | — | data만 이어 붙임 |
| `--data-join STR` | `""` | `--text` 구분자 |
| `--stats` | — | 요약 JSON만 출력 |
| `--show-tail` | off | 꼬리를 stderr에 표시(길이 제한 4 KiB) |
| `--json` | off | `--stats`와 함께 결과 객체 |

`--max-events 0`은 파서에 `None`(무제한)으로 넘긴다.

**입력은 64 KiB read 루프로 읽는다**(L-16a). 파일 전체를 한 번에 `read()`하면 `--max-event-bytes`가 무의미하고 대용량 캡처에서 OOM이 난다. 루프는 `feed()`를 호출하고 이벤트를 즉시 출력하며, `[DONE]`에서 멈춘다.

**용도**: 캡처해 둔 원시 SSE를 **네트워크 없이** 다시 파싱해 "어디서 잘렸는지"를 본다. `--show-tail`이 이 도구의 디버깅 핵심이다.

출력 예 (`--events`, `SSEEvent.to_dict()` 키):
```json
{"bytes_offset":34,"comments":[],"data":"{\"delta\":\"안\"}","event":"message","event_id":"7","index":0,"is_done":false,"last_event_id":"7","retry_ms":null}
{"bytes_offset":61,"comments":[],"data":"[DONE]","event":"done","event_id":null,"index":1,"is_done":true,"last_event_id":"7","retry_ms":null}
```

`--stats` 출력:
```json
{"bytes":61,"complete":true,"done_seen":true,"events":2,"last_event_id":"7","tail":"","tail_kind":"none"}
```

- `tail_kind`는 **§4.8의 `sse_tail_kind()`** 하나만 쓴다(7.3의 `classify_tail()`은 JSON 수준이라 여기 쓰지 않는다). 64 KiB를 넘는 꼬리는 표시에서 자르고 `"truncated"`.
- 파일이 없으면 `UsageError(SG-U005)`.
- 잘못된 UTF-8은 기본 strict → `close_error`를 `DecodeError(SG-P004)`로 exit 3. `--lenient-utf8`이면 `\ufffd`로 바꾸고 `decode_errors`를 `stats.warnings`에 넣는다.

### 9.4 `stream-guard partial-json`

```
stream-guard partial-json [--file PATH | -] [options]
```

| 옵션 | 기본 | 의미 |
|---|---|---|
| `--file PATH` | `-`(stdin) | UTF-8 입력 |
| `--preview` / `--no-preview` | preview on | 꼬리 복구값 표시 |
| `--values` | off | 조각 값 전체를 출력(크면 요약) |
| `--strict` | off | 완전한 JSON 하나가 아니면 exit 6 |
| `--incremental` | off | stdin을 64 KiB씩 읽어 **확정된** 조각이 나올 때마다 출력 |
| `--max-buffer-chars N` | 4194304 | 꼬리 버퍼 상한 |
| `--json` | off | 결과 객체 |

사람용 출력:
```
pieces: 2
complete: false
tail_kind: incomplete (7 chars)
preview: {"b": 2}   (repaired)
```

`--strict`의 성공 조건: `pieces == 1 and tail_kind == "none"`. 아니면 `PartialJSONError(SG-J001)` → exit 6.

`--json` 출력:
```json
{"complete":false,"ok":true,"pieces":2,"preview":{"b":2},"repaired":true,"tail_chars":7,"tail_kind":"incomplete"}
```

> `--incremental`은 `feed()`가 **확정한** 조각만 출력한다(A안). 마지막 조각은 `finish()`에서 나오므로, 스트림이 끝난 뒤 한 번 더 출력될 수 있다. 이것이 "숫자 중간 절단으로 틀린 값"을 막는 대가다.

### 9.5 `stream-guard selftest` / `doctor`

| 명령 | 옵션 | 종료 코드 |
|---|---|---|
| `selftest` | `--verbose`, `--json`, `--filter SUBSTR`, `--timeout SEC`(케이스당, 기본 10) | 0 통과, 8 실패 |
| `doctor` | `--json`, `--network`, `--verbose` | 0(PASS/WARN만), 8 FAIL 있음 |

둘의 상세는 §10.

### 9.6 `StreamResult.to_dict()` — 고정 JSON 스키마

```json
{
  "schema": 1,
  "ok": true,
  "run_id": "20261206T213012-a1b2c3",
  "url": "https://api.example.com/v1/chat?key=***",
  "method": "POST",
  "status": 200,
  "content_type": "text/event-stream",
  "stop_reason": "done",
  "complete": true,
  "events": 42,
  "bytes_read": 12345,
  "bytes_decoded": 12000,
  "text_chars": 3400,
  "last_event_id": "evt_42",
  "elapsed_sec": 1.234,
  "tail": "",
  "tail_kind": "none",
  "partial_path": null,
  "resumed_from": null,
  "reconnects": 0,
  "skipped": {"path": 0, "invalid_json": 0},
  "warnings": [],
  "error": null
}
```

- `ok`는 CLI가 최종 종료 코드로 정한다(`exit 0`이면 true). `to_dict()`를 직접 부르면 `complete and error is None`이 기본값이다.
- `elapsed_sec`은 소수 3자리로 반올림(`round(x, 3)`).
- `partial_path`는 저장 레코드(`partial.json`)의 절대 경로. 저장하지 않았으면 null. 완료 저장에서도 채워진다.
- `skipped`는 `--text-path` 추출 실패 카운트다(M-10).
- `error`는 `{code,message,hint,detail}` 또는 null. `message`·`hint`·`warnings`도 마스킹된 문자열만.
- `tail`은 **최대 64 KiB**. 그보다 길면 `tail`을 자르고 `tail_kind="truncated"`.
- 키는 `sort_keys=True`로 직렬화한다. 스키마 버전은 `schema`(결과 JSON은 1, 부분 파일은 2 — 서로 다른 스키마다).

### 9.7 종료 코드 계산 (정확한 함수 — C-3)

```python
_ALLOW_PARTIAL_CODES = frozenset({
    "SG-C001", "SG-C002", "SG-D001",
    "SG-T005", "SG-T006", "SG-T009", "SG-T011",
    "SG-P001", "SG-P004", "SG-P005", "SG-P007",
})

def exit_code_for_result(result: StreamResult, *, allow_partial: bool) -> int:
    if result.error is not None:
        code = result.error.exit_code
    else:
        code = exit_code_for(result.stop_reason)      # errors.py 단일 소스

    # 부분이 실제로 저장된 경우에만 2/3/4/5를 0으로 바꾼다.
    # 1(사용법)·7(저장)·9(내부)·10(없음)은 절대 바꾸지 않는다.
    if (allow_partial
            and code in (2, 3, 4, 5)
            and result.partial_path is not None
            and result.error is not None
            and result.error.code in _ALLOW_PARTIAL_CODES):
        return EXIT_OK
    return code
```

| 상황 | stop_reason | error.code | exit |
|---|---|---|---:|
| `[DONE]` | done | — | 0 |
| 정상 EOF(꼬리 없음) | done | — | 0 |
| `204 No Content` | done | — | 0 |
| EOF + 꼬리 | eof | SG-T006 | 2 |
| `--require-done`인데 `[DONE]` 없음 | eof | SG-T011 | 2 |
| HTTP 4xx/5xx | transport | SG-T003 | 2 |
| 연결 실패 | transport | SG-T001 | 2 |
| read timeout(데드라인 아님) | transport | SG-T005 | 2 |
| gzip/deflate 잘림·불가 | transport | SG-T008 | 2 |
| 와이어 총량 초과 | transport | SG-T009 | 2 |
| 이벤트 상한 초과 | protocol | SG-P001 | 3 |
| UTF-8 깨짐 | protocol | SG-P004 | 3 |
| 압축 팽창 상한 | protocol | SG-P007 | 3 |
| 사용자 취소 | cancelled | SG-C001 | 4 |
| SIGINT | cancelled | SG-C002 | 4 |
| 데드라인 | deadline | SG-D001 | 5 |
| `--text-path` 전량 미스 | done(complete 유지) | SG-J004 | 6 |
| 부분 저장 실패 | store | SG-S002 | 7 |
| 재개 대상 없음 | store | SG-S005 | 10 |
| 예상 못 한 예외 | internal | SG-X001 | 9 |

`--allow-partial`은 **부분이 실제로 저장된 경우에만** 위 집합의 2/3/4/5를 0으로 바꾼다. 저장 실패(7)와 사용법 오류(1)는 바꾸지 않는다. `--text-path` 전량 미스(SG-J004)와 내부 오류(9)도 바꾸지 않는다.

### 9.8 CLI 예시

```bash
# 1) LLM 스트림을 텍스트로
stream-guard fetch https://api.example.com/v1/chat \
  -X POST -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  --data-file request.json --text-path choices.0.delta.content --out answer.txt

# 2) 5분 상한, 중단되면 부분 저장
stream-guard fetch https://api.example.com/v1/chat -X POST --data-file req.json \
  --deadline 300 --text --out answer.txt --json --no-text

# 3) 끊기면 3번까지 Last-Event-ID로 재연결
stream-guard fetch https://api.example.com/events --max-reconnects 3

# 4) 캡처 파일이 왜 잘렸는지
stream-guard parse --file capture.sse --stats --show-tail

# 5) 모델이 뱉은 부분 JSON 검사
cat chunk.json | stream-guard partial-json --preview --json

# 6) 재개(1차와 같은 -X/-H/--data-file/--text-path를 다시 지정)
stream-guard fetch https://api.example.com/v1/chat -X POST \
  -H "Authorization: Bearer $KEY" --data-file request.json \
  --text-path choices.0.delta.content \
  --resume 20261206T213012-a1b2c3 --text --out answer.txt

# 7) 기계 판독만
stream-guard fetch https://api.example.com/events --json --no-text
```

---

## 10. `doctor`와 `selftest`

### 10.1 `doctor` 검사 항목

| # | 검사 | PASS 조건 | 실패 시 |
|---|---|---|---|
| D1 | Python 버전 | `>= (3,10)` | FAIL |
| D2 | stdout UTF-8 | `configure_stdio()` 후 `sys.stdout.encoding.lower() in {"utf-8","utf8"}` | FAIL |
| D3 | `zlib` gzip 왕복 | `gzip.compress(b"\xed\x95\x9c")`을 풀어 `"한"` | FAIL |
| D4 | UTF-8 증분 디코더 | `b"\xed\x95"`+`b"\x9c"` → `"한"` | FAIL |
| D5 | 원자적 교체 | 임시 디렉터리에서 `atomic_write` 3회, 내용 일치 | FAIL |
| D6 | Windows `os.replace` 재시도 | `replace_retries >= 3` 설정 확인(실제 잠금 시뮬레이션은 selftest) | WARN |
| D7 | 상태 디렉터리 쓰기 | 실제 `partials/`에 `probe` 파일 생성·삭제 | FAIL |
| D8 | `http.client` + `ssl` | import, `ssl.OPENSSL_VERSION` 출력 | FAIL(import) |
| D9 | monotonic 해상도 | 3회 `clock()` 차이가 0 이상 | WARN(0만) |
| D10 | 줄바꿈 계약 | 파서에 `b"data: a\r\n\r\n"` → 이벤트 1 | FAIL |
| D11 | 선택: 네트워크 | `--network`일 때 `https://example.com` HEAD 3초 | WARN |
| D12 | 상태 디렉터리 잔여 tmp | `ensure_run` 후 `.tmp-*`가 0개(24시간 지난 것 정리) | WARN |

출력:
```
stream-guard doctor
  PASS  python            3.12.4
  PASS  stdout-utf8       utf-8
  PASS  gzip             ok
  PASS  utf8-incremental ok
  PASS  atomic-replace   ok (3/3)
  PASS  state-dir        C:\Users\me\AppData\Local\stream-guard
  PASS  newline-contract ok
  PASS  stale-tmp        none
  WARN  network          skipped (use --network)

8 passed, 1 warning, 0 failed
```

- `FAIL`이 하나라도 있으면 exit 8. `WARN`은 0.
- `--json`은 `{"ok":bool,"checks":[{"id","status","detail"}],"summary":{...}}`.
- `doctor`는 **네트워크를 쓰지 않는다**(`--network` 제외).

### 10.2 `selftest` 케이스 (28개)

`selftest`는 **127.0.0.1의 임시 포트**에 `http.server.ThreadingHTTPServer`를 띄워 실제 소켓으로 검사한다. 외부 네트워크 없음, 전체 10초 이내 목표.

| # | 이름 | 검사 |
|---:|---|---|
| 1 | `sse-basic` | `data: a\n\n` → 이벤트 1 |
| 2 | `sse-crlf-split` | `\r`/`\n` 분할 → 조기 디스패치 없음 |
| 3 | `sse-utf8-bytewise` | `한😀` 1바이트씩 → 정확 |
| 4 | `sse-multidata` | `data: a\ndata: b` → `a\nb` |
| 5 | `sse-comments` | 주석만 → 이벤트 0 |
| 6 | `sse-done` | `[DONE]`에서 멈춤 |
| 7 | `sse-oversize` | 2 MiB+1 → `SG-P001` |
| 8 | `sse-tail` | 빈 줄 없는 끝 → tail 보존 |
| 9 | `json-complete` | `{"a":1}` + finish → complete |
| 10 | `json-tail` | `{"a":1}{` + finish → piece 1 + tail |
| 11 | `json-preview` | `{"items":[1,2,` → 복구 |
| 12 | `json-invalid` | `{"a":}` → invalid |
| 13 | `store-roundtrip` | 저장→로드, 텍스트·해시 일치 |
| 14 | `store-replace-retry` | `os.replace` 2회 실패 후 성공 |
| 15 | `store-corrupt` | 깨진 JSON → `SG-S004` |
| 16 | `client-fetch` | mock SSE 3이벤트 + `[DONE]` → done |
| 17 | `client-gzip` | gzip 본문 → 같은 이벤트 |
| 18 | `client-chunked` | chunked 전송 → 같은 이벤트 |
| 19 | `client-abrupt` | 중간 절단 → `SG-T006` + 부분 |
| 20 | `client-cancel` | 무한 스트림 0.3초 후 취소 → ≤1.5초, 부분 |
| 21 | `client-deadline` | 0.4초 상한 → `SG-D001` |
| 22 | `client-reconnect` | 1회 끊김 + `Last-Event-ID` → 이어짐 |
| 23 | `cli-fetch-json` | `--json --no-text` 스키마·exit 0 |
| 24 | `cli-parse` | stdin 바이트 → NDJSON |
| 25 | `cli-partial-json` | `--strict` 실패 → exit 6 |
| 26 | `cli-utf8-stdout` | `PYTHONIOENCODING=cp1252`에서 한글 요약이 죽지 않음 |
| 27 | `client-clean-eof` | `[DONE]` 없이 깨끗한 EOF → complete, exit 0 (C-1) |
| 28 | `cli-json-no-text` | `--json --no-text` stdout이 정확히 JSON 1개 (M-11) |

각 케이스는 `(id, func)` 리스트로 정의하고, `--filter`는 id 부분 문자열 매칭. 실패는 예외 메시지와 traceback(verbose)을 모아 마지막에 요약한다. 케이스당 `--timeout`(기본 10초)은 `threading.Thread` + `Event`로 감시하고, 초과 시 FAIL로 기록하되 **스레드는 데몬**이라 프로세스 종료를 막지 않는다.

---

## 11. Windows/Linux 호환성 설계

### 11.1 줄바꿈

| 지점 | 계약 |
|---|---|
| SSE 구분자 | `\n\n`, `\r\n\r\n`, `\r\r`, 혼합 모두 처리. CR이 청크 끝이면 다음 바이트를 기다린다 |
| 파일 쓰기 | `partial.json`·`result.txt`는 `wb` 바이트. `events.jsonl`·`text.part`는 `encoding="utf-8", newline="\n"` |
| 파일 읽기 | `partial.json`은 `rb` → `json.loads(bytes)` (UTF-8 자동). `events.jsonl`은 `encoding="utf-8", newline=""` |
| 체크아웃 | `.gitattributes` `* text=auto eol=lf`(도구 사본은 최소 규칙) |
| CLI 텍스트 출력 | `print()`는 `os.linesep`을 쓰지 않는다(Python은 `\n`을 쓰고 Windows 콘솔이 변환). 파이프에서는 `\n` 유지 |

### 11.2 `os.replace`와 파일 잠금

- Windows: 대상이 다른 프로세스에 열려 있으면 `PermissionError`(WinError 5/32). 6회 지수 백오프 재시도 후 **`StoreError(SG-S002)`**(C-2).
- POSIX: 같은 파일 시스템이면 원자적. 다른 파일 시스템이면 `OSError(EXDEV)` — tmp를 반드시 같은 디렉터리에 만든다.
- **대상 삭제 후 rename 금지.** 원자성 상실.
- `os.chmod`는 Windows에서 제한적이므로 `try/except OSError`로 감싼다.
- `SIGKILL`/프로세스 강제 종료는 `finally`를 실행하지 않으므로 `.tmp-*`가 남을 수 있다. `ensure_run`이 stale tmp를 정리한다(§8.5, M-13).

### 11.3 UTF-8 파이프

- 모든 CLI 진입점(`cli.main`, `selftest` 직접 실행, `doctor` 직접 실행)에서 `configure_stdio()`.
- 라이브러리 함수는 `print`하지 않는다.
- 파일 경로에 한글·공백이 있어도 `pathlib.Path`/`os.fspath`로 처리. `subprocess`에 경로를 넘길 때 `list` 인자 사용(셸 문자열 조합 금지).

### 11.4 소켓 강제 종료

| 동작 | POSIX | Windows |
|---|---|---|
| `sock.shutdown(SHUT_RDWR)` | 시도, `OSError` 무시 | 시도, `OSError(10057/10038)` 무시 |
| `resp.close()` | 안전 | 안전 |
| `conn.close()` | 안전 | 안전 |
| 다른 스레드에서 close | 가능하지만 경쟁 | **하지 않는다** |

- 읽기 스레드가 poll(`poll_interval`) 사이에 스스로 닫는다. 별도 종료 스레드를 두지 않는다.
- `finally`에서 `close()`가 두 번 불려도 안전하도록 `_closed` 플래그를 둔다.

### 11.5 시그널

- `signal.signal`은 메인 스레드에서만. CLI는 메인 스레드에서 돈다.
- 첫 `SIGINT`/`SIGTERM`: `token.cancel()` 후 **`raise KeyboardInterrupt`**(§6.2). 핸들러가 예외를 던지면 PEP 475의 자동 재시도가 일어나지 않는다.
- 두 번째 `SIGINT`: `os._exit(130)`. **`SIG_DFL` 복원 + `raise_signal`은 쓰지 않는다**(L-3: 복원 시점 경쟁과 테스트 불안정).
- Windows에서 `SIGTERM` 핸들러는 제한적이므로 `try/except (ValueError, OSError)`.

### 11.6 시간

- 구간 측정은 `time.monotonic()`만. `time.time()`은 `created_at`/`updated_at`의 UTC 표기에만.
- UTC 표기: `datetime.fromtimestamp(clock(), timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")`.
- 테스트의 시간 단언은 넉넉하게(취소 ≤ 1.5초, 데드라인 0.25~1.5초). Windows 타이머 해상도(~15.6ms)를 고려.

### 11.7 테스트의 플랫폼 중립

- `/tmp` 하드코딩 금지 → `tempfile.TemporaryDirectory()`.
- `localhost` 금지 → `127.0.0.1`(Windows에서 `::1`로 해석될 수 있음).
- POSIX 권한 테스트는 `os.name == "posix"`에서만. Windows는 `unittest.skipUnless` + 사유.
- `resource`, `fcntl`, `termios`, `pwd`, `os.fork` import 금지(정적 테스트로 확인).
- 서브프로세스 테스트는 `sys.executable`, `cwd`=도구 루트, `env`에 `PYTHONPATH`.
- 프로세스 강제 종료 테스트는 `os.name == "posix"`면 `SIGKILL`, 아니면 `proc.kill()`(L-18).

---

## 12. 오류 코드 · 종료 코드 카탈로그

### 12.1 전체 코드

| 코드 | 예외 | exit | 의미 | 발생 지점 |
|---|---|---:|---|---|
| `SG-U001` | UsageError | 1 | 잘못된 URL/인자 | `cli`, `_split_url` |
| `SG-U002` | UsageError | 1 | 헤더에 CR/LF | `cli._build_request` |
| `SG-U003` | UsageError | 1 | 허용되지 않는 옵션 조합 | `cli` |
| `SG-U004` | UsageError | 1 | 0 이하/비유한 deadline·timeout | `cli`, `Deadline` |
| `SG-U005` | UsageError | 1 | 입력 파일 없음 | `cli` |
| `SG-U006` | UsageError | 1 | 잘못된 `run_id`(경로 탈출·예약 이름) | `PartialStore.run_dir` |
| `SG-T001` | TransportError | 2 | 연결 실패 | `_open` |
| `SG-T002` | TransportError | 2 | TLS 오류 | `_open` |
| `SG-T003` | TransportError | 2 | HTTP 4xx/5xx | `_open` |
| `SG-T004` | TransportError | 2 | 지원하지 않는 Content-Encoding | `_open` |
| `SG-T005` | TransportError | 2 | read/header timeout | `_RawReader`, `_get_response` |
| `SG-T006` | TransportError | 2 | 연결 끊김/불완전 본문/꼬리 있는 EOF | `_RawReader`, `fetch` |
| `SG-T007` | TransportError | 2 | 리다이렉트 오류/루프/비-http 대상 | `_open` |
| `SG-T008` | TransportError | 2 | gzip/deflate 잘림·판정 불가 | `_ZlibReader` |
| `SG-T009` | TransportError | 2 | `max_total_bytes` 초과(와이어) | `fetch` |
| `SG-T011` | TransportError | 2 | `--require-done`인데 `[DONE]` 없음 | `fetch` |
| `SG-P001` | EventTooLargeError | 3 | 이벤트/꼬리 상한 초과 | `SSEParser` |
| `SG-P002` | LineTooLongError | 3 | 줄 상한 초과(예약) | `SSEParser` |
| `SG-P004` | DecodeError | 3 | UTF-8 오류 | `SSEParser.close_error` |
| `SG-P005` | TooManyEventsError | 3 | `max_events` 초과 | `SSEParser` |
| `SG-P006` | ProtocolError | 3 | `--require-sse` 위반 | `_open` |
| `SG-P007` | ProtocolError | 3 | 압축 팽창 상한(gzip 폭탄) | `_ZlibReader` |
| `SG-C001` | CancelError | 4 | 토큰 취소 | `CancelToken.check` |
| `SG-C002` | CancelError | 4 | SIGINT | `fetch` |
| `SG-D001` | DeadlineExceeded | 5 | 전체 데드라인 | `Deadline.check` |
| `SG-J001` | PartialJSONError | 6 | `--strict` 미완성 | `partial-json` |
| `SG-J002` | PartialJSONError | 6 | 완전한 JSON 아님 | `loads_strict` |
| `SG-J003` | PartialJSONError | 6 | 꼬리 버퍼 상한 | `PartialJSONParser` |
| `SG-J004` | PartialJSONError | 6 | `--text-path`가 모든 이벤트에서 빗나감 | `cli._cmd_fetch` |
| `SG-S001` | StoreError | 7 | 저장 디렉터리/파일 쓰기 실패 | `PartialStore` |
| `SG-S002` | StoreError | 7 | `os.replace` 재시도 소진 | `atomic_write` |
| `SG-S003` | ResumeMismatchError | 7 | 재개 fingerprint 불일치 | `--resume` |
| `SG-S004` | StoreError | 7 | 부분 파일 손상 — `partial.json` 파싱 실패 또는 **커밋된 접두**의 해시 불일치 | `load_meta`/`resume_text` |
| `SG-S005` | NotFoundError | 10 | `run_id` 없음 | `load_meta` |
| `SG-X001` | InternalError | 9 | 예상 못 한 예외 | `cli.main`, `fetch` |

> `SG-T010`, `SG-P003`, `SG-S006`은 **예약**(사용하지 않음). 코드 표에 빈칸을 만들지 않기 위해 적어 둔다.

### 12.2 규칙

- 코드는 **바뀌지 않는다**. 의미가 바뀌면 새 코드를 만든다.
- 예외의 `code`는 클래스 기본값을 쓰되, 세부 코드가 필요하면 `__init__(code=...)`로 덮는다(M-17). `to_dict()`는 인스턴스 값을 쓴다.
- **`detail`·`message`·`hint`·`warnings`에는 비밀을 넣지 않는다.** `Authorization` 헤더, 쿠키, API 키는 절대 넣지 않고, URL은 `mask_url()`을 거친다.
- `mask_url(url)` 규칙: `userinfo` 제거, 쿼리의 각 값은 `***`, 조각(`#...`)은 버린다. 키 이름은 남긴다(디버깅에 필요). userinfo가 있으면 `user:***@`로 남긴다.
- **`warnings`도 마스킹 대상이다**(M-16). 리다이렉트·`--insecure`·재개 경고에 원본 URL을 넣지 않는다.
- **재개 힌트**(`note:`·`resume:`)는 `mask_url()`을 거친 URL + `--resume <id>` + "같은 `-X`/`-H`/`--data-file`/`--text-path`를 다시 지정" 문구로 만든다. 마스킹된 URL을 그대로 실행해 `?key=***`를 보내는 일이 없도록, 힌트는 **복사해 실행하는 명령이 아니라 안내**임을 명시한다.
- 4xx 본문 스니펫은 `_mask_secrets()`(Bearer 토큰·`sk-…`·쿼리 값·userinfo)를 거친 뒤 `detail["body"]`에 넣는다.
- `message`는 한 줄, 200자 이내. 힌트는 `hint`로 분리.
- `fingerprint`는 단방향 해시만 저장하고, 원본 URL·본문은 저장하지 않는다(§8.9).

---

## 13. 테스트·검증 계획

### 13.1 실행 명령 (루트 CI와 동일)

```bash
cd stream-guard
PYTHONPATH=. python -m unittest discover -s tests -v
PYTHONPATH=. python -m stream_guard selftest --verbose
PYTHONPATH=. python -m stream_guard doctor
python -m compileall -q stream_guard tests
```

- 루트 `ci.yml`의 `working-directory: stream-guard` + `PYTHONPATH: .`와 **같은 명령**이다. 로컬에서 이 4줄이 통과하면 CI도 통과한다(부록 A).
- 테스트는 **표준 라이브러리 `unittest`만** 쓴다. `pytest` 없음.
- 네트워크는 **127.0.0.1만**. 외부 DNS·인터넷을 쓰는 테스트는 하나도 없다.
- 각 테스트는 자기 `TemporaryDirectory`를 만들고 지운다.
- 전체 테스트 목표 시간: Linux < 90초, Windows < 180초(체크포인트·torn-write가 늘어난 만큼 v1.0보다 여유).

### 13.2 테스트 파일별 목록 (총 278개)

> 개수는 이 표의 행 수와 **정확히 일치**한다(DoD가 이 수를 게이트로 쓴다). 새 테스트를 넣으면 이 수와 §14 P8·§15.1을 함께 고친다.

#### `tests/test_models.py` (16)

| 테스트 | 확인 |
|---|---|
| `test_mask_url_userinfo` | `https://u:p@h/x` → `https://u:***@h/x` |
| `test_mask_url_query_values` | `?key=abc&q=1` → `?key=***&q=***` |
| `test_mask_url_repeated_keys` | `?a=1&a=2` → `?a=***&a=***` |
| `test_mask_url_fragment_dropped` | `#frag` 제거 |
| `test_mask_url_korean_path` | 한글 경로는 그대로(인코딩 없이) |
| `test_mask_url_without_query` | 쿼리 없으면 경로·호스트 유지 |
| `test_mask_url_idempotent` | 두 번 적용해도 같다 |
| `test_fingerprint_stable` | 같은 요청 → 같은 지문 |
| `test_fingerprint_ignores_headers` | 헤더만 바뀌면 같은 지문 |
| `test_fingerprint_body_change` | 본문이 바뀌면 다른 지문 |
| `test_fingerprint_has_no_url_text` | 지문 문자열에 호스트·쿼리가 없다 |
| `test_sse_event_to_dict_keys` | 키 집합 고정 |
| `test_stream_result_to_dict_keys` | §9.6 키 집합(→ `skipped` 포함) |
| `test_to_dict_ok_default` | `ok = complete and error is None` |
| `test_to_dict_ok_override` | `ok=False` 전달 |
| `test_stream_result_elapsed_rounded` | 소수 3자리 |

#### `tests/test_sse_parser.py` (62)

| 테스트 | 확인 |
|---|---|
| `test_e1_lf` ~ `test_e24_tail` | §4.7 E1~E24를 한 케이스씩 |
| `test_e22b_two_lines_no_blank` | E22b |
| `test_e25_bom_three_way_split` | E25 (T-1) |
| `test_every_single_split_point` | E1·E7·E13·E17·E20의 모든 바이트 경계에서 두 조각 → 동일 |
| `test_one_byte_feed` | E20을 1바이트씩 |
| `test_random_splits_seeded` | `random.Random(20261206)` 200회 분할 |
| `test_cr_at_chunk_end_waits` | `data: a\r` + `\n\r\n` → 이벤트 1 |
| `test_two_cr_at_chunk_end` | `data: a\r\r` 분할 → 이벤트 1 |
| `test_bom_split` | BOM 3바이트 1+1+1 |
| `test_multiple_events_one_chunk` | 3이벤트, index 0·1·2 |
| `test_event_index_across_feeds` | index 누적 |
| `test_event_index_start_index` | `start_index=5` → 첫 이벤트 index 5 |
| `test_bytes_offset` | BOM 제외 재인코딩 바이트(L-1) |
| `test_comments_not_dispatched` | 주석만 → 0 |
| `test_comment_with_data` | 주석+`data` → 1, comments 기록 |
| `test_unknown_field_ignored` | `foo: bar` 무시 |
| `test_id_nul_ignored` | `id: a\x00b` → None |
| `test_id_empty_resets` | `id: 7`, `id:` → `""` |
| `test_retry_ascii_only` | 전각 숫자 → None |
| `test_done_stops_events` | `[DONE]` 뒤 이벤트 없음 |
| `test_feed_after_close_is_noop` | close 후 feed → `[]` |
| `test_close_idempotent` | 두 번 close |
| `test_close_after_done_no_decode_error` | `[DONE]` 뒤 잘린 UTF-8 → `close_error is None` |
| `test_max_events` | 3개 상한에서 4번째 → `SG-P005` |
| `test_max_events_across_reconnect` | 이벤트 3개 상한 + 재연결 → 두 번째 연결 전에 `SG-P005`(파서의 `max_events=0`은 무제한이므로 `fetch`가 먼저 막는다, L-11) |
| `test_oversize_exact_boundary` | 2 MiB 통과, +1 실패 |
| `test_oversize_memory_bound` | `pending_bytes <= 2 MiB + 64 KiB`, tracemalloc < 12 MiB |
| `test_pending_event_exposed` | 꼬리 상태의 `pending_event.data` |
| `test_pending_tail_after_close` | `data: a\n` close → `"data: a"` |
| `test_parser_reset` | reset 후 index 0 |
| `test_strict_utf8_error` | E21의 `close_error` |
| `test_lenient_utf8` | `strict_utf8=False` → `\ufffd`, `decode_errors` |
| `test_empty_feed` | `feed(b"")` → `[]` |
| `test_iter_sse_events_early_break` | 소비자 break → 예외 없음 |
| `test_iter_sse_events_close_error` | 남은 이벤트 후 `DecodeError` |
| `test_parse_sse_bytes` | 편의 함수 일치 |
| `test_event_to_dict_keys` | 키 집합·순서 |
| `test_dispatch_requires_data_line` | `event: x`만 → 0 |
| `test_sse_tail_kind` | §4.8 표(`none`/`incomplete`/`invalid`, 공백 접두) |

#### `tests/test_sse_unicode.py` (10)

| 테스트 | 확인 |
|---|---|
| `test_korean_3byte_cut_at_every_position` | `"한글"` 6바이트 모든 절단 |
| `test_emoji_4byte_cut` | 😀 4바이트 모든 절단 |
| `test_combining_sequence` | `e` + U+0301 분할 |
| `test_surrogate_pair_not_split` | 이모지로 대체 검증 |
| `test_invalid_continuation` | `b"\xed\x95\x00"` → strict 오류 |
| `test_overlong_encoding` | `b"\xc0\xaf"` → strict 오류 |
| `test_truncated_at_event_boundary` | 문자 중간 EOF → `SG-P004`, 앞 이벤트 보존 |
| `test_mixed_ascii_korean` | 1바이트 feed |
| `test_decoded_byte_count` | 리더가 센 값과 일치 |
| `test_no_replacement_char` | 정상 입력에 `\ufffd` 없음 |

#### `tests/test_cancel_deadline.py` (12)

| 테스트 | 확인 |
|---|---|
| `test_cancel_first_wins` | 두 번 cancel → 첫 사유 |
| `test_cancel_idempotent` | 반환값 True/False |
| `test_check_raises` | `SG-C001` |
| `test_wait_returns_on_cancel` | 0.05초 후 cancel → ≤0.5초 True |
| `test_wait_timeout` | 취소 없음 → False |
| `test_deadline_none` | `remaining is None`, `expired False` |
| `test_deadline_expires` | 0.05초 후 expired |
| `test_deadline_negative_usage` | `Deadline(-1)` → `SG-U004` |
| `test_timeout_for_clamps` | 남은 0.02, per_op 5 → ≈0.02 |
| `test_timeout_for_raises_when_expired` | `SG-D001` |
| `test_deadline_monotonic_clock` | 가짜 clock 결정적 |
| `test_remaining_never_negative` | 만료 후 0.0 |

#### `tests/test_client_http.py` (35)

| 테스트 | 확인 |
|---|---|
| `test_get_stream` | 3이벤트 + `[DONE]`, done |
| `test_post_with_body` | 본문·`Content-Length` |
| `test_custom_headers` | 헤더 전달 |
| `test_host_header_ignored` | `Host` 무시 |
| `test_status_404` | `SG-T003`, 스니펫 |
| `test_4xx_body_masked` | Bearer·쿼리 값 마스킹(S-8) |
| `test_redirect_303_to_get` | GET 재요청 |
| `test_redirect_307_keeps_post` | POST·본문 유지 |
| `test_redirect_loop` | 5회 후 `SG-T007` |
| `test_no_location` | `SG-T007` |
| `test_redirect_port_change_drops_auth` | `:443→:8443`에서 `Authorization` 제거(L-9) |
| `test_redirect_non_http_scheme` | `file://` → `SG-T007`(L-10) |
| `test_header_timeout` | 2초 지연, `header_timeout=0.3` → `SG-T005` |
| `test_read_timeout` | `read_timeout=0.3` → `SG-T005` |
| `test_deadline_during_body` | 0.4초 → `SG-D001`, ≤1.5초 |
| `test_deadline_during_headers` | 헤더 2초, deadline 0.4 → `SG-D001` |
| `test_deadline_during_connect` | 잠자는 factory + deadline 0.3 → `SG-D001` ≤1.0초(M-3) |
| `test_deadline_clamps_connect_timeout` | factory가 받은 timeout ≤ 남은 deadline |
| `test_cancel_before_open` | factory 호출 0회 |
| `test_cancel_during_body` | 0.3초 후 취소 → `SG-C001` ≤1.5초 |
| `test_cancel_closes_socket` | 서버가 ≤2초에 끊김 감지 |
| `test_abrupt_close_mid_event` | `SG-T006`, 앞 이벤트·tail 보존 |
| `test_clean_eof_without_done` | `[DONE]` 없음 → done, complete(C-1) |
| `test_require_done` | `SG-T011` |
| `test_204_no_content` | 이벤트 0, complete, exit 0(C-1) |
| `test_204_not_read` | `read1` 호출 0회 |
| `test_content_type_warning` | `application/json` → warning |
| `test_require_sse` | `SG-P006` |
| `test_max_total_bytes` | `SG-T009` |
| `test_header_cancel_poll_not_cancelled` | poll timeout → `SG-T005` |
| `test_on_event_exception_propagates_after_save` | 부분 파일 + `ValueError`(M-1) |
| `test_on_event_keyboard_interrupt_propagates` | `KeyboardInterrupt` 재전파 |
| `test_callback_error_does_not_become_internal` | `SG-X001` 아님 |
| `test_require_run_id_without_store` | `SG-U003`(L-12) |
| `test_insecure_warning_masked` | 경고에 원본 쿼리 없음 |

#### `tests/test_client_gzip.py` (12)

| 테스트 | 확인 |
|---|---|
| `test_gzip_whole` | 한 번에 압축 |
| `test_gzip_split_header` | 헤더 중간 절단 |
| `test_gzip_multimember` | 멤버 연결 |
| `test_gzip_truncated` | `SG-T008`, 앞 이벤트 보존 |
| `test_gzip_with_chunked` | chunked + gzip |
| `test_deflate_zlib` | zlib 래퍼 |
| `test_deflate_raw` | raw deflate(M-5) |
| `test_deflate_both_fail_sg_t008` | 판정 불가 → `SG-T008` |
| `test_brotli_rejected` | `SG-T004`, hint |
| `test_gzip_bomb_limit` | `max_decoded_bytes=1 MiB` → `SG-P007`, 반환 조각 ≤ 64 KiB |
| `test_gzip_bomb_peak_memory` | tracemalloc 피크 < `limit + 4 MiB`(M-4) |
| `test_no_gzip_identity` | `Accept-Encoding: identity` |

#### `tests/test_client_reconnect.py` (11)

| 테스트 | 확인 |
|---|---|
| `test_reconnect_resumes` | 2+2 이벤트 → 총 4 |
| `test_reconnect_sends_header` | `Last-Event-ID` |
| `test_reconnect_limit` | `max_reconnects=1`, 2번 끊김 → `SG-T006` |
| `test_reconnect_dedupe` | 같은 id 재전송 → 중복 없음 |
| `test_reconnect_without_id` | id 없으면 경고 |
| `test_reconnect_backoff` | 가짜 sleeper 지연 수열 |
| `test_reconnect_cancel` | 대기 중 취소 → `SG-C001` |
| `test_reconnect_deadline` | 대기 중 데드라인 → `SG-D001` |
| `test_reconnect_index_continues` | 2번째 연결 이벤트 index가 이어짐(M-8) |
| `test_reconnect_respects_max_events` | 누적 상한(L-11) |
| `test_iter_events_matches_fetch` | 같은 스크립트(정상·재연결+중복·꼬리 EOF·204)로 `iter_events`와 `fetch`의 이벤트·index·종단 판정이 동일(M-21) |

#### `tests/test_partial_json.py` (33)

| 테스트 | 확인 |
|---|---|
| `test_j1` ~ `test_j17` | §7.4 J1~J17(`finish()` 이후 값) |
| `test_feed_split_every_position` | J3·J4·J8·J9·J11·J12·J16 모든 분할 → 동일 |
| `test_one_char_feed` | 한 글자씩 |
| `test_offsets_absolute` | `start`/`end` 전체 원문 기준 |
| `test_buffer_compaction` | 100 KiB 후 오프셋 유지 |
| `test_max_buffer` | `SG-J003` |
| `test_number_not_split` | `123`+`456` → 123456 한 조각 |
| `test_number_tail_not_truncated` | `1e` → 조각 아님, tail(M-6) |
| `test_deep_nesting` | 200단 중첩 → `feed`·`finish` 모두 예외 없이 invalid |
| `test_is_complete_json` | 참/거짓 표 |
| `test_loads_strict` | `SG-J002` |
| `test_control_char_in_string` | invalid |
| `test_dangling_backslash` | J6 |
| `test_trailing_comma` | `[1,2,]` → incomplete, repaired |
| `test_unicode_preview` | 한글 미완성 복구 |
| `test_finish_idempotent` | 두 번 finish → 같은 결과 |
| `test_reset` | offset 0 |

#### `tests/test_store.py` (27)

| 테스트 | 확인 |
|---|---|
| `test_s1_roundtrip` | S1, `schema=2`, 4파일 |
| `test_s2_torn_write` | 자식 50회 저장 중 강제 종료 → `partial.json` 항상 유효, **`text.part[:text_bytes]`의 해시가 `text_sha256`과 일치**, 초과분은 ≤1체크포인트·UTF-8 유효(M-19) |
| `test_s3_replace_retry` | `PermissionError` 2회 후 성공 |
| `test_s4_replace_exhausted` | `SG-S002`, tmp 없음 |
| `test_s5_not_found` | `SG-S005` |
| `test_s6_corrupt` | `SG-S004` |
| `test_s7_text_cap` | `text_truncated`, 경고 |
| `test_s8_resume_mismatch` | `SG-S003`(본문 변경 포함) |
| `test_s9_path_traversal` | `SG-U006`, 예약 이름 포함 |
| `test_s10_events_jsonl` | 1000줄, index 0..999, 마지막 개행 |
| `test_events_omitted_too_large` | `omitted:true` |
| `test_events_start_index` | `start_index=100` → 100.. |
| `test_events_jsonl_text_reconstruct` | `events.jsonl`의 data를 이어 붙이면 `partial.json`의 `text_chars`·`text_sha256`과 일치(M-9) |
| `test_resume_index_continues` | S11, 재개 후 중복 없음 |
| `test_text_part_hash_mismatch` | 커밋 접두 변조 → S12, `SG-S004` |
| `test_resume_after_uncommitted_tail` | `text.part`가 `text_bytes`보다 앞서도 재개 성공(꼬리 채택·경고, 다음 체크포인트에서 커밋) — M-19 |
| `test_resume_detects_real_corruption` | 커밋 접두의 중간 바이트 변조는 여전히 `SG-S004`(미탐 0) — M-19 |
| `test_stale_tmp_cleanup` | S13 |
| `test_checkpoint_cost_is_linear` | 5,000이벤트 총 쓰기 ≤ 스트림 크기×2(M-9) |
| `test_update_meta_preserves_created_at` | `created_at`·`attempts`·`resume_offsets` 유지(M-18) |
| `test_atomic_write_dir_fsync_posix` | POSIX dir fsync |
| `test_umask_permissions_posix` | 0600/0700 |
| `test_emergency_path_permissions_posix` | 0600(M-12) |
| `test_emergency_path_no_tmpdir` | `TMPDIR` 미설정에서도 성공 |
| `test_list_runs` | 3개 정렬 |
| `test_utf8_text` | 한글·이모지 왕복 |
| `test_concurrent_saves_same_run` | 마지막 저장이 이김, 파일 유효 |

#### `tests/test_cli.py` (36)

| 테스트 | 확인 |
|---|---|
| `test_fetch_text` | stdout 데이터만, 요약 stderr |
| `test_fetch_events_ndjson` | `--events` **단독**으로 stdout이 정확히 이벤트 수만큼의 NDJSON 줄(`to_dict()` 키), 사이에 텍스트 없음(M-20) |
| `test_fetch_events_rejects_text` | `--events --text` → `SG-U003`(M-20) |
| `test_fetch_json_schema` | §9.6, exit 0 |
| `test_fetch_json_no_text` | `--json --no-text` → JSON 1개(M-11) |
| `test_fetch_json_requires_out` | `--json` + 기본 `--text` → `SG-U003` |
| `test_global_option_before_subcommand` | `["--json","fetch",...]` → JSON(C-4) |
| `test_global_option_after_subcommand` | 뒤에 와도 JSON |
| `test_global_state_dir_before_subcommand` | `--state-dir` 앞 배치 적용 |
| `test_fetch_out_atomic` | 파일 존재, tmp 없음 |
| `test_fetch_out_tmp_naming` | `.<name>.sg-tmp`(T-9) |
| `test_fetch_text_path` | `choices.0.delta.content` |
| `test_fetch_text_path_missing` | 일부 미스 → 경고 + exit 0 |
| `test_text_path_partial_skip` | `skipped` 카운트 |
| `test_text_path_all_missing_exit6` | `SG-J004`(M-10) |
| `test_fetch_deadline_exit5` | 무한 → exit 5, partial |
| `test_fetch_cancel_exit4` | SIGINT 서브프로세스(POSIX) → exit 4 |
| `test_sigint_during_headers` | 헤더 2초 지연 + SIGINT → ≤1.0초 exit 4(M-2) |
| `test_fetch_allow_partial` | exit 0 + complete false |
| `test_allow_partial_does_not_mask_store_error` | 저장 실패는 7 |
| `test_fetch_no_save_partial` | `partial_path` null |
| `test_run_id_without_save` | `SG-U003`(L-12) |
| `test_deadline_zero_usage` | `--deadline 0` → `SG-U004`(M-3) |
| `test_resume_appends` | 1차 중단 → 재개 → 이어짐 |
| `test_resume_mismatch` | `SG-S003` exit 7 |
| `test_resume_not_found` | `SG-S005` exit 10 |
| `test_resume_run_id_conflict` | `SG-U003` |
| `test_parse_stdin` | 바이트 파이프 |
| `test_parse_show_tail` | stderr tail |
| `test_parse_large_file_streaming` | 64 KiB 루프(L-16a) |
| `test_partial_json_strict` | exit 6 |
| `test_partial_json_json` | 스키마 |
| `test_utf8_stdout_cp1252` | cp1252에서 한글 요약 무크래시 |
| `test_broken_pipe` | 130/무크래시 |
| `test_usage_error` | URL 없음 → exit 1 |
| `test_version_exits_zero` | `--version` → `SystemExit(0)`(L-16c) |

#### `tests/test_doctor_selftest.py` (8)

| 테스트 | 확인 |
|---|---|
| `test_doctor_all_pass` | exit 0 |
| `test_doctor_json` | 스키마 |
| `test_doctor_fail_when_state_unwritable` | mock → exit 8 |
| `test_selftest_all_pass` | exit 0, 28케이스 |
| `test_selftest_filter` | `--filter client` |
| `test_selftest_json` | 스키마 |
| `test_selftest_case_timeout` | 잠드는 케이스 → FAIL, 전체 종료 |
| `test_selftest_no_network` | 127.0.0.1만 |

#### `tests/test_portability.py` (9)

| 테스트 | 확인 |
|---|---|
| `test_no_posix_only_imports` | `fcntl`/`resource`/`termios`/`pwd`/`os.fork` 없음 |
| `test_no_tmp_hardcoded` | `/tmp` 없음 |
| `test_no_tmpdir_literal` | `$TMPDIR`/`os.environ["TMPDIR"]` 없음(M-12) |
| `test_no_localhost_name` | `"localhost"` 없음 |
| `test_newline_argument` | `events.jsonl`·`text.part` open에 `newline="\n"` |
| `test_pathlib_usage` | 경로 결합 |
| `test_utf8_stdio_called` | `cli.main` 첫 줄 |
| `test_no_print_in_library` | `sse/client/store/partialjson`에 `print(` 없음 |
| `test_time_monotonic_for_durations` | `time.time()`은 `created_at`만 |

#### `tests/test_static.py` (7)

| 테스트 | 확인 |
|---|---|
| `test_no_third_party_imports` | import AST 화이트리스트 |
| `test_no_eval_exec` | `eval`/`exec`/`compile` 없음 |
| `test_no_assert_in_package` | `assert` 문 없음 |
| `test_no_bare_except` | `except:` 없음 |
| `test_no_client_partialjson_import` | L-15 간선 없음 |
| `test_version_matches_pyproject` | `__version__` == pyproject |
| `test_readme_has_exit_codes` | README에 종료 코드 표 |

### 13.3 적대적 테스트 — 반드시 통과해야 하는 7개 하드 게이트

이 7개는 **구현 완료의 하드 게이트**다. 하나라도 실패하면 P8로 넘어가지 않는다.

#### A. 바이트 단위 임의 분할 불변성

```python
def test_every_single_split_point(self):
    streams = [E1, E7, E13, E17, E20, E25]     # §4.7 (E25: BOM 1+1+1)
    for raw in streams:
        base = parse_sse_bytes(raw)
        for cut in range(len(raw) + 1):
            p = SSEParser()
            got = p.feed(raw[:cut]) + p.feed(raw[cut:]) + p.close()
            self.assertEqual([e.to_dict() for e in got],
                             [e.to_dict() for e in base])
```

추가로 `random.Random(20261206)`으로 200회, 각 스트림을 1~5조각으로 무작위 분할. **한글 3바이트 중간 절단**이 모든 위치에서 포함된다(E20).

#### B. 2 MiB 버퍼 방어

- 빈 줄 없이 3 MiB를 64 KiB씩 feed → `EventTooLargeError`.
- 예외 시점의 `parser.pending_bytes <= 2 MiB + 64 KiB`.
- `tracemalloc` 피크 < 12 MiB.
- 예외 뒤 `parser.pending_tail`이 비어 있지 않고, 마지막 100자가 원문과 일치(데이터 보존).

#### C. 취소 시 `finally` 소켓 close

- mock 서버는 무한 heartbeat(`repeat_last=True`)를 쓰다가 클라이언트가 끊기면 `client_gone`을 세팅한다.
- 0.3초 후 `token.cancel()`.
- `fetch`가 ≤1.5초에 반환, `stop_reason=cancelled`.
- 서버의 `client_gone`이 ≤2초에 True.
- `resp.close()`/`conn.close()`가 각각 **정확히 1회** 호출됨(mock 래퍼로 카운트).
- 부분 파일이 존재하고 `last_event_id`가 마지막 이벤트와 일치.

#### D. 부분 JSON: 불완전 괄호 vs 완료 (`finish()` 기준)

| 입력 | `complete`(`is_complete_json`) | `tail_kind` | `preview` |
|---|---|---|---|
| `{"a":1}` | True | none | None |
| `{"a":1` | False | incomplete | `{"a": 1}` |
| `{"a":` | False | **invalid** | None (`{"a":}`는 유효 JSON이 아니다) |
| `{"a":1}{` | False | incomplete | `{}` |
| `{"a":1} x` | False | invalid | None |
| `12345` | True | none | None (조각 1) |
| `123`+`456` | True | none | None (조각 1, 값 `123456`) |
| `1e` | False | incomplete | `1.0`, repaired |

> `{"a":`는 `_repair`가 `{"a":}`를 만들고 `json.loads`가 실패 → **invalid**. `1e`는 A안에서 `1`로 확정되지 않고 꼬리로 남는다(M-6).

#### E. 로컬 mock 서버 — 중단

- `abrupt` 모드: `data: {"i":1}\n\n` + `data: {"i":2` 보낸 뒤 소켓 닫기.
- 결과: 이벤트 1, `stop_reason=transport`, `error.code=SG-T006`, `tail`에 `data: {"i":2`, `partial_path` 존재.

#### F. 로컬 mock 서버 — 정상 종료·취소·gzip·chunked·재연결

| 모드 | 서버 동작 | 기대 |
|---|---|---|
| `clean-eof` | `data: a\n\n` + `data: b\n\n` 후 정상 종료(`[DONE]` 없음, `Connection: close`) | 이벤트 2, `stop_reason=done`, `complete=True`, exit 0 |
| `cancel` | 0.05초마다 `: ping\n\n`(`repeat_last`) | 취소 ≤1.5초, `SG-C001` |
| `gzip` | `gzip.compress(전체)`를 3조각으로 | 이벤트 동일 |
| `chunked` | `Transfer-Encoding: chunked`, 청크 경계를 UTF-8 중간에 | 이벤트 동일 |
| `reconnect` | 1번째 연결 2이벤트 후 닫기, 2번째는 `Last-Event-ID` 확인 후 3·4 | 총 4, `reconnects=1` |

#### G. 저장소 torn-write

- 자식 프로세스가 체크포인트(① `text.part` append + fsync → ② `update_meta` → ③ `save()` 원자 교체)를 50회 반복하며 텍스트를 늘린다.
- 부모가 무작위 시점에 `SIGKILL`(POSIX) / `TerminateProcess`(Windows).
- `partial.json`이 존재하면 `json.loads`가 **반드시 성공**한다.
- **해시 단언은 커밋 경계로 한다(M-19)**: `"sha256:" + sha256(text.part[:meta.text_bytes]).hexdigest() == meta.text_sha256`. **`text.part` 전체 해시를 비교하면 안 된다**(v1.1 G의 오류 — 실측: SIGKILL 40회 중 16~17회 불일치).
- 같은 검사에 두 가지를 더한다: ① `0 ≤ len(text.part) - meta.text_bytes ≤ 1체크포인트`(테스트는 append 1회 크기를 상한으로 준다) ② `text.part[:text_bytes]`가 strict UTF-8로 디코드되고 초과분도 `errors="replace"`로 손실 없이 디코드된다.
- 디렉터리의 파일 집합은 `{partial.json, events.jsonl, text.part, result.txt} ∪ {.tmp-*}` 중 하나다. **`.tmp-*`가 남아 있는 것은 실패가 아니다**(SIGKILL은 `finally`를 실행하지 않는다 — M-13).
- 이어서 `ensure_run(run_id)`를 부르면 stale `.tmp-*`가 0개가 된다(`test_stale_tmp_cleanup`).
- **재개가 성립해야 한다**: 같은 디렉터리에 `resume_text()` → `SG-S004`가 나지 않고 접두+꼬리가 돌아온다(`test_resume_after_uncommitted_tail`). 반대로 커밋 접두의 중간 바이트를 뒤집으면 `SG-S004`다(`test_resume_detects_real_corruption`).
- 실측(부록 E.2, `scratch/streamguard_v12_check/commit_probe.py`): 위 커밋 경계 단언은 SIGKILL 40회(append 45 B·4 KiB 각 20회)에서 **40/40 성립**, 같은 회차를 v1.1 규칙(전체 해시)로 채점하면 **17/40 불일치**(회차마다 16~17회).

### 13.4 테스트 픽스처 서버 (`tests/support.py`)

```python
class MockSSEServer:
    """127.0.0.1의 임시 포트에서 도는 실제 HTTP 서버."""
    def __init__(self, handler: Callable[[Request], Response]) -> None: ...
    def __enter__(self) -> "MockSSEServer": ...     # start + ready 대기
    def __exit__(self, *exc) -> None: ...           # shutdown + join
    @property
    def base_url(self) -> str: ...                  # http://127.0.0.1:<port>
    @property
    def requests(self) -> list[Request]: ...
    @property
    def client_gone(self) -> threading.Event: ...

@dataclass(frozen=True)
class Request:
    method: str
    path: str
    headers: dict[str, str]
    body: bytes

@dataclass(frozen=True)
class Response:
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)
    chunks: Iterable[bytes] | Callable[[], Iterator[bytes]] = ()
    repeat_last: bool = False        # True면 마지막 청크를 무한 반복(heartbeat)
    delay_before_headers: float = 0.0
    delay_between_chunks: float = 0.0
    close_after_chunks: bool = True  # False면 연결 유지(취소 테스트)
    send_bytes: Callable[[], Iterator[bytes]] | None = None   # chunks보다 우선
```

구현 규칙:
- `ThreadingHTTPServer(("127.0.0.1", 0), Handler)`, `daemon_threads=True`, `allow_reuse_address=True`.
- 핸들러는 `HTTP/1.1`, `Connection: close`(기본). chunked는 직접 `%x\r\n...\r\n`을 쓴다.
- `chunks`가 이터레이터/제너레이터면 **끝까지 소비**한다. `repeat_last=True`면 마지막 청크를 `close_after_chunks=False`와 함께 무한 반복한다(무한 heartbeat). `send_bytes`가 있으면 그것만 쓴다.
- `wfile.write` + `flush` 후 `delay_between_chunks`만큼 잔다. 클라이언트가 끊기면 `BrokenPipeError`/`ConnectionResetError`를 잡아 `client_gone.set()`.
- `server.shutdown()`은 별도 스레드에서(자기 스레드에서 부르면 교착).
- 모든 서버는 `with` 블록을 벗어날 때 반드시 join.
- **핸들러 커스텀 없이** 위 필드만으로 §13.3 C·F의 모든 모드를 표현할 수 있어야 한다(M-14).

### 13.5 수동 검증 (구현 후 사람이 한 번)

```bash
# 1) 실제 공개 SSE 엔드포인트가 없으므로, 로컬에서 만든 캡처로
python -m stream_guard parse --file tests/fixtures/captured.sse --stats --show-tail

# 2) 100MB 스트림 메모리·총 쓰기량
python - <<'PY'
# 100 MiB의 작은 이벤트를 생성해 파서에 흘리며 tracemalloc 피크와
# PartialStore가 쓴 총 바이트를 출력(체크포인트 선형성 확인)
PY

# 3) Windows PowerShell에서 한글 요약
$env:PYTHONIOENCODING="cp1252"; stream-guard doctor
```

---

## 14. 구현 순서 (P1~P8)

각 단계는 **커밋 1개**다. 앞 단계의 테스트가 모두 통과해야 다음으로 간다. Sonnet은 단계를 건너뛰지 않는다.

### P1 — 골격 (파일 14개, ~420줄)

만들 것:
- `pyproject.toml`, `.gitignore`, `.gitattributes`, `bin/stream-guard`, `bin/stream-guard.cmd`
- `stream_guard/__init__.py`(`__version__ = "0.1.0"`), `__main__.py`
- `models.py`(전체 dataclass/Enum, `mask_url`, `to_dict` 스텁)
- `errors.py`(전체 예외 + `code=` + `_REASON_EXIT`/`_REASON_CODE` + `exit_code_for`)
- `cli.py`(argparse 골격, `_add_global_options`, `--version`, `configure_stdio`, `main`)
- `tests/__init__.py`, `tests/support.py`(빈 `MockSSEServer` 골격), `tests/test_static.py`, `tests/test_models.py`(mask_url·to_dict부터)

완료 기준:
```bash
python -m stream_guard --version        # stream-guard 0.1.0
python -m stream_guard --help           # 5개 서브커맨드
python -m unittest tests.test_static tests.test_models -v
```

### P2 — SSE 파서 (~520줄)

- `sse.py` 전체(`start_index`, `close_error`, `sse_tail_kind`)
- `tests/test_sse_parser.py`, `tests/test_sse_unicode.py`

완료 기준: §4.7 E1~E25 + 모든 분할 지점 + 1바이트 feed + 2 MiB 방어 + BOM 분할 통과.

### P3 — 취소·데드라인 (~180줄)

- `cancel.py` 전체
- `tests/test_cancel_deadline.py`

완료 기준: 가짜 clock으로 결정적, 실시간 테스트는 넉넉한 상한.

### P4 — 부분 JSON (~300줄)

- `partialjson.py` 전체(A안)
- `tests/test_partial_json.py`

완료 기준: §7.4 J1~J17 + 모든 분할 + `1e` 꼬리.

### P5 — 저장소 (~420줄)

- `store.py` 전체(`atomic_write` C-2판, `begin_run`, `append_text`, `append_events(start_index)`, `update_meta`의 텍스트 필드 채우기, `next_index`, `resume_text`(M-19 커밋 경계), stale tmp 정리, 증분 해시)
- `tests/test_store.py`

완료 기준: torn-write 자식 프로세스, replace 재시도 `SG-S002`, 경로 탈출 거부, 체크포인트 선형성.

### P6 — 전송 (~620줄)

- `client.py` 전체(`_RawReader`, `_ZlibReader`, `_open`, `_read_events`·`_StreamState`(단일 읽기 루프), `fetch` 소비자, `iter_events`, `_checkpoint`, `_emergency_save`)
- `tests/support.py`의 `MockSSEServer` 완성(`repeat_last`·`send_bytes`)
- `tests/test_client_http.py`, `test_client_gzip.py`, `test_client_reconnect.py`

완료 기준: §13.3 C·E·F 통과, C-1 정상 EOF·204.

### P7 — CLI 완성 (~520줄)

- `cli.py`의 `fetch`/`parse`/`partial-json` 구현, `TextCollector`, `OutputSink`, 시그널, `exit_code_for_result`
- `tests/test_cli.py`

완료 기준: §9.7 종료 코드 표 전부, C-3·C-4, UTF-8 파이프, 재개, `--text-path` 미스 처리.

### P8 — doctor/selftest/문서 (~480줄)

- `doctor.py`, `selftest.py`(28케이스)
- `README.md`, `docs/RUNBOOK.md`, `docs/ARCHITECTURE.md`, `docs/PLAN.md`(이 문서 복사)
- `docs/CI-PATCH.md`(부록 A의 패치 블록 + "워크플로는 사용자가 올린다" 안내) — **`.github/workflows/`는 만들지 않는다**
- `tests/test_doctor_selftest.py`, `tests/test_portability.py`

완료 기준:
```bash
PYTHONPATH=. python -m stream_guard selftest        # 28/28, exit 0
PYTHONPATH=. python -m stream_guard doctor          # 0 failed, exit 0
PYTHONPATH=. python -m unittest discover -s tests   # 278개 통과
python -m compileall -q stream_guard tests
```

### 14.1 단계별 금지 사항

- P6 전에 `client.py`를 만들지 않는다(파서 없이 소켓부터 만들면 경계 버그를 테스트로 못 잡는다).
- P2에서 소켓·파일을 import하지 않는다.
- P8 전에 README를 쓰지 않는다(구현과 어긋난 문서가 먼저 생긴다).
- **`.github/workflows/` 아래에 어떤 파일도 만들지 않는다**(봇 권한 없음). `docs/CI-PATCH.md`만 만든다.
- 어떤 단계에서든 **실패하는 테스트를 지우거나 skip해서 통과시키지 않는다**. OS가 표현할 수 없는 경우만 사유를 적고 skip.

---

## 15. 완료 정의 (DoD)

### 15.1 기능 체크리스트

- [ ] `SSEParser`가 E1~E25를 모두 통과한다.
- [ ] 모든 바이트 분할 지점에서 이벤트가 동일하다(결정적).
- [ ] 한글·이모지 중간 절단이 없다(BOM 3분할 포함).
- [ ] 2 MiB 무구분 스트림이 메모리 폭주 없이 예외로 끝난다.
- [ ] `[DONE]` 없는 **정상 EOF와 204가 complete/exit 0**이다(C-1).
- [ ] `CancelToken` 취소가 본문 단계 ≤1.5초에 반영되고 소켓이 닫힌다. **SIGINT는 헤더 단계에서도 ≤1.0초**다.
- [ ] `Deadline`이 연결·헤더·본문 모두에서 동작하고 `--deadline 0`은 거부된다.
- [ ] gzip·deflate·chunked·재연결·중복 제거가 동작하고, gzip 폭탄이 호출당 상한을 지킨다.
- [ ] 중단 시 `partial.json`이 항상 유효하고 `last_event_id`·`tail`이 남는다(`text.part` 포함).
- [ ] **커밋 경계(M-19)**: `text.part[:text_bytes]`의 해시가 `text_sha256`과 일치하고, 초과분은 ≤1체크포인트의 미커밋 꼬리다. 그 상태에서 재개가 `SG-S004` 없이 이어지고, 커밋 접두의 변조는 잡힌다.
- [ ] **`--events`(M-20)**: `fetch URL --events`의 stdout이 NDJSON만이고 텍스트와 섞이지 않는다. `--events --text`는 `SG-U003`.
- [ ] **단일 읽기 루프(M-21)**: `iter_events`와 `fetch`가 같은 스크립트에서 같은 이벤트·index·종단 판정을 낸다.
- [ ] 재개가 fingerprint를 검증하고 텍스트·이벤트 index를 이어 쓴다.
- [ ] partial JSON의 preview와 strict가 분리되어 있고 `123`+`456`·`1e`가 틀리지 않는다.
- [ ] CLI 5개 명령이 §9.7의 종료 코드를 정확히 낸다(`--allow-partial`·`--json --no-text`·`SG-J004` 포함).
- [ ] `selftest` 28/28, `doctor` 0 failed.
- [ ] Windows/Linux에서 같은 테스트가 통과한다(루트 CI 매트릭스).

### 15.2 정적 체크

```bash
# 외부 패키지 import 없음
python - <<'PY'
import ast, pathlib
allowed = {...}  # 표준 라이브러리 + stream_guard
for p in pathlib.Path("stream_guard").rglob("*.py"):
    tree = ast.parse(p.read_text(encoding="utf-8"))
    ...
PY

# assert 없음
grep -rn "^[[:space:]]*assert " stream_guard/ && exit 1 || true

# eval/exec 없음
grep -rn "eval(\|exec(" stream_guard/ && exit 1 || true

# print 없음(라이브러리)
grep -rn "print(" stream_guard/sse.py stream_guard/client.py stream_guard/store.py stream_guard/partialjson.py && exit 1 || true

# 워크플로를 만들지 않았다
test ! -e .github/workflows && echo ok
```

### 15.3 문서 체크

- README에 ① 무엇을 보장하는가 ② 설치/실행 ③ 5개 명령 ④ 종료 코드 표 ⑤ 한계(재개·프록시·HTTP/2·deflate·DNS) ⑥ 보안(비밀 미기록·마스킹) ⑦ CI(루트 `ci.yml`).
- `docs/RUNBOOK.md`에 ① "답이 잘렸다" ② "Stop 뒤 과금이 의심된다" ③ "죽은 작업 재개" ④ "캡처 파일 디버깅" 절차.
- `docs/PLAN.md`가 이 문서와 같다.
- `docs/CI-PATCH.md`에 부록 A의 3개 패치 블록과 사용자 안내가 있다.

---

## 16. 위험·한계·후속

### 16.1 알려진 한계 (README에 그대로 적는다)

| 한계 | 영향 | 완화 |
|---|---|---|
| 서버가 `Last-Event-ID`를 무시하면 재개 시 중복 | 텍스트 중복 | `id` 기반 중복 제거, 경고 출력 |
| `id` 없는 이벤트는 중복 제거 불가 | 중복 | 문서화, 서버에 id 요청 |
| `--resume` 시 이전 시도의 `id`는 중복 제거 집합에 없다 | 서버가 처음부터 재전송하면 중복 가능 | `Last-Event-ID`를 지키는 서버를 전제. 필요하면 `events.jsonl`에서 id를 읽어 시드한다(후속) |
| 바이트 오프셋 재개(Range) 미지원 | 큰 스트림 재전송 비용 | `Last-Event-ID`가 표준 |
| HTTP/2·brotli·zstd 미지원 | 일부 서버 실패 | `--no-gzip`/identity, 오류 코드 |
| 프록시 환경변수 무시 | 사내망 실패 | 명시적 한계 |
| **DNS 해석은 deadline으로 끊을 수 없다** | 블랙홀 DNS에서 `connect_timeout`보다 오래 걸릴 수 있다 | IP·hosts 사용, 상한은 TCP connect에만 |
| `deflate`의 zlib/raw 판정 불가 시 실패 | 드문 서버 | `SG-T008` + hint, `--no-gzip` |
| gzip 폭탄은 `max_decoded_bytes`로만 막음 | 기본 256 MiB까지 팽창 | 필요 시 낮춤(호출당 64 KiB 상한) |
| `text.part` 16 MiB 상한 | 초과분은 `events.jsonl`에만 | `text_truncated` 표시 |
| `max_total_bytes` 기본 무제한 | 장시간 스트림이 디스크를 채울 수 있다 | `--max-total-bytes` 권장(예: 1 GiB), `--max-events`와 함께 |
| 헤더 단계 **프로그램** 취소 지연 ≤ `header_timeout` | 10초(옵션으로 단축) | SIGINT는 즉시, `--header-cancel-poll` |
| 서버 측 취소 전파는 서버 몫 | 과금 지속 가능 | RUNBOOK에 서버 구현 안내 |
| 부분 JSON의 마지막 조각은 `finish()`까지 확정되지 않는다 | 미리보기 지연 1회 | `pending`/`preview`로 표시 |

### 16.2 구현 위험 Top 6

| # | 위험 | 신호 | 대응 |
|---|---|---|---|
| R1 | CR 청크 끝 처리 누락 | E6 실패, 간헐적 조기 디스패치 | §4.3 그대로, E6을 첫 테스트로 |
| R2 | `http.client` timeout 후 재사용 | `ResponseNotReady`, 이상한 이벤트 | timeout 시 연결 폐기 |
| R3 | `os.replace` Windows 잠금 | 간헐 `PermissionError` | 6회 백오프, 소진 시 `SG-S002` → 비상 저장 |
| R4 | `getresponse()`가 취소를 오래 막음 | 헤더 SIGINT 테스트 실패 | 핸들러가 `KeyboardInterrupt`를 던진다(§6.2) |
| R5 | 부분 JSON 복구가 과하게 관대 | invalid를 incomplete로 | §7.3 규칙 밖 복구 금지, 표 테스트 |
| R6 | gzip `max_length` 누락 | 폭탄 테스트 피크 메모리 초과 | `decompress(data, min(64 KiB, room))` + `unconsumed_tail` 루프 |

### 16.3 후속 (이번 범위 아님)

- `--json-events`(이벤트 data를 partial JSON으로 즉시 조각화)
- `--sse-server`(테스트용 SSE 서버 명령)
- `Last-Event-ID` 자동 영속(같은 URL의 마지막 id 기억)
- `--proxy` 지원
- Windows named pipe를 통한 외부 취소
- 이벤트 data 스키마별 기본 `--text-path` 프리셋(OpenAI/Anthropic)

---

## 부록 A. CI 연결 — 루트 `ci.yml` 패치 (M-15)

> **폐기**: v1.0 부록 A의 별도 `.github/workflows/stream-guard.yml`은 **만들지 않는다**. 루트 README가 "도구별 워크플로는 GitHub이 루트만 읽으므로 실행되지 않는 중복이라 지웠다"를 정책으로 적었고, 별도 워크플로는 루트 CI와 이중 실행되며 `TOOLS`에 없는 도구는 루트 CI에서 영원히 안 돈다.
>
> **권한**: `@stew0927-bot` GitHub App에는 `workflows` 권한이 없다. **구현 에이전트는 `.github/workflows/` 아래 파일을 만들거나 푸시하지 않는다.** 대신 `stream-guard/docs/CI-PATCH.md`에 아래 블록과 안내를 남기고, 사용자가 직접 붙인다.

### A.1 `agent-toolkit/.github/workflows/ci.yml` — 3곳

**(1) `TOOLS` 배열에 추가** (`"run-journal",` 다음):

```yaml
              "run-journal",
              "stream-guard",
```

`TOOLS`에 없으면 select 잡이 stream-guard를 고르지 않는다.

**(2) selftest/doctor `case` 분기에 추가** (`run-journal)` 분기 다음):

```yaml
            stream-guard)
              PYTHONPATH=. python -m stream_guard selftest
              PYTHONPATH=. python -m stream_guard doctor
              ;;
```

`case`에 없으면 `*) echo "unknown tool" >&2; exit 1`로 CI가 실패한다. `PYTHONPATH: .`는 워크플로 `env`에 이미 있으므로 생략해도 된다(명시해도 무해).

**(3) 루트 `README.md` 도구 표에 한 줄** (`run-journal` 행 다음):

```markdown
| [`stream-guard/`](stream-guard/README.md) | 스트림의 꼬리를 보존하고 취소를 전파하며 부분을 원자적으로 저장하는 stdlib SSE 클라이언트 | `python -m unittest discover -s tests` (278) |
```

### A.2 함께 고칠 문서 (사용자 또는 구현 에이전트가 도구 폴더 안에서)

- 루트 `README.md`의 **CI 절**에 stream-guard의 selftest/doctor 항목을 한 줄 추가.
- **"8개 도구" → "9개 도구" 문자열 4곳 (N-5)** — 동작에는 무해하지만 stream-guard를 더하면 사실과 달라진다. 실물(`repos/agent-toolkit`, 읽기 전용 대조):
  - `.github/workflows/ci.yml` 5행 주석: `workflow_dispatch 이면 8개 도구를 전부 돌린다.`
  - `.github/workflows/ci.yml` 91행: `emit(TOOLS, "workflow_dispatch → 전체 8개 도구")`
  - 루트 `README.md` 40행: `하나가 8개 도구를 모두 검사합니다.`
  - 루트 `README.md` 43행: `8개 도구 전부`
- `docs/WINDOWS.md`에 stream-guard 항목(UTF-8, `os.replace` 재시도, stale `.tmp-*`) 추가.
- `stream-guard/docs/ARCHITECTURE.md` 작성(모듈 의존 그래프·상태 기계·자원 수명 한 장) — 루트 README가 "각 폴더에는 `docs/ARCHITECTURE.md`·`docs/PLAN.md`"를 규약으로 적고 있다.

### A.3 CI 명령과 로컬 명령의 동일성

루트 CI는 `working-directory: stream-guard`, `PYTHONPATH: .`, Python 3.12 하나로 다음을 돈다.

```bash
python -m unittest discover -s tests
python -m stream_guard selftest
python -m stream_guard doctor
```

§13.1의 로컬 명령과 **같은 순서·같은 인자**다. `pyproject.toml`은 설치되지 않으므로 빌드 백엔드가 CI에 영향을 주지 않는다.

> **Python 3.10 검증**: 저장소 표준은 3.12 단일이다. 3.10 지원은 `requires-python >=3.10` 선언이며, CI 매트릭스를 늘리지 않는다. 3.10을 검증하려면 **로컬 수동 확인**(예: `py -3.10 -m unittest discover -s tests`)으로 하고, 부록 A에 별도 워크플로를 만들지 않는다.

---

## 부록 B. 표준 바이트 예제

### B.1 기본 스트림

```
event: message
id: 7
data: {"delta":"안"}

data: {"delta":"녕"}

data: [DONE]

```

바이트(UTF-8):
```
65 76 65 6e 74 3a 20 6d 65 73 73 61 67 65 0d 0a
69 64 3a 20 37 0d 0a
64 61 74 61 3a 20 7b 22 64 65 6c 74 61 22 3a 22 ec 95 88 22 7d 0d 0a
0d 0a
64 61 74 61 3a 20 7b 22 64 65 6c 74 61 22 3a 22 eb 85 95 22 7d 0d 0a
0d 0a
64 61 74 61 3a 20 5b 44 4f 4e 45 5d 0d 0a
0d 0a
```

기대 이벤트:

| index | event | data | event_id | last_event_id |
|---:|---|---|---|---|
| 0 | message | `{"delta":"안"}` | `7` | `7` |
| 1 | message | `{"delta":"녕"}` | None | `7` |
| 2 | done | `[DONE]` | None | `7` |

`bytes_offset`의 정확한 값은 픽스처에 하드코딩하지 말고 `raw.index(b"\r\n\r\n", start) + 4`로 계산한다(줄바꿈·UTF-8 길이를 손으로 세면 틀리기 쉽다). 테스트는 같은 식으로 기대값을 만든다.

### B.2 잘린 스트림(부분 저장 대상)

```
data: {"i":1}

 data: {"i":2
```

기대: 이벤트 1(`{"i":1}`), `tail=" data: {\"i\":2"`, `tail_kind="invalid"`(SSE 접두가 공백으로 시작).

### B.3 `[DONE]` 없는 정상 종료 (C-1)

```
data: a

data: b

```
(연결이 정상 종료, `require_done=False`)

기대: 이벤트 2, `stop_reason="done"`, `complete=true`, CLI exit 0, `partial.json.complete=true`.

---

## 부록 C. 다른 도구에 붙이는 3줄

### morning-radar — 브리핑 생성 중단

```python
result = client.fetch(req, store=PartialStore(state), on_event=collect)
if not result.complete:
    brief += "\n\n> 일부 섹션 생성 실패 — 부분 저장: " + result.partial_path
```

### control-room — 예약 작업의 LLM 호출

```python
result = client.fetch(req, store=store, run_id=job_id,
                      deadline=Deadline(job.deadline_sec))
if result.stop_reason is StopReason.DEADLINE:
    journal.block(job_id, reason="timeout", partial=result.partial_path)
```

### shorts-pipeline — 대본 스트림

```bash
stream-guard fetch "$API" -X POST --data-file req.json \
  --text-path choices.0.delta.content --out script.txt --deadline 120 --json --no-text
```

---

## 부록 D. 구현자에게 주는 마지막 규칙

1. **이 문서에 없는 공개 API를 만들지 않는다.** 필요하면 문서를 먼저 고친다.
2. **`sse.py`에 소켓·시간·파일을 넣지 않는다.** 순수하게 유지한다.
3. **예외를 삼키지 않는다.** 정리 중 예외는 원 예외에 붙인다.
4. **테스트를 먼저 쓰고 구현한다**(P2·P4·P5는 테스트 우선).
5. **`assert` 대신 명시적 `if ... raise`**를 쓴다(라이브러리 코드).
6. **비밀을 로그·detail·파일·warnings에 남기지 않는다.** URL은 `mask_url()`.
7. **`finally`의 최종 저장을 잊지 않는다.** 저장 실패는 조용히 넘기지 않고 `SG-S001/002` + 비상 경로.
8. **`[DONE]` 없는 정상 EOF를 실패로 만들지 않는다.** 이 도구의 가장 흔한 성공 경로다.
9. **`.github/workflows/`를 만들지 않는다.** CI는 `docs/CI-PATCH.md`로 넘긴다.
10. **막히면 30분 안에 이 문서의 해당 절을 다시 읽고, 그래도 모호하면 문서에 질문을 적어 커밋한다.** 추측으로 조용히 다른 동작을 만들지 않는다.

---

## 부록 E. v1.1 계약 실측 (재감사용)

v1.1이 바꾼 핵심 알고리즘을 **문서 그대로 전사해** 실행한 결과다. 스크립트는 `scratch/streamguard_v11_check/`(저장소 무관, 도구 폴더 밖).

| 검사 | 방법 | 결과 |
|---|---|---|
| C-4 전역 옵션 | `--json` 앞/뒤/없음, `--state-dir` 앞/뒤 5케이스 | 5/5 기대 일치(`SUPPRESS` 바인딩) |
| C-2 저장 실패 | `os.replace`가 항상 `PermissionError` | `StoreError(SG-S002)`, `__cause__`가 `PermissionError` |
| C-3 종료 코드 | 취소/데드라인/저장/사용법/J004/부분없음/allow off/done 8케이스 | `0,0,7,1,6,4,4,0` — 기대 일치 |
| M-6 부분 JSON | §7.4 J1~J17 | 17/17 일치. J9 = 한 조각 `123456`, `1e`는 꼬리(preview 1.0), 모든 분할 불변 |
| M-4 gzip 폭탄 | 64 MiB로 팽창하는 gzip, 상한 1 MiB | 첫 `read()` 65,536 B, 총 65,536 B에서 상한 검사, `SG-P007` |
| M-5 deflate | zlib 래퍼/raw 2종 | 첫 2바이트 판정 성공, 둘 다 해제 성공 |
| T-1 BOM | BOM 1+1+1, 통째, 앞 빈 청크, BOM만 먼저 | 4/4 첫 이벤트 보존 |
| §4.8 tail | `""`, `data: a`, 두 줄, 공백 접두, garbage, 주석 | 표와 일치(`none`/`incomplete`/`invalid`) |

```bash
cd scratch/streamguard_v11_check && python3 prototype.py && python3 bom_tail.py
```

> 이 실측은 **계약 문장이 성립하는지**를 확인한 것이지 구현 완료를 뜻하지 않는다. 구현 에이전트는 §13의 테스트를 실제 코드로 다시 작성한다.

### E.2 v1.2 수정안 실측 (M-19 · M-21)

`scratch/streamguard_v12_check/`(v1.2 신규).

| 검사 | 방법 | 결과 |
|---|---|---|
| M-19 커밋 경계 | §5.9 체크포인트 순서(append+fsync → meta → replace)를 그대로 쓰는 자식을 무작위 시점에 `SIGKILL` 20회 → **v1.1 규칙**(text.part 전체 해시)과 **v1.2 규칙**(`text.part[:text_bytes]`)으로 각각 채점. append 45 B·4 KiB 2종 | v1.2 규칙 **40/40 성립**. v1.1 규칙이 불일치로 판정한 회차 **17/40**(45 B: 8/20, 4 KiB: 9/20 — 회차마다 16~17/40) — `SG-S004` 오탐 창이 실재함을 재현. 임시 디렉터리는 매 회 지운다 |
| M-19 손상 감지 | 커밋 접두의 5번째 바이트 1비트 뒤집기 | 검출(`SG-S004`) — 미탐 0 |
| M-21 단일 루프 동치 | §5.8 의사코드 그대로(스텁 파서·응답)로 7케이스: 깨끗한 EOF · `[DONE]` · 재연결+중복(id 1 재전송) · 꼬리 EOF + 재연결 소진 · 204 · `require_done` · `max_events` | `iter_events`와 `fetch`가 **7/7 동일**(이벤트·index·`stop_reason`·error 코드·bytes·tail). 재연결 케이스: 이벤트 4, `reconnects=1`, index `0,2,3,4`(중복 id 1이 index 1을 비움 → 번호 재사용 금지 확인) |

```bash
cd scratch/streamguard_v12_check && python3 commit_probe.py && python3 readloop_probe.py
```

