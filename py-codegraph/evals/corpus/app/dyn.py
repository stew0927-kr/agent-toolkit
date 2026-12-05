"""동적 호출 픽스처: getattr / dict 값 / importlib / partial / map 콜백."""
import importlib
from functools import partial

from . import util


def dispatch(name):
    return getattr(util, name)(1)


def _registry():
    return {"run": util.parse}


def run_registry(key):
    return _registry()[key]("x")


def deferred():
    return importlib.import_module(".util", __package__).parse("y")


def via_partial():
    fn = partial(util.parse, 2)
    return fn()


def via_map(items):
    return list(map(util.parse, items))


def via_lambda(fn):
    return (lambda: fn(3))()
