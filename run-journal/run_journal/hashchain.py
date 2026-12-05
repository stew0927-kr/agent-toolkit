"""Hash chain: event hashing and verification, plus anchor comparison."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from .canonical import canonical_bytes, sha256_hex

GENESIS = "0" * 64


def event_payload(*, seq: int, ts: float, run_id: str | None, step_id: str | None,
                  generation: int | None, kind: str, from_state: str | None,
                  to_state: str | None, actor: str | None, detail_json: str,
                  prev_hash: str) -> dict:
    return {
        "seq": int(seq),
        "ts": round(float(ts), 6),
        "run_id": run_id,
        "step_id": step_id,
        "generation": generation,
        "kind": kind,
        "from_state": from_state,
        "to_state": to_state,
        "actor": actor,
        "detail_json": detail_json,
        "prev_hash": prev_hash,
    }


def event_hash(**kwargs: Any) -> str:
    return sha256_hex(canonical_bytes(event_payload(**kwargs)))


@dataclass
class ChainReport:
    ok: bool = True
    events: int = 0
    head: str = GENESIS
    chain_len: int = 0
    anchor_seq: int | None = None
    anchor_present: bool = False
    anchor_status: str = "absent"        # absent|ok|stale|truncated|rewritten
    first_bad_seq: int | None = None
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    code: str | None = None

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "events": self.events,
            "head": self.head,
            "chain_len": self.chain_len,
            "anchor": {"present": self.anchor_present, "seq": self.anchor_seq,
                       "status": self.anchor_status},
            "first_bad_seq": self.first_bad_seq,
            "problems": list(self.problems),
            "warnings": list(self.warnings),
            "code": self.code,
        }


def _bad(report: ChainReport, seq: int | None, problem: str, code: str) -> None:
    if report.first_bad_seq is None:
        report.first_bad_seq = seq
        report.code = code
    report.ok = False
    report.problems.append(problem)


def verify_events(rows: Iterable[Mapping[str, Any]], *, chain_head: str,
                  chain_len: int, anchor: Mapping[str, Any] | None = None,
                  ) -> ChainReport:
    """Stream events in ``seq`` order and check the chain.

    ``rows`` must be ordered by ``seq`` ascending.  Read-only.
    """
    report = ChainReport(chain_len=int(chain_len))
    if anchor:
        report.anchor_present = True
        try:
            report.anchor_seq = int(anchor.get("seq"))
        except (TypeError, ValueError):
            report.anchor_seq = None
    expected_seq = 1
    prev = GENESIS
    count = 0
    last_hash = GENESIS
    for row in rows:
        seq = int(row["seq"])
        count += 1
        if seq != expected_seq:
            _bad(report, seq, f"seq_gap: expected {expected_seq}, got {seq}", "RJ-E403")
            # keep going so the report is complete
            expected_seq = seq
        if row["prev_hash"] != prev:
            _bad(report, seq, f"prev_mismatch at seq {seq}", "RJ-E401")
        recomputed = event_hash(
            seq=seq,
            ts=float(row["ts"]),
            run_id=row["run_id"],
            step_id=row["step_id"],
            generation=row["generation"],
            kind=row["kind"],
            from_state=row["from_state"],
            to_state=row["to_state"],
            actor=row["actor"],
            detail_json=row["detail_json"],
            prev_hash=row["prev_hash"],
        )
        if recomputed != row["hash"]:
            _bad(report, seq, f"hash_mismatch at seq {seq}", "RJ-E401")
        prev = row["hash"]
        last_hash = row["hash"]
        expected_seq = seq + 1
    report.events = count
    report.head = last_hash
    if count != int(chain_len):
        _bad(report, None, f"length_mismatch: events {count} != chain_len {chain_len}",
             "RJ-E402")
    if last_hash != chain_head:
        _bad(report, None, "head_mismatch: last hash != meta.chain_head", "RJ-E402")
    # ---- anchor (the only thing that catches tail truncation / rollback) ----
    if anchor:
        anchor_hash = anchor.get("hash")
        if report.anchor_seq is not None and count < report.anchor_seq:
            _bad(report, None,
                 f"anchor_truncated: events {count} < anchor.seq {report.anchor_seq}",
                 "RJ-E405")
            report.anchor_status = "truncated"
        elif report.anchor_seq is not None and count == report.anchor_seq:
            if anchor_hash != last_hash:
                _bad(report, report.anchor_seq, "anchor_rewritten: hash != anchor.hash",
                     "RJ-E406")
                report.anchor_status = "rewritten"
            else:
                report.anchor_status = "ok"
        elif report.anchor_seq is not None and count > report.anchor_seq:
            report.anchor_status = "stale"
            report.warnings.append("W016")
    return report
