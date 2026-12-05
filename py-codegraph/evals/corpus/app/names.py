"""star import와 모듈 별칭."""
from . import util as u
from .util import *


def star_use(v):
    return foo_bar(v)


def alias_use(v):
    return u.parse(v)
