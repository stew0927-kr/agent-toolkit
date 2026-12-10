"""Block exit codes, the verdict names and the adapter's own error hierarchy.

Every error the adapter raises carries a ``GS-...`` code and the block exit
code it maps to. Sub-tool failures never raise: they arrive as process exit
codes and are translated by :mod:`guarded_step.translate`.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# block exit codes (PLAN §5.3)
# ---------------------------------------------------------------------------
EXIT_OK = 0
EXIT_SKIPPED = 10
EXIT_HELD = 20
EXIT_FAILED = 30
EXIT_NEEDS_HUMAN = 40
EXIT_USAGE = 1
EXIT_ERROR = 2

VERDICT = {
    EXIT_OK: "OK",
    EXIT_SKIPPED: "SKIPPED",
    EXIT_HELD: "HELD",
    EXIT_FAILED: "FAILED",
    EXIT_NEEDS_HUMAN: "NEEDS_HUMAN",
    EXIT_USAGE: "USAGE",
    EXIT_ERROR: "ERROR",
}

BLOCK_CODES = (0, 10, 20, 30, 40, 1, 2)


def verdict_of(exit_code: int) -> str:
    return VERDICT.get(exit_code, "ERROR")


# ---------------------------------------------------------------------------
# warning codes
# ---------------------------------------------------------------------------
W_DECODE = "GS-W010"          # output needed cp949 / replacement characters
W_JSON = "GS-W011"            # --json output could not be parsed
W_NO_RESERVATION = "GS-W012"  # gate said 0 but no reservation_id
W_USAGE_LINE = "GS-W020"      # a GS_USAGE_OUT line was ignored
W_RESULT_FILE = "GS-W021"     # GS_RESULT_OUT missing / wrong size / not JSON
W_RESULT_EFFECT = "GS-W022"   # effect key missing or not applied|none
W_RESULT_REF = "GS-W023"      # ref key rejected
W_BUDGET_FINISH = "GS-W031"   # budget ok/settle/fail/void failed after verdict
W_JOURNAL_FINISH = "GS-W032"  # journal finish failed (also raises verdict)
W_JOURNAL_CLEANUP = "GS-W033"  # journal fail call failed
W_SSE_RESUME = "GS-W040"      # stream directory missing, no --resume


# ---------------------------------------------------------------------------
# errors
# ---------------------------------------------------------------------------
class GSError(Exception):
    """Base class: message + ``GS-...`` code + the block exit code to use."""

    exit_code: int = EXIT_ERROR

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.message = message
        self.code = code

    def as_payload(self) -> dict:
        return {"error": {"code": self.code, "message": self.message},
                "exit": self.exit_code}


class UsageError(GSError):
    """Bad CLI arguments (GS-U0xx) — exit 1."""

    exit_code = EXIT_USAGE


class ConfigError(GSError):
    """Bad configuration file (GS-E1xx) — exit 1."""

    exit_code = EXIT_USAGE


class ToolError(GSError):
    """A sub-tool is missing or answered nonsense (GS-T0xx) — exit 2."""

    exit_code = EXIT_ERROR


class StoreError(GSError):
    """The adapter could not write its own state (GS-S0xx) — exit 2."""

    exit_code = EXIT_ERROR
