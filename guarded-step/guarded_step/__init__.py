"""guarded-step: one unattended external call, wrapped in three guards."""

from __future__ import annotations

__version__ = "0.1.0"

from .api import StepResult, run  # noqa: E402,F401

__all__ = ["StepResult", "run", "__version__"]
