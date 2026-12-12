"""duet-skill-sync: 로컬 규칙 → Duet-ready 스킬·붙여넣기 텍스트."""
__version__ = "0.1.0"
SCHEMA_CLI = "dss-cli/1"

from .errors import DssError                     # noqa: E402
from .parser import parse_surface                # noqa: E402
from .linter import load_rulepack, lint_surface  # noqa: E402
from .exporter import export                     # noqa: E402
from .bundler import build_bundle, verify_bundle  # noqa: E402
from .drift import evaluate_drift                # noqa: E402
from .ledger import open_ledger, initialize      # noqa: E402

__all__ = ["__version__", "SCHEMA_CLI", "DssError", "parse_surface", "load_rulepack",
           "lint_surface", "export", "build_bundle", "verify_bundle",
           "evaluate_drift", "open_ledger", "initialize"]
