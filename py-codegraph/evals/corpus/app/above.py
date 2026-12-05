"""최상위를 넘어가는 상대 임포트: 런타임에는 ImportError, 인덱서는 unresolved로 기록해야 한다."""
from .. import nothing


def nope():
    return nothing
