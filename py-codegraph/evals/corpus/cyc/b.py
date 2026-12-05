"""The other half of the runtime import cycle."""

import cyc.a


def b_entry():
    return cyc.a.a_entry()
