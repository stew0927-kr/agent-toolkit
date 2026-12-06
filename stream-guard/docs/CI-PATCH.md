# CI 통합 패치 안내 (사용자 직접 반영 필요)

`@stew0927-bot` GitHub App 토큰에는 `workflows` 권한이 없어 `.github/workflows/ci.yml`을 직접 수정·푸시할 수 없습니다.
루트 `.github/workflows/ci.yml`의 `TOOLS` 목록과 `Selftest / doctor` `case` 분기에 `stream-guard`를 추가해 주세요:

1. `TOOLS` 배열에 `"stream-guard"` 추가
2. `Selftest / doctor` `case` 분기에 추가:
```bash
stream-guard)
  python -m stream_guard selftest
  python -m stream_guard doctor --state-dir "$RUNNER_TEMP/stream-guard-state"
  ;;
```
