# stream-guard

전송 계층의 두 가지 실무 버그 — **청크 경계 꼬리 손실**과 **취소 미전파로 인한 백엔드 과금 지속** — 를 표준 라이브러리(`http.client` + `json` + `zlib`)만으로 차단하는 SSE 스트림 소비자입니다.

## 기능
- **꼬리 보존 `SSEParser`**: `\n\n`·`\r\n\r\n`·CR 경계 분할, UTF-8 증분 디코딩, BOM 처리, `[DONE]` 및 `204 No Content` 정상 종료, 2 MiB 이벤트 상한.
- **취소·데드라인 전파**: `CancelToken` 취소 시 열린 소켓을 즉시 닫고, `Deadline`으로 연결/읽기 타임아웃을 클램프.
- **스트리밍 압축 폭탄 방어**: `gzip`/`deflate` 64 KiB 단위 해제 및 누적 상한 검사.
- **부분 JSON 파서(`PartialJSONParser`)**: `raw_decode` 기반 연속 추출 + 미완성 스칼라 보류(A안) + 열린 괄호 미리보기.
- **원자적 부분 저장(`PartialStore`)**: `text.part` + `partial.json` 커밋 경계(`text_bytes`), 재개 시 미커밋 꼬리 복구, URL 민감 쿼리 마스킹.

## 실행
```bash
PYTHONPATH=. python -m stream_guard selftest
PYTHONPATH=. python -m stream_guard doctor
PYTHONPATH=. python -m unittest discover -s tests
```
