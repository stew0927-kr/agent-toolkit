"""Frozen corpus consumer: exercises the reexport chain from a test module."""

from app import Engine
from app.util import parse


def test_engine_round_trip():
    """Build an Engine through the package reexport and parse a value."""
    engine = Engine("frozen")
    return parse(engine.name)
