# 한국어 토크나이저 실험 설계

## 질문

`unicode61 remove_diacritics 2`(기본)와 `trigram` 중 어느 것이 이 도구의 실제 사용에서
recall@10이 높은가? 그리고 그 차이가 영어 식별자 질의를 해치지 않는가?

## 코퍼스

- 실제 사용 노트 200개: 한국어 산문 60%, 영어 식별자(함수·경로·설정 키) 40%.
- 합성 질의 30개:
  - 정확어 10개: 색인 토큰과 완전히 같은 어절("확률과통계")
  - 부분어 10개: 어절의 일부("확률", "기말고사")
  - 의미 10개: 다른 표현("시험 일정" → "기말고사는 12월 11일")

## 비교

| 축 | 값 |
|---|---|
| 토크나이저 | `unicode61 remove_diacritics 2` / `trigram` |
| 채널 | ① BM25 단독 ② BM25+LIKE ③ +코사인(같은 임베딩) |
| 지표 | recall@10, MRR, 질의당 지연(ms), 인덱스 크기(bytes) |

## 실행

```bash
# 코퍼스·질의는 JSONL
python evals/korean_tokenizer.py --corpus corpus.jsonl --queries queries.jsonl \
    --out reports/korean-tokenizer.md
python evals/korean_tokenizer.py --synthetic --out reports/korean-tokenizer.md
```

`--synthetic`은 60개 문서·12개 질의를 코드로 만들어 두 토크나이저를 비교합니다
(외부 데이터 없이 회귀만 확인하는 용도).

## 판정 규칙

- 부분어 질의에서 `trigram`이 recall@10 **+20%p 이상**이면 README 기본값을 trigram으로 바꾸는 것을 검토한다.
- 단, 영어 식별자 질의의 하락이 **5%p 이내**일 때만.
- 두 조건이 모두 성립하지 않으면 기본값(unicode61)을 유지하고 LIKE 구제(`used:fallback`/`used:partial`)를 문서화한다.

이 문서는 **설계**이고, 수치는 구현 후 `reports/`에 실측으로 채운다(계획서는 수치를 지어내지 않는다).
