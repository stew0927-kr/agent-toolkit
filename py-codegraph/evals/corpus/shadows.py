"""Parameter shadowing must not bind the module-level parse."""

from app.util import parse


class Wrapper:
    def call(self, parse):
        return parse(1)

    def bare(self, value):
        return parse(value)
