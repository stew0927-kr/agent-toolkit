"""`__init__.py`에서의 level-1 상대 임포트 기준은 '이 패키지 자신'이다."""
from .inner import Thing

__all__ = ["Thing"]
