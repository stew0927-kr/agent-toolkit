"""한국어 토크나이저 비교 러너(표준 라이브러리만).

사용:
    python evals/korean_tokenizer.py --synthetic --out reports/korean-tokenizer.md
    python evals/korean_tokenizer.py --corpus c.jsonl --queries q.jsonl

코퍼스 JSONL: {"summary": "...", "detail": "..."} (detail 선택)
질의 JSONL:   {"query": "...", "relevant": ["<summary>", ...]}  (relevant는 summary 일치)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from bridge_mem.memory import Memory  # noqa: E402
from bridge_mem.models import NoteInput  # noqa: E402
from bridge_mem.store import init_db  # noqa: E402


def synthetic_corpus() -> tuple[list[dict], list[dict]]:
    topics = [
        ("확률과통계 기말고사는 12월 11일이고 범위는 1~8장이다", ["확률과통계", "기말고사", "12월 11일"]),
        ("CAMPO 프로젝트의 rate limit 은 모든 public endpoint 에 적용한다", ["CAMPO", "rate limit", "endpoint"]),
        ("배포 스크립트를 make 에서 just 로 옮겼다", ["배포", "just", "make"]),
        ("forgot-password 엔드포인트는 slowapi 와 redis 로 보호한다", ["forgot-password", "slowapi", "redis"]),
        ("T&AI 발표 자료는 12월 13일까지 완성한다", ["T&AI", "발표", "12월 13일"]),
    ]
    corpus: list[dict] = []
    for index in range(60):
        base, _ = topics[index % len(topics)]
        corpus.append({"summary": f"{base} (메모 {index})",
                       "detail": f"세션 {index % 10} 에서 관찰. " + base})
    queries: list[dict] = []
    for base, keywords in topics:
        for keyword in keywords:
            queries.append({"query": keyword, "relevant": [f"{base} (메모 {i})"
                                                           for i in range(60)
                                                           if i % len(topics) == topics.index((base, keywords))]})
    queries.extend([
        {"query": "확률 기말", "relevant": [f"{topics[0][0]} (메모 {i})" for i in range(0, 60, 5)]},
        {"query": "시험 일정", "relevant": [f"{topics[0][0]} (메모 {i})" for i in range(0, 60, 5)]},
    ])
    return corpus, queries


def read_jsonl(path: str) -> list[dict]:
    rows = []
    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def build_db(tokenizer: str, corpus: list[dict], tmp: str) -> Memory:
    path = os.path.join(tmp, f"{tokenizer.split()[0]}-{abs(hash(tokenizer)) % 10000}.db")
    init_db(path, tokenizer=tokenizer)
    mem = Memory(path)
    mem.add_batch([NoteInput(summary=row["summary"], detail=row.get("detail"))
                   for row in corpus], atomic=True)
    return mem


def evaluate(mem: Memory, queries: list[dict]) -> dict:
    recall_hits = 0
    recall_total = 0
    reciprocal = 0.0
    elapsed = 0.0
    for query in queries:
        relevant = set(query["relevant"])
        if not relevant:
            continue
        started = time.perf_counter()
        try:
            result = mem.search(query["query"], limit=10)
        except Exception:
            result = None
        elapsed += time.perf_counter() - started
        ranked = [item.note.summary for item in result.ranked] if result else []
        found = len(relevant.intersection(ranked))
        recall_hits += found
        recall_total += len(relevant)
        for position, summary in enumerate(ranked, start=1):
            if summary in relevant:
                reciprocal += 1.0 / position
                break
    count = max(1, len(queries))
    return {
        "recall@10": recall_hits / recall_total if recall_total else 0.0,
        "mrr": reciprocal / count,
        "ms_per_query": (elapsed / count) * 1000.0,
        "bytes": os.path.getsize(mem.path) if os.path.exists(mem.path) else 0,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="compare korean tokenizers")
    parser.add_argument("--corpus")
    parser.add_argument("--queries")
    parser.add_argument("--synthetic", action="store_true")
    parser.add_argument("--out")
    args = parser.parse_args(argv)
    if args.synthetic:
        corpus, queries = synthetic_corpus()
    elif args.corpus and args.queries:
        corpus, queries = read_jsonl(args.corpus), read_jsonl(args.queries)
    else:
        parser.error("use --synthetic or --corpus/--queries")

    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        for tokenizer in ("unicode61 remove_diacritics 2", "trigram"):
            mem = build_db(tokenizer, corpus, tmp)
            try:
                metrics = evaluate(mem, queries)
            finally:
                mem.close()
            rows.append((tokenizer, metrics))

    lines = ["| tokenizer | recall@10 | MRR | ms/query | bytes |", "|---|---|---|---|---|"]
    for tokenizer, metrics in rows:
        lines.append("| {t} | {r:.3f} | {m:.3f} | {q:.2f} | {b} |".format(
            t=tokenizer, r=metrics["recall@10"], m=metrics["mrr"],
            q=metrics["ms_per_query"], b=metrics["bytes"]))
    report = "\n".join(lines) + "\n"
    print(report)
    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("# 한국어 토크나이저 실측\n\n")
            handle.write(f"코퍼스 {len(corpus)}건 · 질의 {len(queries)}건\n\n")
            handle.write(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
