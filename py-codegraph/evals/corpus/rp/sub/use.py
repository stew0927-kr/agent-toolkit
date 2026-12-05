"""Consumer of the nested re-export."""

from . import inner


def use_inner(value):
    return inner.helper(value)
