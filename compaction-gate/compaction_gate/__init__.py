"""compaction-gate 공개 API."""
from .models import (
    CGError, ChainBroken, InputError, InternalError, LedgerError, PolicyError,
    StoreError, UsageError, Verdict, exit_for,
)
from .extractor import (
    build_ngrams, estimate_tokens, extract_prohibitions, extract_terms, normalize,
    parse_slots, read_text_limited, resolve_input,
)
from .rules import CATALOG, RuleSpec, load_policy, policy_hash
from .verifier import check, verify_summary
from .ledger import (
    LoopContext, export_bridge, history, initialize, open_ledger, record_run,
    replay_report, verify_chain,
)

__version__ = "0.1.0"


def decide_exit(report) -> int:
    return report.exit_code


__all__ = [
    "__version__",
    "CGError", "ChainBroken", "InputError", "InternalError", "LedgerError",
    "PolicyError", "StoreError", "UsageError", "Verdict", "exit_for",
    "build_ngrams", "estimate_tokens", "extract_prohibitions", "extract_terms",
    "normalize", "parse_slots", "read_text_limited", "resolve_input",
    "CATALOG", "RuleSpec", "load_policy", "policy_hash",
    "check", "decide_exit", "verify_summary",
    "LoopContext", "initialize", "open_ledger", "export_bridge", "history",
    "record_run", "replay_report", "verify_chain",
]
