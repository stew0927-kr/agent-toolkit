"""String annotations must produce annotation edges even under __future__."""

from __future__ import annotations

from app.core import Engine


def boot(engine: "Engine", items: "list[Engine]") -> "dict[str, Engine]":
    return {"engine": engine}
