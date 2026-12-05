"""Framework adapters: command whitelist, exec plans, isolated execution (§8)."""

from . import base, json_fw, pytest_fw, unittest_fw

ADAPTERS = {
    "pytest": pytest_fw,
    "unittest": unittest_fw,
    "json": json_fw,
}


def adapter_for(framework):
    return ADAPTERS[framework]


__all__ = ["ADAPTERS", "adapter_for", "base", "pytest_fw", "unittest_fw", "json_fw"]
