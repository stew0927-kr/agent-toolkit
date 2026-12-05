"""Real runtime import cycle used by the cycles golden."""

import cyc.b


def a_entry():
    return cyc.b.b_entry()
