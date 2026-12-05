"""typing_only를 런타임으로 임포트하는 쪽. 런타임 순환은 한 방향뿐이다."""
from .typing_only import use_b


class BThing:
    pass


def call_use_b():
    return use_b(None)
