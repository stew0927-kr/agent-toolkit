"""installer.py 테스트 — 병합·백업·제거·doctor."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from agent_hooks import installer
from agent_hooks.installer import (
    FAIL,
    PASS,
    WARN,
    Check,
    InstallError,
    backup_file,
    build_hook_groups,
    count_our_groups,
    doctor,
    doctor_exit,
    entrypoint_path,
    find_hook_command,
    hook_command,
    install,
    is_our_group,
    matcher_matches,
    merge_settings,
    settings_path,
    config_path,
    strip_ours,
    uninstall,
)

USER_HOOK = {"type": "command", "command": "/usr/bin/true"}


class BaseCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.spath = settings_path(self.root)

    def write_settings(self, data) -> str:
        self.spath.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(data, indent=2) + "\n"
        self.spath.write_text(text, encoding="utf-8")
        return text

    def settings(self) -> dict:
        return json.loads(self.spath.read_text(encoding="utf-8"))


class CommandCase(unittest.TestCase):
    def test_hook_command_shape(self):
        cmd = hook_command("/usr/bin/python3", "pre-edit")
        self.assertIn("${CLAUDE_PROJECT_DIR}/.claude/hooks/agent_hooks_hook.py", cmd)
        self.assertTrue(cmd.endswith("run pre-edit"))
        self.assertTrue(cmd.startswith('"/usr/bin/python3"'))

    def test_windows_backslash_normalized(self):
        cmd = hook_command(r"C:\Python312\python.exe", "pre-bash")
        self.assertIn('"C:/Python312/python.exe"', cmd)

    def test_build_groups(self):
        groups = build_hook_groups("/usr/bin/python3")
        self.assertEqual(set(groups), {"SessionStart", "PreToolUse", "PostToolUse", "Stop"})
        self.assertEqual(len(groups["PreToolUse"]), 2)
        self.assertEqual(len(groups["PostToolUse"]), 2)
        self.assertEqual(groups["Stop"][0]["hooks"][0]["timeout"], 300)

    def test_matcher_matches(self):
        self.assertTrue(matcher_matches("", "Bash"))
        self.assertTrue(matcher_matches("*", "Bash"))
        self.assertTrue(matcher_matches("Bash|PowerShell", "PowerShell"))
        self.assertTrue(matcher_matches("Edit, Write", "Write"))
        self.assertFalse(matcher_matches("Edit|Write", "Bash"))
        self.assertTrue(matcher_matches("^Note", "NotebookEdit"))
        self.assertFalse(matcher_matches("^Note", "Edit"))


class MergeCase(BaseCase):
    def test_merge_fresh(self):
        merged, added = merge_settings({}, "/usr/bin/python3")
        self.assertEqual(added, 6)
        self.assertEqual(count_our_groups(merged), 6)
        self.assertNotIn("permissions", merged)

    def test_merge_preserves_user(self):
        existing = {
            "model": "opus",
            "permissions": {"allow": ["Bash(ls:*)"]},
            "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [USER_HOOK]}]},
        }
        merged, _ = merge_settings(existing, "/usr/bin/python3")
        self.assertEqual(merged["model"], "opus")
        self.assertEqual(merged["permissions"], {"allow": ["Bash(ls:*)"]})
        self.assertEqual(merged["hooks"]["PreToolUse"][0]["hooks"][0], USER_HOOK)
        self.assertEqual(len(merged["hooks"]["PreToolUse"]), 3)
        self.assertEqual(len(existing["hooks"]["PreToolUse"]), 1)  # 원본 불변

    def test_merge_idempotent(self):
        merged, _ = merge_settings({}, "/usr/bin/python3")
        again, _ = merge_settings(merged, "/usr/bin/python3")
        self.assertEqual(count_our_groups(again), 6)
        self.assertEqual(len(again["hooks"]["PreToolUse"]), 2)

    def test_merge_other_event_preserved(self):
        existing = {"hooks": {"Notification": [{"hooks": [USER_HOOK]}]}}
        merged, _ = merge_settings(existing, "/usr/bin/python3")
        self.assertEqual(merged["hooks"]["Notification"], [{"hooks": [USER_HOOK]}])

    def test_merge_bad_hooks_type(self):
        with self.assertRaises(InstallError):
            merge_settings({"hooks": []}, "/usr/bin/python3")

    def test_strip_ours(self):
        merged, _ = merge_settings({"hooks": {"PostToolUse": [{"hooks": [USER_HOOK]}]}}, "/usr/bin/python3")
        removed = strip_ours(merged)
        self.assertEqual(removed, 6)
        self.assertEqual(merged["hooks"], {"PostToolUse": [{"hooks": [USER_HOOK]}]})

    def test_strip_removes_empty_hooks(self):
        settings = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "x/agent_hooks_hook.py run stop-gate"}]}]}}
        strip_ours(settings)
        self.assertNotIn("hooks", settings)

    def test_is_our_group(self):
        self.assertTrue(is_our_group({"hooks": [{"command": "/a/agent_hooks_hook.py"}]}))
        self.assertFalse(is_our_group({"hooks": [USER_HOOK]}))
        self.assertFalse(is_our_group({"hooks": ["nope"]}))
        self.assertFalse(is_our_group("nope"))

    def test_find_hook_command_by_tool(self):
        merged, _ = merge_settings({}, "/usr/bin/python3")
        edit_cmd = find_hook_command(merged, "PreToolUse", "Edit")
        bash_cmd = find_hook_command(merged, "PreToolUse", "Bash")
        self.assertIn("pre-edit", edit_cmd)
        self.assertIn("pre-bash", bash_cmd)
        self.assertIn("read-track", find_hook_command(merged, "PostToolUse", "Read"))
        self.assertIsNone(find_hook_command(merged, "Notification", None))
        self.assertIsNone(find_hook_command({"--": 1}, "PreToolUse"))


class InstallCase(BaseCase):
    def test_fresh_install(self):
        report = install(self.root)
        self.assertTrue(self.spath.exists())
        self.assertTrue(entrypoint_path(self.root).exists())
        self.assertTrue(Path(report.config).exists())
        settings = self.settings()
        self.assertEqual(count_our_groups(settings), 6)
        cfg = json.loads(Path(report.config).read_text(encoding="utf-8"))
        self.assertEqual(cfg["profile"], "strict-dev")
        self.assertEqual(cfg["toolkit_root"], str(Path(installer.TOOLKIT_ROOT)))
        self.assertTrue(report.created_settings)

    def test_entrypoint_executable(self):
        install(self.root)
        ep = entrypoint_path(self.root)
        if os.name != "nt":
            self.assertTrue(ep.stat().st_mode & stat.S_IXUSR)
        text = ep.read_text(encoding="utf-8")
        self.assertIn("TOOLKIT_ROOT", text)
        self.assertIn("AGENT_HOOKS_CONFIG", text)

    def test_backup_and_preserve(self):
        original = self.write_settings(
            {"model": "opus", "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [USER_HOOK]}]}}
        )
        report = install(self.root)
        bak = Path(str(self.spath) + ".bak")
        self.assertTrue(bak.exists())
        self.assertEqual(bak.read_text(encoding="utf-8"), original)
        self.assertEqual(report.backup, str(bak))
        self.assertEqual(self.settings()["model"], "opus")

    def test_reinstall_keeps_original_backup(self):
        original = self.write_settings({"model": "opus"})
        install(self.root)
        install(self.root)
        self.assertEqual(Path(str(self.spath) + ".bak").read_text(encoding="utf-8"), original)
        self.assertEqual(count_our_groups(self.settings()), 6)

    def test_reinstall_board_not_duplicated(self):
        install(self.root)
        install(self.root)
        self.assertEqual(len(self.settings()["hooks"]["PreToolUse"]), 2)
        self.assertEqual(len(self.settings()["hooks"]["Stop"]), 1)

    def test_broken_settings_untouched(self):
        self.spath.parent.mkdir(parents=True)
        self.spath.write_text("{broken", encoding="utf-8")
        with self.assertRaises(InstallError):
            install(self.root)
        self.assertEqual(self.spath.read_text(encoding="utf-8"), "{broken")
        self.assertFalse(entrypoint_path(self.root).exists())

    def test_top_level_not_object(self):
        self.spath.parent.mkdir(parents=True)
        self.spath.write_text("[]", encoding="utf-8")
        with self.assertRaises(InstallError):
            install(self.root)
        self.assertEqual(self.spath.read_text(encoding="utf-8"), "[]")

    def test_dry_run_writes_nothing(self):
        report = install(self.root, dry_run=True)
        self.assertTrue(report.dry_run)
        self.assertFalse((self.root / ".claude").exists())

    def test_missing_target(self):
        with self.assertRaises(InstallError):
            install(self.root / "nope")

    def test_claude_is_a_file(self):
        (self.root / ".claude").write_text("not a dir", encoding="utf-8")
        with self.assertRaises(InstallError):
            install(self.root)

    def test_custom_python(self):
        install(self.root, python="/opt/py/bin/python3.12")
        settings = self.settings()
        cmd = find_hook_command(settings, "PreToolUse", "Bash")
        self.assertTrue(cmd.startswith('"/opt/py/bin/python3.12"'))

    def test_readonly_profile(self):
        report = install(self.root, profile="readonly-eval")
        cfg = json.loads(Path(report.config).read_text(encoding="utf-8"))
        self.assertEqual(cfg["edits"], "deny")
        self.assertEqual(cfg["bash"]["mode"], "allowlist")
        self.assertFalse(cfg["stop_gate"]["enabled"])

    def test_profile_change_requires_force(self):
        install(self.root, profile="readonly-eval")
        with self.assertRaises(InstallError):
            install(self.root, profile="strict-dev")
        report = install(self.root, profile="strict-dev", force=True)
        cfg = json.loads(Path(report.config).read_text(encoding="utf-8"))
        self.assertEqual(cfg["profile"], "strict-dev")

    def test_existing_config_kept(self):
        install(self.root)
        cfg_path = config_path(self.root)
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["paths"]["deny"] = ["**/vendor/**"]
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        report = install(self.root)
        self.assertEqual(report.config_status, "kept")
        kept = json.loads(cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(kept["paths"]["deny"], ["**/vendor/**"])

    def test_broken_config_requires_force(self):
        install(self.root)
        config_path(self.root).write_text("{oops", encoding="utf-8")
        with self.assertRaises(InstallError):
            install(self.root)
        install(self.root, force=True)
        json.loads(config_path(self.root).read_text(encoding="utf-8"))


class BackupCase(BaseCase):
    def test_backup_file_creates(self):
        path = self.root / "x.json"
        path.write_text("{}", encoding="utf-8")
        bak = backup_file(path)
        self.assertEqual(bak.read_text(encoding="utf-8"), "{}")

    def test_backup_not_refreshed_when_ours_present(self):
        path = self.root / "x.json"
        original = json.dumps({"hooks": {"Stop": [{"hooks": [{"command": "a/agent_hooks_hook.py"}]}]}})
        path.write_text(original, encoding="utf-8")
        backup_file(path)
        path.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"command": "b/agent_hooks_hook.py"}]}]}}), encoding="utf-8")
        backup_file(path)
        self.assertEqual(Path(str(path) + ".bak").read_text(encoding="utf-8"), original)

    def test_backup_refreshed_when_ours_absent(self):
        path = self.root / "x.json"
        path.write_text('{"a": 1}', encoding="utf-8")
        backup_file(path)
        path.write_text('{"a": 2}', encoding="utf-8")
        backup_file(path)
        self.assertEqual(Path(str(path) + ".bak").read_text(encoding="utf-8"), '{"a": 2}')

    def test_backup_missing_file(self):
        self.assertIsNone(backup_file(self.root / "nope.json"))


class UninstallCase(BaseCase):
    def test_uninstall_removes_only_ours(self):
        self.write_settings({"model": "opus", "hooks": {"Notification": [{"hooks": [USER_HOOK]}]}})
        install(self.root)
        report = uninstall(self.root)
        self.assertEqual(report.removed_groups, 6)
        settings = self.settings()
        self.assertEqual(settings["model"], "opus")
        self.assertEqual(settings["hooks"], {"Notification": [{"hooks": [USER_HOOK]}]})
        self.assertFalse(entrypoint_path(self.root).exists())

    def test_uninstall_restore_backup(self):
        original = self.write_settings({"model": "opus", "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [USER_HOOK]}]}})
        install(self.root)
        report = uninstall(self.root, restore_backup=True)
        self.assertTrue(report.restored)
        self.assertEqual(self.spath.read_text(encoding="utf-8"), original)

    def test_uninstall_restore_without_backup(self):
        install(self.root)
        self.assertFalse(Path(str(self.spath) + ".bak").exists())
        report = uninstall(self.root, restore_backup=True)
        self.assertFalse(report.restored)
        self.assertEqual(count_our_groups(self.settings()), 0)

    def test_uninstall_missing_settings(self):
        report = uninstall(self.root)
        self.assertTrue(report.settings_missing)

    def test_uninstall_purge(self):
        install(self.root)
        state_dir = Path(self.root) / ".claude" / "agent-hooks" / "state"
        state_dir.mkdir(parents=True)
        (state_dir / "s.json").write_text("{}", encoding="utf-8")
        report = uninstall(self.root, purge=True)
        self.assertFalse(config_path(self.root).exists())
        self.assertFalse(state_dir.exists())
        self.assertFalse(Path(str(self.spath) + ".bak").exists())
        self.assertTrue(report.purged)

    def test_uninstall_broken_settings(self):
        install(self.root)
        self.spath.write_text("{oops", encoding="utf-8")
        with self.assertRaises(InstallError):
            uninstall(self.root)
        self.assertEqual(self.spath.read_text(encoding="utf-8"), "{oops")


class DoctorCase(BaseCase):
    def test_fresh_install_passes(self):
        install(self.root)
        checks = doctor(self.root)
        statuses = {c.name: c.status for c in checks}
        self.assertEqual(statuses.get("settings"), PASS, installer.format_checks(checks))
        self.assertEqual(statuses.get("hooks"), PASS)
        self.assertEqual(statuses.get("probe-safe"), PASS, installer.format_checks(checks))
        self.assertEqual(statuses.get("probe-block"), PASS, installer.format_checks(checks))
        self.assertEqual(doctor_exit(checks), 0, installer.format_checks(checks))

    def test_missing_settings_fails(self):
        checks = doctor(self.root)
        self.assertEqual(doctor_exit(checks), 2)
        self.assertEqual({c.name: c.status for c in checks}["settings"], FAIL)

    def test_missing_entrypoint_fails(self):
        install(self.root)
        entrypoint_path(self.root).unlink()
        checks = doctor(self.root)
        self.assertEqual({c.name: c.status for c in checks}["entrypoint"], FAIL)
        self.assertEqual(doctor_exit(checks), 2)

    def test_broken_settings_fails(self):
        install(self.root)
        self.spath.write_text("{oops", encoding="utf-8")
        checks = doctor(self.root)
        self.assertEqual({c.name: c.status for c in checks}["settings"], FAIL)

    def test_hooks_removed_fails(self):
        install(self.root)
        settings = self.settings()
        strip_ours(settings)
        self.spath.write_text(json.dumps(settings), encoding="utf-8")
        checks = doctor(self.root)
        self.assertEqual({c.name: c.status for c in checks}["hooks"], FAIL)
        self.assertEqual(doctor_exit(checks), 2)

    def test_bad_interpreter_fails(self):
        install(self.root, python="/nonexistent/python9")
        checks = doctor(self.root)
        self.assertEqual({c.name: c.status for c in checks}["interpreter"], FAIL)

    def test_missing_config_fails(self):
        install(self.root)
        config_path(self.root).unlink()
        checks = doctor(self.root)
        self.assertEqual({c.name: c.status for c in checks}["config"], FAIL)

    def test_doctor_exit_precedence(self):
        self.assertEqual(doctor_exit([Check("a", PASS, "")]), 0)
        self.assertEqual(doctor_exit([Check("a", WARN, "")]), 10)
        self.assertEqual(doctor_exit([Check("a", PASS, ""), Check("b", WARN, ""), Check("c", FAIL, "")]), 2)
        self.assertEqual(doctor_exit([Check("a", PASS, ""), Check("b", WARN, "")]), 10)

    def test_doctor_skips_probe_without_command(self):
        install(self.root)
        settings = self.settings()
        for event in list(settings["hooks"]):
            settings["hooks"][event] = [g for g in settings["hooks"][event] if not is_our_group(g)]
        self.spath.write_text(json.dumps(settings), encoding="utf-8")
        checks = doctor(self.root)
        names = {c.name: c.status for c in checks}
        self.assertEqual(names["probe-safe"], FAIL)


if __name__ == "__main__":
    unittest.main()
