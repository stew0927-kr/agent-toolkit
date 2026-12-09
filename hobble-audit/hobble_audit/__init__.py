"""hobble-audit 공개 API (§1.5)."""
from .errors import (
    HobbleError, InputError, InternalError, LedgerError, StoreError, UsageError,
    ValidationError, gate_exit,
)
from .eval_cmp import EvalComparison, compare_evals, load_eval
from .gate import evaluate_gate
from .ledger import initialize, open_ledger, verify_chain
from .models import (
    Action, Confidence, Decision, Finding, GateResult, Policy, Prior, Rule,
    ScanResult, TraceSummary, Verdict,
)
from .report import build_report, render_json, render_markdown, render_text
from .rules import load_rules
from .scanner import make_finding_id, scan, scan_text
from .trace import iter_events, summarize_trace

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "Action", "Confidence", "Decision", "Finding", "GateResult", "Policy",
    "Prior", "Rule", "ScanResult", "TraceSummary", "Verdict",
    "HobbleError", "InputError", "InternalError", "LedgerError", "StoreError",
    "UsageError", "ValidationError", "gate_exit",
    "EvalComparison", "compare_evals", "load_eval",
    "evaluate_gate", "initialize", "open_ledger", "verify_chain",
    "build_report", "render_json", "render_markdown", "render_text",
    "load_rules", "make_finding_id", "scan", "scan_text",
    "iter_events", "summarize_trace",
]
