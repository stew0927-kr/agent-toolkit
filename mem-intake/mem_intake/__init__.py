"""mem-intake 공개 API (쓰기 입구 게이트)."""
from .models import (
    MIError, IntegrityError_, InputError, InternalError, LedgerError,
    PolicyError, StoreError, UsageError,
    Candidate, Provenance, Decision, ExitCode, Kind, Layer, RejectCode, Severity,
    exit_for,
)
from .simhash import (
    build_match_query, hamming64, normalize_claim, normalize_for_sim,
    normalize_subject, shingles, simhash64, subject_key, make_key,
)
from .gate import (
    Verdict, load_policy, admission, check_q1, check_q2, check_q3,
    check_structure, decide_conflict, resolve_ttl, evaluate,
)
from .drift import DriftFinding, read_source, scan as drift_scan
from .ledger import (
    append_audit, connect, initialize, record_batch, replay_batch,
    verify_chain, verify_tail, history, export_bridge_rows,
)

__version__ = "0.1.0"

__all__ = [
    "__version__", "MIError", "InputError", "UsageError", "PolicyError",
    "LedgerError", "StoreError", "IntegrityError_", "InternalError",
    "Decision", "ExitCode", "Kind", "Layer", "RejectCode", "Severity", "exit_for",
    "Candidate", "Provenance", "Verdict", "admission", "check_q1", "check_q2",
    "check_q3", "check_structure", "decide_conflict", "resolve_ttl", "evaluate",
    "load_policy",
    "simhash64", "hamming64", "shingles", "make_key", "normalize_claim",
    "normalize_subject", "normalize_for_sim", "subject_key", "build_match_query",
    "DriftFinding", "drift_scan", "read_source",
    "initialize", "connect", "record_batch", "replay_batch", "append_audit",
    "verify_chain", "verify_tail", "history", "export_bridge_rows",
]
