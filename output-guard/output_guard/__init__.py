"""output-guard — schema + source crosscheck + contract gate for model output.

Library API (PLAN §9). The library never raises on a failed check: failures are
returned in the Verdict. Exceptions mean "the check could not be performed".
"""

__version__ = "1.0.0"

from decimal import Decimal  # noqa: F401  (re-exported convenience)

from .claims import Claim, claims_from_schema, infer_claims, parse_claims  # noqa: F401
from .contract import contract_check  # noqa: F401
from .crosscheck import crosscheck  # noqa: F401
from .errors import (  # noqa: F401
    Issue,
    OutputGuardError,
    Severity,
    Stage,
    StageResult,
    Verdict,
)
from .gate import CheckRequest, check  # noqa: F401
from .options import DEFAULTS, normalize, resolve_timezone  # noqa: F401
from .schema import validate  # noqa: F401
from .schemacompile import compile_schema  # noqa: F401

__all__ = [
    "check", "CheckRequest", "Verdict", "Issue", "StageResult", "Claim",
    "Contract", "OutputGuardError", "validate", "crosscheck", "contract_check",
    "infer_claims", "parse_claims", "compile_schema", "resolve_timezone",
    "check_amount", "parse_amount", "parse_date", "explain",
]


class Contract(dict):
    """A contract object is a plain mapping with a friendly name."""


def check_amount(text: str):
    from .korenum import parse_amount

    return parse_amount(text)


def parse_amount(text: str):
    return check_amount(text)


def parse_date(text: str, *, now=None):
    from . import dates
    from .options import normalize

    return dates.parse_date_value(text, normalize({"now": now} if now else None))


def explain(code: str):
    from .codes import explain as _explain

    return _explain(code)
