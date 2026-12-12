import ast
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import support
from cc_fire_bridge import paths
from cc_fire_bridge.errors import CfbError
from cc_fire_bridge.text import atomic_write_text

PKG = Path(__file__).resolve().parent.parent / "cc_fire_bridge"
SOURCES = sorted(PKG.glob("*.py"))

ALLOWED = {
    "models": {"errors"},
    "errors": set(),
    "text": {"errors"},
    "money": {"errors"},
    "tomlsubset": {"errors", "text"},
    "paths": {"errors", "models", "text"},
    "config": {"errors", "money", "paths", "text", "tomlsubset"},
    "task": {"errors", "money", "models", "text"},
    "prompt": {"errors", "money", "models", "text"},
    "_ddl": set(),
    "ledger": {"_ddl", "errors", "models", "paths", "task", "text"},
    "budget": {"errors", "money", "models", "text"},
    "journal": {"errors"},
    "gate": {"budget", "config", "errors", "journal", "ledger", "models",
             "prompt", "task", "text"},
    "executor": {"config", "errors", "models", "text"},
    "collect": {"config", "errors", "executor", "journal", "ledger", "money",
                "models", "paths", "task", "text"},
    "reconcile": {"collect", "config", "errors", "ledger", "models", "task",
                  "text"},
    "report": {"config", "errors", "ledger", "models", "money", "paths"},
    "doctor": {"budget", "config", "errors", "executor", "ledger", "models",
               "paths"},
    "selftest": {"config", "errors", "journal", "ledger", "models", "prompt",
                 "task", "text"},
}


def imports_of(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules = set()
    top_level = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top_level.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                if node.module:
                    modules.add(node.module.split(".")[0])
                else:
                    for alias in node.names:
                        modules.add(alias.name)
            elif node.module:
                top_level.add(node.module.split(".")[0])
    return modules, top_level


class PortabilityTests(unittest.TestCase):
    def test_pp01_import_layers(self):
        violations = []
        for source in SOURCES:
            name = source.stem
            if name in ("cli", "__init__", "__main__"):
                continue
            internal, _top = imports_of(source)
            allowed = ALLOWED.get(name)
            self.assertIsNotNone(allowed, name)
            extra = internal - allowed - {"__future__"}
            if extra:
                violations.append(f"{name} -> {sorted(extra)}")
        self.assertEqual(violations, [])

    def test_pp02_no_third_party(self):
        allowed = set(sys.stdlib_module_names)
        offenders = []
        for source in SOURCES:
            _internal, top = imports_of(source)
            for module in top:
                if module in allowed or module.startswith("cc_fire_bridge"):
                    continue
                offenders.append(f"{source.name}: {module}")
        self.assertEqual(offenders, [])

    def test_pp03_no_tomllib(self):
        for source in SOURCES:
            tree = ast.parse(source.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                modules = []
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    modules = [node.module or ""]
                for module in modules:
                    self.assertFalse(module.startswith("tomllib"), source.name)

    def test_pp04_lf_newlines(self):
        for source in SOURCES:
            self.assertNotIn(b"\r\n", source.read_bytes(), source.name)

    def test_pp05_utf8_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "한글.txt"
            atomic_write_text(path, "값 한글\n")
            self.assertEqual(path.read_text(encoding="utf-8"), "값 한글\n")

    def test_pp06_83_short_name(self):
        with mock.patch("os.path.normcase", side_effect=str.lower):
            self.assertEqual(paths.root_id(Path("/TMP/Runner~1")),
                             paths.root_id(Path("/tmp/runner~1")))

    def test_pp07_launchers_exist(self):
        root = PKG.parent
        self.assertTrue((root / "bin" / "cc-fire-bridge").is_file())
        self.assertTrue((root / "bin" / "cc-fire-bridge.cmd").is_file())

    def test_pp08_posix_exec_bit(self):
        if os.name == "nt":
            self.skipTest("POSIX 실행 비트 전용")
        mode = (PKG.parent / "bin" / "cc-fire-bridge").stat().st_mode
        self.assertTrue(mode & stat.S_IXUSR)

    def test_pp09_no_os_sep_join(self):
        for source in SOURCES:
            text = source.read_text(encoding="utf-8")
            self.assertNotIn("+ os.sep +", text, source.name)
            self.assertNotIn("os.sep.join", text, source.name)

    def test_pp10_no_shell_true(self):
        for source in SOURCES:
            self.assertNotIn("shell=True", source.read_text(encoding="utf-8"),
                             source.name)

    def test_pp11_money_no_float(self):
        self.assertNotIn("float(",
                         (PKG / "money.py").read_text(encoding="utf-8"))

    def test_pp12_no_datetime_now(self):
        for source in SOURCES:
            self.assertNotIn("datetime.now",
                             source.read_text(encoding="utf-8"), source.name)

    def test_pp13_windows_taskkill(self):
        self.assertIn("taskkill", (PKG / "executor.py").read_text(encoding="utf-8"))

    def test_pp14_long_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            long_name = "a" * 1200
            with self.assertRaises(CfbError) as ctx:
                paths.check_out_path(Path(tmp) / long_name)
            self.assertEqual(ctx.exception.code, "CFB-E110")

    def test_pp15_korean_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = support.make_root(base, name="레포")
            cfg = support.write_config(repo,
                                       path=base / "설정" / "bridge.toml",
                                       ledger_dir=base / "원장")
            support.init_ledger(cfg)
            task = support.make_task(base / "작업.json", title="한글 제목 작업",
                                     prompt="한글 프롬프트")
            result = support.run_cli(["--config", str(cfg), "plan", "--task",
                                      str(task), "--json"])
            self.assertEqual(result.code, 0, result.err)

    def test_pp16_crlf_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = support.make_root(Path(tmp))
            cfg = support.write_config(repo)
            raw = cfg.read_text(encoding="utf-8").replace("\n", "\r\n")
            cfg.write_bytes(raw.encode("utf-8"))
            from cc_fire_bridge.config import load_config
            config = load_config(cfg)
            self.assertEqual(config.bridge.version, 1)

    def test_pp17_no_executescript(self):
        for source in SOURCES:
            tree = ast.parse(source.read_text(encoding="utf-8"))
            names = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute):
                    names.add(node.attr)
                elif isinstance(node, ast.Name):
                    names.add(node.id)
            self.assertNotIn("executescript", names, source.name)

    def test_pp18_no_float_arith(self):
        for name in ("money.py", "collect.py"):
            self.assertNotIn("float(", (PKG / name).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
