"""level-3(...util) 상대 임포트: app.sub.deeper.leaf -> app.util."""
from ...util import parse


def leaf_parse(v):
    return parse(v)
