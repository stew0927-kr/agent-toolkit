"""핵심 타입. 상대 임포트(level 1)와 메서드 호출."""
from __future__ import annotations

from .util import parse


class Engine:
    def __init__(self, name: str) -> None:
        self.name = name

    def start(self) -> str:
        return self._spin()

    def _spin(self) -> str:
        return parse(self.name)


def parse_path(p: str) -> str:
    return parse(p)
