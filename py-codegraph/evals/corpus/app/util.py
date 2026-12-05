"""공용 함수. 다른 모듈에도 같은 이름(parse)이 있어 이름 충돌 픽스처가 된다."""


def parse(value):
    return str(value).strip()


def foo_bar(value):
    return parse(value)
