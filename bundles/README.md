# bundles/

exec-critic 테스트 번들(`<ISSUE>.json`)과 그 동결 사본(`<ISSUE>.frozen.json`)을 둡니다.

- 번들은 **사람이** 자격 심사(`exec-critic qualify`)와 동결(`freeze`, 토큰 필요)을 거친 뒤
  수정 커밋보다 **먼저** 별도 커밋으로 들어옵니다.
- `.exec-critic/`는 gitignore라 CI 체크아웃에 없습니다. 그래서 동결 미러
  (`FROZEN_BUNDLE.json`)를 `<ISSUE>.frozen.json`으로 복사해 함께 커밋하고, dev-gate가 CI에서
  그 사본을 미러 자리로 되돌립니다.
- 지금은 비어 있습니다. 실제 이슈가 생길 때 추가합니다(2주 도그푸딩 동안 번들 없는 PR은 WARN).
