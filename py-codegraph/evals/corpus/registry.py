"""Callback registry: references, not calls, link these names."""

from app.util import parse

HANDLERS = {"parse": parse}


def dispatch(key, value):
    return HANDLERS[key](value)
