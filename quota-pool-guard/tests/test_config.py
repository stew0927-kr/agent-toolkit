"""T-C01~T-C17 — `qpg.json` 로드·화이트리스트·기본값(§2.3)."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

import support
from support import LedgerTest  # noqa: F401  (재사용)

from quota_pool_guard.config import load_config, resolve_db_path
from quota_pool_guard.errors import ConfigError


def _load(folder: Path, data: dict | None = None, **kwargs):
    if data is not None:
        support.make_config(folder, data)
    return load_config(None, environ={"HOME": str(folder)}, cwd=folder, **kwargs)


def _code(data: dict | None, *, folder: Path) -> str:
    try:
        _load(folder, data)
    except ConfigError as exc:
        return exc.code
    raise AssertionError("ConfigError가 나지 않았습니다")


class ConfigTest(unittest.TestCase):
    def setUp(self) -> None:
        import tempfile

        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_c01_missing_file_uses_defaults_without_warning(self) -> None:
        config = load_config(None, environ={"HOME": str(self.tmp)}, cwd=self.tmp)
        self.assertEqual(config.display_tz, "Asia/Seoul")
        self.assertEqual(config.thresholds.guarded_remaining_ppm, 300_000)
        self.assertEqual(len(config.pools), 4)
        self.assertEqual(config.warnings, ())
        self.assertIsNone(config.config_path)

    def test_c02_explicit_missing_file(self) -> None:
        with self.assertRaises(ConfigError) as caught:
            load_config(self.tmp / "nope.json", environ={"HOME": str(self.tmp)}, cwd=self.tmp)
        self.assertEqual(caught.exception.code, "QPG-E201")

    def test_c03_broken_json(self) -> None:
        (self.tmp / "qpg.json").write_text('{"version":1,', encoding="utf-8", newline="\n")
        with self.assertRaises(ConfigError) as caught:
            _load(self.tmp)
        self.assertEqual(caught.exception.code, "QPG-E202")

    def test_c04_unknown_key(self) -> None:
        self.assertEqual(_code({"version": 1, "nope": 1}, folder=self.tmp), "QPG-E203")

    def test_c05_string_for_int(self) -> None:
        self.assertEqual(
            _code({"version": 1, "busy_timeout_ms": "5000"}, folder=self.tmp), "QPG-E204"
        )

    def test_c06_bool_required(self) -> None:
        self.assertEqual(
            _code({"version": 1, "pools": {"cc-headless": {"enabled": 1}}}, folder=self.tmp),
            "QPG-E204",
        )

    def test_c07_out_of_range(self) -> None:
        self.assertEqual(
            _code({"version": 1, "snapshot_max_age_sec": 10}, folder=self.tmp), "QPG-E205"
        )

    def test_c08_threshold_order(self) -> None:
        self.assertEqual(
            _code(
                {"version": 1, "thresholds": {"guarded_remaining_ppm": 100_000,
                                              "tight_remaining_ppm": 200_000}},
                folder=self.tmp,
            ),
            "QPG-E209",
        )

    def test_c09_weight_sum_over_full(self) -> None:
        self.assertEqual(
            _code(
                {"version": 1, "pools": {
                    "cc-interactive": {"weight_ppm": 500_000},
                    "cc-headless": {"weight_ppm": 300_000},
                    "duet-brief": {"weight_ppm": 200_000},
                    "duet-routine": {"weight_ppm": 100_000},
                }},
                folder=self.tmp,
            ),
            "QPG-E210",
        )

    def test_c10_version_two(self) -> None:
        self.assertEqual(_code({"version": 2}, folder=self.tmp), "QPG-E213")

    def test_c11_routine_tool_pool_mismatch(self) -> None:
        self.assertEqual(
            _code(
                {"version": 1, "routines": [
                    {"id": "x", "pool": "duet-brief", "tool": "cc-headless"}
                ]},
                folder=self.tmp,
            ),
            "QPG-E207",
        )

    def test_c12_duplicate_routine_id(self) -> None:
        self.assertEqual(
            _code(
                {"version": 1, "routines": [
                    {"id": "x", "pool": "duet-brief", "tool": "duet"},
                    {"id": "x", "pool": "duet-routine", "tool": "duet"},
                ]},
                folder=self.tmp,
            ),
            "QPG-E208",
        )

    def test_c13_db_path_relative_to_config(self) -> None:
        config = _load(self.tmp, {"version": 1, "db_path": "data/q.db"})
        self.assertEqual(config.db_path, (self.tmp / "data" / "q.db").resolve())

    def test_c14_db_precedence(self) -> None:
        config = _load(self.tmp, {"version": 1, "db_path": "cfg.db"})
        explicit = resolve_db_path(config, "A.db", {"QPG_DB": "B.db"})
        env_only = resolve_db_path(config, None, {"QPG_DB": "B.db"})
        config_only = resolve_db_path(config, None, {})
        self.assertEqual(explicit.name, "A.db")
        self.assertEqual(env_only.name, "B.db")
        self.assertEqual(config_only.name, "cfg.db")

    def test_c15_duplicate_priority(self) -> None:
        self.assertEqual(
            _code(
                {"version": 1, "pools": {
                    "cc-interactive": {"priority": 1},
                    "cc-headless": {"priority": 1},
                    "duet-brief": {"priority": 2},
                    "duet-routine": {"priority": 3},
                }},
                folder=self.tmp,
            ),
            "QPG-E214",
        )

    def test_c16_reserve_only_interactive(self) -> None:
        self.assertEqual(
            _code(
                {"version": 1, "pools": {"cc-headless": {"reserve_ppm": 1000}}},
                folder=self.tmp,
            ),
            "QPG-E215",
        )

    def test_c17_default_applied_warns(self) -> None:
        config = _load(self.tmp, {"version": 1, "policy": {"max_hold_minutes": 600, "default_hold_minutes": 100, "policy_hold_minutes": 300}})
        self.assertEqual(config.policy.hobble_factor_ppm, 1_110_000)
        self.assertIn("QPG-W016", config.warnings)


if __name__ == "__main__":
    unittest.main()
