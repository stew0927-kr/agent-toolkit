"""level-2 상대 임포트(..core)와 '패키지에서 서브모듈 가져오기'(.. import util as u)."""
from ..core import Engine
from .. import util as u


class Thing:
    def wrap(self, name):
        return Engine(name)

    def clean(self, v):
        return u.parse(v)
