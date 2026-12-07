# RUN BOOK — 히트율이 떨어졌을 때

1. **원인 분포를 먼저 본다.**

   ```bash
   prefix-guard analyze snapshots.jsonl --audit cache.audit.jsonl
   prefix-guard report cache.audit.jsonl --by cause --top 10
   ```

   `breaks`(cause != ok)와 `by_cause`를 확인한다. `unexplained-miss`가 많다면 우리 정적 모델보다 프로바이더 캐시 설정 문제일 수 있다(5단계).

2. **`tools-order`가 1위면** — 도구 목록을 이름 기준으로 정렬하고, 새 도구는 **끝에** 추가한다. 도구를 끌 때는 목록에서 빼지 말고 `tool_choice: "none"` 또는 `allowed_tools`로 막는다(목록에서 빼면 그 뒤 전부가 무효다). `lint`의 `PG-L104`·`PG-L201`이 같은 말을 한다.

3. **`system-edit`가 1위면** — `prefix-guard lint one_request.json`으로 `PG-L102`(동적 시스템 값) 위치를 확인한다. 날짜·세션ID·요청 카운터를 시스템 **끝** 또는 **메시지 뒤**로 옮긴다. 시스템 끝이라도 뒤에 긴 대화가 있으면 그 뒤가 무효이므로 위험도가 올라간다(§8.3).

4. **`mid-insert`/`compaction`이면** — 추가 지시와 요약을 **턴 경계**로 옮긴다. `PG-L204`·`PG-L203`이 해당 쌍을 짚어 준다. 세션을 새로 시작하는 편이 나을 수 있다.

5. **`unexplained-miss`/`partial-hit`이 많으면** — 접두는 같은데 캐시가 읽히지 않았다는 뜻이다. TTL(`--ttl`, Anthropic 300초·OpenAI 1800초 가정), 명시적 브레이크포인트(`PG-L109`), 프로바이더 캐시 설정을 확인한다. `PG-L206`(TTL 의심)이 뜨면 요청 간격을 TTL 안으로 줄이거나 브레이크포인트를 둔다.

## 게이트로 굳히기

```bash
prefix-guard analyze snapshots.jsonl --fail-on warning --max-loss-usd 0.05
prefix-guard diff before.json after.json          # 접두가 다르면 exit 3
```

`--max-loss-usd`는 토큰 근사(±40%) 위에 있으므로 **자릿수 판정용**이다. 정밀 게이트는 `--chars-per-token`으로 보정한 뒤에 건다.
`--min-severity`는 **출력**만 거르고 게이트는 필터 전 전체 finding으로 판정한다(억제·숨김 수는 `gate.reasons`의 `suppressed:`·`hidden:`에 남는다).

## 이상할 때

- `doctor` — D01~D14. FAIL이면 exit 6. D14가 FAIL이면 렌더가 계약과 다르다(코드를 고치지 말고 `docs/PLAN.md` §4와 대조).
- `selftest` — S01~S05. 실패한 시나리오가 곧 깨진 계약이다.
- 감사에 `run_end`가 없으면 그 런은 중간에 죽었다. `report`는 기본으로 제외한다(`--include-partial`).
