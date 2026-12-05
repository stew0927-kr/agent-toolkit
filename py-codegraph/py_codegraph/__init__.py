"""py-codegraph: precomputed AST knowledge graph for Python source trees.

Public API (library use)::

    from py_codegraph import open_index, explore, cycles, affected, status
"""

from __future__ import annotations

__version__ = "0.1.0"
__all__ = ["__version__", "open_index", "explore", "cycles", "affected",
           "status"]

# Import the query submodules first so that this package's wrapper functions
# below win the name collision with the module attributes.  Importing a
# submodule sets ``py_codegraph.<name>`` to the module; defining the wrappers
# afterwards keeps ``py_codegraph.cycles(...)`` callable for library users.
from . import affected as _affected_module
from . import cycles as _cycles_module
from . import query as _query_module
from . import status as _status_module


def open_index(root=None, db=None, *, readonly=True):
    """Open an index for querying (see :class:`py_codegraph.query.Index`)."""
    return _query_module.open_index(root, db, readonly=readonly)


def explore(root=None, query: str = "", **kwargs):
    """Search the graph; convenience wrapper around ``Index.explore``."""
    index = open_index(root)
    try:
        return index.explore(query, **kwargs)
    finally:
        index.close()


def cycles(root=None, **kwargs):
    """Return the cycle report for the index at ``root``."""
    index = open_index(root)
    try:
        return index.cycles(**kwargs)
    finally:
        index.close()


def affected(root=None, targets=None, **kwargs):
    """Return the affected-set report for ``targets``."""
    index = open_index(root)
    try:
        return index.affected(list(targets or []), **kwargs)
    finally:
        index.close()


def status(root=None, **kwargs):
    """Return the status report for the index at ``root``."""
    return _status_module.status(root=root, **kwargs)


_ = (_cycles_module, _affected_module)
