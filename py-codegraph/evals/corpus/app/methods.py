"""메서드 호출 / 클래스 스코프 / 파라미터 섀도잉 픽스처."""
from .util import parse


class Service:
    def save(self):
        return self._write()

    def _write(self):
        return "ok"

    @staticmethod
    def build():
        return Service()

    @classmethod
    def create(cls):
        return cls()


def run_service():
    s = Service()
    return s.save()


def report():
    return "module-level"


class Reporter:
    def report(self):
        return "method"

    def use(self):
        # 파이썬에서 메서드 안의 맨 이름은 클래스 속성이 아니라 모듈 전역을 본다.
        return report()


class Shadow:
    def run(self, parse):
        # 파라미터가 모듈 전역 parse를 가린다. util.parse 호출로 기록하면 오탐.
        return parse(1)
