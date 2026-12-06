"""guards.py 테스트 — 편집·Bash·사후 검증·완료 게이트."""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from agent_hooks import guards
from agent_hooks.config import Config
from agent_hooks.guards import (
    ALLOW,
    DENY,
    WARN,
    Decision,
    edit_content,
    edit_path,
    find_secrets,
    fs_path,
    post_edit,
    pre_bash,
    pre_edit,
    stop_gate,
)
from agent_hooks.globs import normalize_path
from agent_hooks.state import SessionState


def cfg(profile: str = "strict-dev", root: str = "/proj", **overrides) -> Config:
    data = {"profile": profile}
    data.update(overrides)
    return Config.from_dict(data, project_root=root)


class Project:
    """임시 프로젝트 디렉터리."""

    def __init__(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name

    def path(self, name: str) -> str:
        p = os.path.join(self.root, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        return p

    def write(self, name: str, text: str, encoding: str = "utf-8") -> str:
        p = self.path(name)
        Path(p).write_bytes(text.encode(encoding))
        return p

    def close(self):
        self._tmp.cleanup()


def payload_for(path: str, tool: str = "Write", cwd: str | None = None, **ti) -> dict:
    tool_input = {"file_path": path}
    tool_input.update(ti)
    return {"tool_name": tool, "tool_input": tool_input, "cwd": cwd or os.getcwd()}


class DecisionCase(unittest.TestCase):
    def test_helpers(self):
        self.assertEqual(Decision.allow().action, ALLOW)
        self.assertEqual(Decision.warn("x").action, WARN)
        d = Decision.deny("a", "r", details={"k": 1})
        self.assertTrue(d.blocked)
        self.assertEqual(d.message(), "a")

    def test_message_truncates(self):
        d = Decision.deny("x" * 5000)
        self.assertEqual(len(d.message(limit=4000)), 4000)


class ExtractionCase(unittest.TestCase):
    def test_path_variants(self):
        self.assertEqual(edit_path({"tool_input": {"file_path": "/a"}}), "/a")
        self.assertEqual(edit_path({"tool_input": {"notebook_path": "/n"}}), "/n")
        self.assertIsNone(edit_path({"tool_input": {}}))

    def test_content_variants(self):
        self.assertEqual(edit_content({"tool_input": {"content": "x"}}), "x")
        self.assertEqual(edit_content({"tool_input": {"new_source": "y"}}), "y")
        self.assertEqual(
            edit_content({"tool_input": {"edits": [{"new_string": "a"}, {"new_string": "b"}]}}),
            "a\nb",
        )
        self.assertEqual(edit_content({"tool_input": {"new_string": "z"}}), "z")
        self.assertIsNone(edit_content({"tool_input": {}}))

    def test_fs_path_relative(self):
        self.assertEqual(fs_path("a/b.py", "/tmp/x"), os.path.normpath(os.path.join("/tmp/x", "a/b.py")))

    def test_fs_path_windows_on_posix(self):
        if os.name != "nt":
            self.assertIsNone(fs_path(r"C:\x\a.py"))

    def test_secrets(self):
        high, generic = find_secrets("key = 'AKIAABCDEFGHIJKLMNOP'")
        self.assertIn("aws-access-key", high)
        self.assertEqual(generic, [])
        high, generic = find_secrets('password = "s3cr3tpassword123"')
        self.assertEqual(high, [])
        self.assertEqual(generic, ["credential-assignment"])
        high, generic = find_secrets('api_key = "your-api-key-here"')
        self.assertEqual((high, generic), ([], []))
        high, _ = find_secrets("-----BEGIN RSA PRIVATE KEY-----")
        self.assertIn("private-key", high)


class PreEditCase(unittest.TestCase):
    def setUp(self):
        self.p = Project()
        self.addCleanup(self.p.close)
        self.root = self.p.root
        self.cfg = cfg(root=self.root)
        self.state = SessionState()

    def read(self, path: str):
        key = normalize_path(path, cwd=self.root, real=True)
        st = os.stat(path)
        self.state.record_read(key, size=st.st_size, mtime_ns=st.st_mtime_ns)

    def test_unread_existing_file_denied(self):
        f = self.p.write("src/app.py", "x = 1\n")
        d = pre_edit(payload_for(f, content="x = 2\n", cwd=self.root), self.cfg, self.state)
        self.assertEqual(d.action, DENY)
        self.assertIn("읽기 선행", d.message())

    def test_read_then_edit_allowed(self):
        f = self.p.write("src/app.py", "x = 1\n")
        self.read(f)
        d = pre_edit(payload_for(f, content="x = 2\n", cwd=self.root), self.cfg, self.state)
        self.assertEqual(d.action, ALLOW, d.message())

    def test_edit_tool_with_new_string(self):
        f = self.p.write("src/app.py", "x = 1\n")
        self.read(f)
        payload = payload_for(f, tool="Edit", cwd=self.root, old_string="1", new_string="2")
        self.assertEqual(pre_edit(payload, self.cfg, self.state).action, ALLOW)

    def test_new_file_allowed(self):
        f = self.p.path("src/new.py")
        d = pre_edit(payload_for(f, content="print(1)\n", cwd=self.root), self.cfg, self.state)
        self.assertEqual(d.action, ALLOW, d.message())

    def test_new_file_disallowed_by_option(self):
        c = cfg(root=self.root, read_first={"allow_new_files": False})
        f = self.p.path("src/new.py")
        d = pre_edit(payload_for(f, content="print(1)\n", cwd=self.root), c, self.state)
        self.assertEqual(d.action, DENY)
        self.assertIn("새 파일", d.message())

    def test_read_first_disabled(self):
        c = cfg(root=self.root, read_first={"enabled": False})
        f = self.p.write("src/app.py", "x = 1\n")
        d = pre_edit(payload_for(f, content="y\n", cwd=self.root), c, self.state)
        self.assertEqual(d.action, ALLOW)

    def test_no_state_means_unread(self):
        f = self.p.write("src/app.py", "x = 1\n")
        d = pre_edit(payload_for(f, content="y\n", cwd=self.root), self.cfg, None)
        self.assertEqual(d.action, DENY)

    def test_require_fresh(self):
        c = cfg(root=self.root, read_first={"require_fresh": True})
        f = self.p.write("src/app.py", "x = 1\n")
        self.read(f)
        time.sleep(0.01)
        Path(f).write_text("x = 1\ny = 2\n", encoding="utf-8")
        d = pre_edit(payload_for(f, content="z\n", cwd=self.root), c, self.state)
        self.assertEqual(d.action, DENY)
        self.assertIn("바뀌었", d.message())

    def test_exempt_skips_read_first(self):
        c = cfg(root=self.root, read_first={"exempt": ["**/*.lock"]})
        f = self.p.write("poetry.lock", "x\n")
        d = pre_edit(payload_for(f, content="y\n", cwd=self.root), c, self.state)
        self.assertEqual(d.action, ALLOW)

    def test_deny_path(self):
        c = cfg(root=self.root, paths={"deny": ["**/.env"]})
        f = self.p.write(".env", "A=1\n")
        d = pre_edit(payload_for(f, content="A=2\n", cwd=self.root), c, self.state)
        self.assertEqual(d.action, DENY)
        self.assertIn("금지 경로", d.message())

    def test_allow_paths_restrict(self):
        c = cfg(root=self.root, paths={"allow": ["src/**"], "deny": []})
        f = self.p.write("README.md", "hi\n")
        d = pre_edit(payload_for(f, content="bye\n", cwd=self.root), c, self.state)
        self.assertEqual(d.action, DENY)
        self.assertIn("허용된 경로 밖", d.message())

    def test_allow_paths_match(self):
        c = cfg(root=self.root, paths={"allow": ["src/**"], "deny": []})
        f = self.p.write("src/a.py", "hi\n")
        self.read(f)
        self.assertEqual(pre_edit(payload_for(f, content="bye\n", cwd=self.root), c, self.state).action, ALLOW)

    def test_default_deny_ssh(self):
        f = self.p.write(".ssh/config", "Host *\n")
        d = pre_edit(payload_for(f, content="x\n", cwd=self.root), self.cfg, self.state)
        self.assertEqual(d.action, DENY)

    def test_readonly_profile_blocks_everything(self):
        c = cfg(profile="readonly-eval", root=self.root)
        f = self.p.write("src/a.py", "x\n")
        d = pre_edit(payload_for(f, content="y\n", cwd=self.root), c, self.state)
        self.assertEqual(d.action, DENY)
        self.assertIn("읽기 전용", d.message())

    def test_bom_warn(self):
        f = self.p.path("src/new.py")
        d = pre_edit(payload_for(f, content="\ufeffx = 1\n", cwd=self.root), self.cfg, self.state)
        self.assertEqual(d.action, WARN)
        self.assertIn("BOM", d.message())

    def test_bom_off(self):
        c = cfg(root=self.root, content={"bom": "off"})
        f = self.p.path("src/new.py")
        self.assertEqual(pre_edit(payload_for(f, content="\ufeffx\n", cwd=self.root), c, self.state).action, ALLOW)

    def test_nul_denied(self):
        f = self.p.path("src/new.bin")
        d = pre_edit(payload_for(f, content="a\x00b", cwd=self.root), self.cfg, self.state)
        self.assertEqual(d.action, DENY)
        self.assertIn("NUL", d.message())

    def test_surrogate_denied(self):
        f = self.p.path("src/new.txt")
        d = pre_edit(payload_for(f, content="\ud800", cwd=self.root), self.cfg, self.state)
        self.assertEqual(d.action, DENY)

    def test_secret_high_denied(self):
        f = self.p.path("src/config.py")
        d = pre_edit(payload_for(f, content="KEY='AKIAABCDEFGHIJKLMNOP'", cwd=self.root), self.cfg, self.state)
        self.assertEqual(d.action, DENY)
        self.assertIn("시크릿", d.message())
        self.assertNotIn("AKIAABCDEFGHIJKLMNOP", d.message())

    def test_secret_generic_warn(self):
        f = self.p.path("src/config.py")
        d = pre_edit(payload_for(f, content='password = "s3cr3tpassword123"', cwd=self.root), self.cfg, self.state)
        self.assertEqual(d.action, WARN)
        self.assertIn("자격 증명", d.message())

    def test_secret_off(self):
        c = cfg(root=self.root, content={"secrets": "off", "secrets_generic": "off"})
        f = self.p.path("src/config.py")
        d = pre_edit(payload_for(f, content="KEY='AKIAABCDEFGHIJKLMNOP'", cwd=self.root), c, self.state)
        self.assertEqual(d.action, ALLOW)

    def test_existing_cp949_denied(self):
        c = cfg(root=self.root, read_first={"enabled": False})
        f = self.p.write("src/legacy.py", "# 한글\ndef f():\n    return 1\n", encoding="cp949")
        d = pre_edit(payload_for(f, content="# x\n", cwd=self.root), c, self.state)
        self.assertEqual(d.action, DENY)
        self.assertIn("UTF-8", d.message())
        self.assertIn("cp949", d.message())

    def test_existing_utf8_ok(self):
        c = cfg(root=self.root, read_first={"enabled": False})
        f = self.p.write("src/ok.py", "# 한글\n")
        self.assertEqual(pre_edit(payload_for(f, content="# x\n", cwd=self.root), c, self.state).action, ALLOW)

    def test_no_path_warns(self):
        d = pre_edit({"tool_name": "Write", "tool_input": {}}, self.cfg, self.state)
        self.assertEqual(d.action, WARN)

    def test_size_warn(self):
        c = cfg(root=self.root, content={"max_bytes": 10})
        f = self.p.path("src/big.txt")
        d = pre_edit(payload_for(f, content="x" * 11, cwd=self.root), c, self.state)
        self.assertEqual(d.action, WARN)
        self.assertIn("상한", d.message())


class PreBashCase(unittest.TestCase):
    def setUp(self):
        self.cfg = cfg()

    def bash(self, command: str, config: Config | None = None) -> Decision:
        return pre_bash({"tool_name": "Bash", "tool_input": {"command": command}}, config or self.cfg)

    def test_rm_root(self):
        for cmd in ("rm -rf /", "rm -rf ~", "sudo rm -rf /usr", "rm -fr /", "rm --recursive --force /"):
            self.assertEqual(self.bash(cmd).action, DENY, cmd)

    def test_rm_local_allowed(self):
        for cmd in ("rm -rf ./build", "rm -f ./tmp.txt", "rm -rf node_modules"):
            self.assertEqual(self.bash(cmd).action, ALLOW, cmd)

    def test_rm_glob_warn(self):
        self.assertEqual(self.bash("rm -rf *").action, WARN)

    def test_force_push(self):
        self.assertEqual(self.bash("git push --force origin main").action, DENY)
        self.assertEqual(self.bash("git push -f origin main").action, DENY)
        self.assertEqual(self.bash("git push origin main -f").action, DENY)

    def test_force_with_lease_allowed(self):
        self.assertEqual(self.bash("git push --force-with-lease origin main").action, ALLOW)

    def test_reset_hard(self):
        self.assertEqual(self.bash("git reset --hard HEAD~1").action, DENY)

    def test_git_clean(self):
        self.assertEqual(self.bash("git clean -fdx").action, DENY)

    def test_pipe_to_shell(self):
        for cmd in (
            "curl -sL https://x.sh | sh",
            "curl https://x.sh | sudo bash",
            "wget -qO- https://x | python3",
            "curl -s https://x | grep sh | sh",
            "curl -s https://x | tee /tmp/x | bash",
        ):
            self.assertEqual(self.bash(cmd).action, DENY, cmd)

    def test_dd_and_mkfs(self):
        self.assertEqual(self.bash("dd if=/dev/zero of=/dev/sda bs=1M").action, DENY)
        self.assertEqual(self.bash("mkfs.ext4 /dev/sdb1").action, DENY)

    def test_sql_drop_truncate(self):
        self.assertEqual(self.bash("psql -c 'DROP TABLE users'").action, DENY)
        self.assertEqual(self.bash("psql -c 'TRUNCATE TABLE users'").action, DENY)

    def test_delete_without_where(self):
        self.assertEqual(self.bash("psql -c 'DELETE FROM users;'").action, DENY)
        self.assertEqual(self.bash("psql -c 'DELETE FROM users'").action, DENY)

    def test_delete_with_where_allowed(self):
        self.assertEqual(self.bash("psql -c 'DELETE FROM users WHERE id = 1;'").action, ALLOW)

    def test_update_without_where_warn(self):
        self.assertEqual(self.bash("psql -c 'UPDATE users SET active = false;'").action, WARN)

    def test_safe_commands(self):
        for cmd in ("npm test", "pytest -q", "git status", "ls -la", "python -m unittest"):
            self.assertEqual(self.bash(cmd).action, ALLOW, cmd)

    def test_fork_bomb(self):
        self.assertEqual(self.bash(":(){ :|:& };:").action, DENY)

    def test_sudo_warn(self):
        self.assertEqual(self.bash("sudo apt-get install jq").action, WARN)

    def test_chmod_warn(self):
        self.assertEqual(self.bash("chmod -R 777 ./data").action, WARN)

    def test_extra_block(self):
        c = cfg(bash={"extra_block": [r"\bnpm\s+publish\b"]})
        self.assertEqual(self.bash("npm publish --access public", c).action, DENY)

    def test_explicit_allow(self):
        c = cfg(bash={"allow": [r"^git push --force-with-lease"]})
        self.assertEqual(self.bash("git push --force-with-lease origin main", c).action, ALLOW)

    def test_empty_command(self):
        self.assertEqual(self.bash("").action, ALLOW)
        self.assertEqual(self.bash("   ").action, ALLOW)

    def test_readonly_allowlist(self):
        c = cfg(profile="readonly-eval")
        self.assertEqual(self.bash("ls -la", c).action, ALLOW)
        self.assertEqual(self.bash("cat README.md", c).action, ALLOW)
        self.assertEqual(self.bash("git diff --stat", c).action, ALLOW)
        self.assertEqual(self.bash("grep -rn TODO src", c).action, ALLOW)
        self.assertEqual(self.bash("find . -name '*.py'", c).action, ALLOW)
        self.assertEqual(self.bash("cat install.md", c).action, ALLOW)

    def test_readonly_blocks_writes(self):
        c = cfg(profile="readonly-eval")
        for cmd in (
            "git commit -m x",
            "echo hi > out.txt",
            "cat a >> b",
            "sed -i 's/a/b/' f.py",
            "rm -rf build",
            "cp a b",
            "find . -name '*.py' -delete",
            "python script.py",
        ):
            self.assertEqual(self.bash(cmd, c).action, DENY, cmd)

    def test_readonly_devnull_allowed(self):
        c = cfg(profile="readonly-eval")
        self.assertEqual(self.bash("ls -la 2>/dev/null", c).action, ALLOW)

    def test_powershell_matcher(self):
        cmd = "Remove-Item -Recurse -Force C:\\work"
        d = pre_bash({"tool_name": "PowerShell", "tool_input": {"command": cmd}}, self.cfg)
        self.assertEqual(d.action, DENY)

    def test_bash_disabled(self):
        c = cfg(bash={"enabled": False})
        self.assertEqual(self.bash("rm -rf /", c).action, ALLOW)


class PostEditCase(unittest.TestCase):
    def setUp(self):
        self.p = Project()
        self.addCleanup(self.p.close)
        self.root = self.p.root
        self.cfg = cfg(root=self.root)

    def run_post(self, path: str, config: Config | None = None) -> Decision:
        return post_edit(payload_for(path, cwd=self.root), config or self.cfg)

    def test_valid_python(self):
        f = self.p.write("a.py", "def f():\n    return 1\n")
        self.assertEqual(self.run_post(f).action, ALLOW)

    def test_invalid_python(self):
        f = self.p.write("a.py", "def f(:\n    return 1\n")
        d = self.run_post(f)
        self.assertEqual(d.action, DENY)
        self.assertIn("Python 문법", d.message())
        self.assertIn("1", d.message())

    def test_valid_json(self):
        f = self.p.write("a.json", '{"a": 1}')
        self.assertEqual(self.run_post(f).action, ALLOW)

    def test_invalid_json(self):
        f = self.p.write("a.json", '{"a": 1,}')
        d = self.run_post(f)
        self.assertEqual(d.action, DENY)
        self.assertIn("JSON 문법", d.message())

    def test_non_utf8(self):
        f = self.p.write("legacy.py", "# 한글\n", encoding="cp949")
        d = self.run_post(f)
        self.assertEqual(d.action, DENY)
        self.assertIn("UTF-8", d.message())

    def test_nul(self):
        f = self.p.write("bin.txt", "a\x00b")
        self.assertEqual(self.run_post(f).action, DENY)

    def test_missing_file_warn(self):
        self.assertEqual(self.run_post(self.p.path("gone.py")).action, WARN)

    def test_too_large_warn(self):
        c = cfg(root=self.root, content={"max_bytes": 4})
        f = self.p.write("big.txt", "0123456789")
        self.assertEqual(self.run_post(f, c).action, WARN)

    def test_other_suffix_allowed(self):
        f = self.p.write("notes.md", "# hi\n")
        self.assertEqual(self.run_post(f).action, ALLOW)

    def test_missing_path_warn(self):
        self.assertEqual(post_edit({"tool_input": {}}, self.cfg).action, WARN)


class StopGateCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name
        self.cfg = cfg(root=self.root)

    def stop(self, message: str, config: Config | None = None, runner=None, **extra) -> Decision:
        payload = {"last_assistant_message": message, "cwd": self.root}
        payload.update(extra)
        return stop_gate(payload, config or self.cfg, runner=runner)

    def test_both_lines_allow(self):
        msg = "정리했습니다.\nDONE: 로그인 버그 수정\nEVIDENCE: `python -m unittest` 42 tests OK"
        self.assertEqual(self.stop(msg).action, ALLOW)

    def test_missing_done(self):
        d = self.stop("EVIDENCE: nothing")
        self.assertEqual(d.action, DENY)
        self.assertIn("DONE", d.message())

    def test_missing_evidence(self):
        d = self.stop("DONE: did it")
        self.assertEqual(d.action, DENY)
        self.assertIn("EVIDENCE", d.message())

    def test_none(self):
        d = self.stop("다 했습니다")
        self.assertEqual(d.action, DENY)

    def test_empty_message_warns(self):
        self.assertEqual(self.stop("").action, WARN)

    def test_stop_hook_active_allows(self):
        self.assertEqual(self.stop("no tokens", stop_hook_active=True).action, ALLOW)

    def test_disabled(self):
        c = cfg(stop_gate={"enabled": False})
        self.assertEqual(self.stop("no tokens", c).action, ALLOW)

    def test_custom_pattern(self):
        c = cfg(stop_gate={"done_pattern": r"^FIN:", "require_evidence": False})
        self.assertEqual(self.stop("FIN: ok", c).action, ALLOW)
        self.assertEqual(self.stop("DONE: ok", c).action, DENY)

    def test_check_pass(self):
        c = cfg(stop_gate={"checks": [{"name": "tests", "command": "python -m unittest"}]})
        calls = []

        def runner(command, timeout, cwd):
            calls.append((command, cwd))
            return 0, "OK"

        msg = "DONE: x\nEVIDENCE: tests"
        self.assertEqual(self.stop(msg, c, runner=runner).action, ALLOW)
        self.assertEqual(calls[0][0], "python -m unittest")

    def test_check_fail(self):
        c = cfg(stop_gate={"checks": [{"name": "tests", "command": "false"}]})
        msg = "DONE: x\nEVIDENCE: tests"
        d = self.stop(msg, c, runner=lambda *a: (2, "3 failures"))
        self.assertEqual(d.action, DENY)
        self.assertIn("tests", d.message())
        self.assertIn("3 failures", d.message())

    def test_check_missing_command(self):
        c = cfg(stop_gate={"checks": [{"name": "x"}]})
        d = self.stop("DONE: x\nEVIDENCE: y", c)
        self.assertEqual(d.action, DENY)

    def test_real_subprocess_check(self):
        c = cfg(stop_gate={"checks": [{"name": "true", "command": "true"}]})
        self.assertEqual(self.stop("DONE: x\nEVIDENCE: y", c).action, ALLOW)

    def test_inline_tokens_not_line_start(self):
        # `DONE:`가 문장 중간이 아니라 줄 시작이어야 한다.
        d = self.stop("I am DONE: not really\nEVIDENCE: x")
        self.assertEqual(d.action, DENY)


if __name__ == "__main__":
    unittest.main()
