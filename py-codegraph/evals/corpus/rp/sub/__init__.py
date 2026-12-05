"""Nested package: `from . import inner` where inner is a module file."""

from . import inner

__all__ = ["inner"]
