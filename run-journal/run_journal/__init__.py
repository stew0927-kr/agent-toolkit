"""run-journal — a durable run journal for unattended jobs.

The journal does not make an external effect exactly-once.  It leaves the
evidence you need in order not to repeat it: which generation ran, whether an
intent was reserved, and what is still unknown.
"""

from __future__ import annotations

from .journal import Journal
from .models import Step

__version__ = "1.0.0"
__all__ = ["Journal", "Step", "__version__"]
