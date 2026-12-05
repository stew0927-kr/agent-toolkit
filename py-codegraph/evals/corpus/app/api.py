"""`from . import Engine` — __init__ re-export를 한 번 더 거치는 소비자."""
from . import Engine


def boot():
    return Engine("boot")
