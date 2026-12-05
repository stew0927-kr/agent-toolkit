"""try/except ImportError 조건부 임포트: 런타임 간선 두 개, 결속은 불확정."""
try:
    from .fast import speed
except ImportError:
    from .slow import speed


def run():
    return speed()
