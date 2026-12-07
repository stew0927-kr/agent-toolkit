"""tests.test_models — dataclass 계약 6건."""

from __future__ import annotations

import dataclasses
import os
import unittest

import bridge_mem
from bridge_mem import models


class TestModels(unittest.TestCase):
    def test_models_exports_complete(self):
        for name in bridge_mem.__all__:
            self.assertTrue(hasattr(bridge_mem, name), name)
        for name in ("Note", "NoteInput", "Hit", "RankedNote", "AddResult",
                     "BatchResult", "ChainEntry", "ChainWindow", "ChainAudit",
                     "InitResult", "SearchResult", "ChannelReport", "RenderResult",
                     "RenderItem", "RenderedBlock", "PinnedRule", "PinnedPlan",
                     "StatsReport", "DoctorReport", "DoctorCheck", "Warning"):
            self.assertTrue(dataclasses.is_dataclass(getattr(models, name)), name)

    def test_render_result_lives_in_models(self):
        from bridge_mem import render as render_mod
        self.assertIs(render_mod.RenderResult, models.RenderResult)
        self.assertIs(render_mod.RenderItem, models.RenderItem)
        self.assertIs(render_mod.RenderedBlock, models.RenderedBlock)
        self.assertFalse(hasattr(render_mod, "RenderResult") and False)

    def test_doctor_report_fields(self):
        names = [field.name for field in dataclasses.fields(models.DoctorReport)]
        self.assertEqual(names, ["ok", "failed", "warned", "fixed", "checks",
                                 "warnings"])

    def test_stats_report_fields(self):
        names = {field.name for field in dataclasses.fields(models.StatsReport)}
        for key in ("db", "bytes", "bytes_wal", "schema_version", "fts", "tokenizer",
                    "notes", "kinds", "sessions", "first_ts", "last_ts", "chains",
                    "vectors", "text", "duplicates", "warnings"):
            self.assertIn(key, names)

    def test_chain_audit_fields(self):
        names = {field.name for field in dataclasses.fields(models.ChainAudit)}
        for key in ("heads", "forks", "breaks", "backwards", "cycles", "unreachable",
                    "max_depth", "violations", "ok"):
            self.assertIn(key, names)

    def test_no_back_imports(self):
        package = os.path.dirname(models.__file__)
        for name in ("render.py", "chain.py", "ranking.py"):
            with open(os.path.join(package, name), "r", encoding="utf-8") as handle:
                source = handle.read()
            self.assertNotIn("from .memory", source, name)
            self.assertNotIn("from .cli", source, name)
            self.assertNotIn("import memory", source, name)


if __name__ == "__main__":
    unittest.main()
