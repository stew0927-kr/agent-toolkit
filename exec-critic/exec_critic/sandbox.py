"""Sandbox construction, environment, nonce delivery and plan rendering (§7)."""

import os
import secrets
import shutil
import sys
import tarfile
import io

from . import canon, paths, proc
from .errors import ECError

IGNORE_DIRS = frozenset({
    ".git", ".hg", ".svn", ".exec-critic", "__pycache__", ".pytest_cache",
    ".mypy_cache", ".tox", ".venv", "venv", "node_modules", ".ec-tmp",
})
IGNORE_SUFFIXES = (".pyc", ".pyo")
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_TOTAL_BYTES = 512 * 1024 * 1024
MAX_SCAN_FILES = 5000

RUNNER_DIR_NAME = "runner"
RUNNER_FILES = ("ec_unittest_runner.py", "exec_critic_guard.py")


class Sandbox(object):
    """``<base>/ec-<run_id>/{work,home,tmp,run,artifacts,runner}``."""

    def __init__(self, root):
        self.root = root

    @property
    def work(self):
        return os.path.join(self.root, "work")

    @property
    def home(self):
        return os.path.join(self.root, "home")

    @property
    def tmp(self):
        return os.path.join(self.root, "tmp")

    @property
    def run(self):
        return os.path.join(self.root, "run")

    @property
    def artifacts(self):
        return os.path.join(self.root, "artifacts")

    @property
    def runner(self):
        return os.path.join(self.root, RUNNER_DIR_NAME)

    @classmethod
    def create(cls, base_root, run_id):
        root = os.path.join(base_root, "ec-" + run_id)
        sandbox = cls(root)
        for directory in (sandbox.work, sandbox.home, sandbox.tmp, sandbox.run,
                          sandbox.artifacts, sandbox.runner):
            os.makedirs(directory, exist_ok=True)
        return sandbox

    def install_runner(self):
        """Copy the harness-owned runner and pytest guard into the sandbox."""
        source_dir = os.path.dirname(os.path.abspath(__file__))
        source_dir = os.path.join(source_dir, "runner")
        for name in RUNNER_FILES:
            source = os.path.join(source_dir, name)
            if os.path.exists(source):
                shutil.copyfile(source, os.path.join(self.runner, name))
        return self.runner

    def cleanup(self):
        try:
            paths.safe_rmtree(self.root)
        except OSError:
            pass

    def render_values(self):
        return {
            "PYTHON": sys.executable,
            "WORK": self.work,
            "RUN": self.run,
            "SANDBOX": self.root,
            "RUNNER": os.path.join(self.runner, "ec_unittest_runner.py"),
        }


def materialize_archive(repo, commit, destination):
    """Extract ``git archive <commit>`` into destination (read-only on the repo)."""
    # Windows 기본 core.autocrlf=true면 git archive가 작업트리 변환을 적용해 tar 안
    # 파일이 CRLF가 된다. 그러면 동결 해시와 패치 적용이 전부 어긋나므로 바이트를
    # 그대로 내보낸다(작업트리는 git 저장소가 아니라 .gitattributes도 못 읽는다).
    result = proc.git(repo, "-c", "core.autocrlf=false", "-c", "core.eol=lf",
                      "archive", "--format=tar", commit)
    if result.rc != 0:
        raise ECError("E_GIT", "git archive failed: %s" % result.stderr_text[-500:])
    os.makedirs(destination, exist_ok=True)
    archive_sha = canon.sha256_hex(result.stdout)
    try:
        tar = tarfile.open(fileobj=io.BytesIO(result.stdout), mode="r:")
    except tarfile.TarError as exc:
        raise ECError("E_GIT", "bad archive: %s" % exc)
    with tar:
        for member in tar.getmembers():
            name = member.name.replace("\\", "/")
            if name.startswith("/") or ".." in name.split("/") or (
                    len(name) > 1 and name[1] == ":"):
                raise ECError("E_SANDBOX", "unsafe archive member: %s" % member.name)
            if member.issym() or member.islnk():
                raise ECError("E_SANDBOX", "archive contains a link: %s" % member.name)
            target = os.path.join(destination, *name.split("/"))
            if not paths.is_inside(destination, target):
                raise ECError("E_SANDBOX", "archive escapes destination: %s" % name)
        try:
            tar.extractall(destination, filter="data")
        except TypeError:  # Python 3.10/3.11 without the filter argument
            tar.extractall(destination)
    remove_pycache(destination)
    return archive_sha


def _ignore(directory, names):
    ignored = []
    for name in names:
        if name in IGNORE_DIRS or name.endswith(IGNORE_SUFFIXES):
            ignored.append(name)
    return ignored


def copy_tree(source, destination):
    """Copy the working tree without symlinks, caches or VCS metadata."""
    shutil.copytree(source, destination, symlinks=False, ignore=_ignore,
                    dirs_exist_ok=True)
    remove_pycache(destination)
    total = 0
    for current, dirs, files in os.walk(destination):
        for name in files:
            absolute = os.path.join(current, name)
            size = os.path.getsize(absolute)
            if size > MAX_FILE_BYTES:
                raise ECError("W_LARGE_FILE", "file too large: %s" % absolute)
            total += size
            if total > MAX_TOTAL_BYTES:
                raise ECError("E_SANDBOX", "sandbox exceeds 512MiB")
    return destination


def remove_pycache(root):
    for current, dirs, files in os.walk(root):
        for name in list(dirs):
            if name == "__pycache__":
                paths.safe_rmtree(os.path.join(current, name))
                dirs.remove(name)
        for name in files:
            if name.endswith(IGNORE_SUFFIXES):
                try:
                    os.unlink(os.path.join(current, name))
                except OSError:
                    pass


def find_links(root):
    found = []
    for current, dirs, files in os.walk(root):
        for name in list(dirs) + files:
            absolute = os.path.join(current, name)
            if os.path.islink(absolute):
                target = os.path.realpath(absolute)
                if not paths.is_inside(root, target):
                    found.append(paths.relative_to(root, absolute))
                else:
                    found.append(paths.relative_to(root, absolute))
    return found


def build_env(sandbox, pythonpath=(), run_id=""):
    """Whitelisted environment; HOME/TMP redirected into the sandbox (§7.3)."""
    env = {}
    inherit = ["PATH", "LANG", "LC_ALL", "TZ"]
    if os.name == "nt":  # pragma: no cover - Windows
        inherit += ["SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT",
                    "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE"]
    else:
        inherit += ["USER"]
    for name in inherit:
        if name in os.environ:
            env[name] = os.environ[name]
    env.update({
        "HOME": sandbox.home,
        "USERPROFILE": sandbox.home,
        "APPDATA": os.path.join(sandbox.home, "AppData", "Roaming"),
        "LOCALAPPDATA": os.path.join(sandbox.home, "AppData", "Local"),
        "TMPDIR": sandbox.tmp,
        "TEMP": sandbox.tmp,
        "TMP": sandbox.tmp,
        "PYTHONHASHSEED": "0",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8:replace",
        "NO_COLOR": "1",
        "TZ": "UTC",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "COLUMNS": "120",
        "LINES": "40",
    })
    if run_id:
        env["EXEC_CRITIC_RUN_ID"] = run_id
    entries = list(pythonpath)
    if entries:
        env["PYTHONPATH"] = os.pathsep.join(entries)
    return env


def _probe_argv(code):
    """Argv for a toolchain probe that cannot import from the working directory.

    ``-P`` (3.11+) keeps ``''``/the working directory off ``sys.path`` so a
    ``pytest.py`` in the tree under test cannot shadow the real package; older
    interpreters rely on the empty probe working directory instead (audit E-2).
    """
    argv = [sys.executable]
    if sys.version_info >= (3, 11):
        argv.append("-P")
    argv += ["-c", code]
    return argv


def _probe_cwd(sandbox):
    """An empty working directory for probes (never the repository)."""
    try:
        os.makedirs(sandbox.tmp, exist_ok=True)
    except OSError:  # pragma: no cover - defensive
        pass
    return sandbox.tmp


def toolchain_probe(sandbox, base_env=None, run_id=None):
    """Find a usable pytest and report whether a user-site path had to be exposed.

    ``base_env`` is accepted for compatibility and ignored: the probe always
    runs with the sandbox whitelist environment, so a repository cannot read the
    caller's tokens through a shadowed ``pytest`` module (audit E-2).
    """
    info = {
        "python": "%d.%d.%d" % sys.version_info[:3],
        "implementation": sys.implementation.name.upper() if sys.implementation.name != "cpython"
        else "CPython",
        "platform": sys.platform,
        "pytest": None,
        "pytest_path": None,
        "usersite_exposed": False,
        "pythonpath": [],
        "warnings": [],
    }
    env = build_env(sandbox, run_id=run_id)
    probe = proc.run(_probe_argv("import pytest;print(pytest.__version__)"),
                     cwd=_probe_cwd(sandbox), env=env, timeout_s=60)
    if probe.rc == 0:
        info["pytest"] = probe.stdout_text.strip()
        info["pytest_path"] = "prefix"
    else:
        # The sandbox HOME hides the user site; locate the real one with a
        # HOME-only addition to the whitelist env (no tokens, no repository on
        # sys.path) so a user-site pytest can still be exposed (audit E-2).
        locate_env = dict(env)
        locate_env["HOME"] = os.path.expanduser("~")
        locate_env["USERPROFILE"] = os.path.expanduser("~")
        for name in ("APPDATA", "LOCALAPPDATA"):
            if name in os.environ:
                locate_env[name] = os.environ[name]
        located = proc.run(
            _probe_argv("import pytest;print(pytest.__file__)"),
            cwd=_probe_cwd(sandbox), env=locate_env, timeout_s=60)
        if located.rc != 0:
            raise ECError("Q_TOOLCHAIN_MISSING", "pytest is not importable")
        module_file = located.stdout_text.strip().splitlines()[-1]
        site_packages = os.path.dirname(os.path.dirname(os.path.abspath(module_file)))
        if not paths.is_inside(sys.prefix, site_packages):
            info["pythonpath"].append(site_packages)
            info["usersite_exposed"] = True
            info["warnings"].append("W_USERSITE_EXPOSED")
            info["pytest_path"] = "user_site" if ".local" in site_packages else "venv"
        else:
            info["pytest_path"] = "prefix"
        env = build_env(sandbox, pythonpath=info["pythonpath"], run_id=run_id)
        again = proc.run(_probe_argv("import pytest;print(pytest.__version__)"),
                         cwd=_probe_cwd(sandbox), env=env, timeout_s=60)
        if again.rc != 0:
            raise ECError("Q_TOOLCHAIN_MISSING", "pytest vanished under sandbox env")
        info["pytest"] = again.stdout_text.strip()
    try:
        major, minor = info["pytest"].split(".")[:2]
        if (int(major), int(minor)) < (7, 0):
            raise ECError("E_TOOLCHAIN", "pytest>=7 required (found %s)" % info["pytest"])
    except ValueError:
        raise ECError("E_TOOLCHAIN", "unparsable pytest version: %s" % info["pytest"])
    return info


def make_nonce():
    return secrets.token_hex(16)


def nonce_mode():
    """The nonce delivery mode for this platform — decided in exactly one place.

    The exec plan and :func:`nonce_delivery` must agree, otherwise the rendered
    argv carries a token the child cannot use (§7.5, M-2).
    """
    return "fd" if os.name == "posix" else "handle"


def nonce_delivery(nonce, mode=None):
    """Prepare nonce delivery for ``mode`` (default: :func:`nonce_mode`).

    Both modes hand the child an inherited read descriptor over a pipe.  ``fd``
    names it with ``--nonce-fd``; ``handle`` names it with ``--ec-nonce-handle``
    and passes the OS handle number (Windows) or the descriptor number (POSIX,
    which is how the handle path stays testable off Windows).
    """
    mode = mode or nonce_mode()
    read_fd, write_fd = os.pipe()
    if mode == "fd":
        return {"source": "fd", "read_fd": read_fd, "write_fd": write_fd,
                "nonce": nonce, "argv": ["--ec-nonce-fd", "${NONCE_FD}"],
                "handle": str(read_fd),
                "pass_fds": (read_fd,), "stdin_data": None}
    handle = str(read_fd)
    if os.name == "nt":  # pragma: no cover - Windows
        import msvcrt

        # Windows의 파이프 핸들은 기본적으로 비상속(PEP 446)이다. 자식이 쓸
        # 수 있게 상속 플래그를 켜고, 프로세스 생성은 close_fds=False로 한다
        # (proc.run이 pass_fds가 있으면 그렇게 넘긴다).
        os.set_inheritable(read_fd, True)
        handle = str(msvcrt.get_osfhandle(read_fd))
    return {"source": "handle", "read_fd": read_fd, "write_fd": write_fd,
            "nonce": nonce, "argv": ["--ec-nonce-handle", "${NONCE_HANDLE}"],
            "handle": handle, "pass_fds": (read_fd,), "stdin_data": None}


def close_nonce(delivery):
    for name in ("read_fd", "write_fd"):
        fd = delivery.get(name)
        if fd is None:
            continue
        try:
            os.close(fd)
        except OSError:
            pass


def deliver_nonce(delivery):
    """Write the nonce into the pipe after the child has been started."""
    write_fd = delivery.get("write_fd")
    if write_fd is not None:
        try:
            os.write(write_fd, delivery["nonce"].encode("ascii"))
        finally:
            try:
                os.close(write_fd)
            except OSError:
                pass
        delivery["write_fd"] = None


def render_plan(plan, values, extra=None):
    """Render ``${...}`` placeholders in an exec plan into concrete argv."""
    mapping = dict(values)
    if extra:
        mapping.update(extra)
    rendered = {}
    for key, value in plan.items():
        if key == "argv":
            rendered[key] = [_render_token(token, mapping) for token in value]
        elif key == "cwd":
            rendered[key] = _render_token(value, mapping) if isinstance(value, str) else value
        elif isinstance(value, str):
            rendered[key] = _render_token(value, mapping)
        else:
            rendered[key] = value
    return rendered


def _render_token(token, mapping):
    out = token
    for name, value in mapping.items():
        out = out.replace("${%s}" % name, str(value))
    return out


def tree_digest(root, exclude_prefixes=()):
    """SHA-256 over relative path + content for a tree (harness self-writes excluded)."""
    digest_parts = []
    for current, dirs, files in os.walk(root):
        dirs[:] = sorted(name for name in dirs if name != ".git")
        for name in sorted(files):
            absolute = os.path.join(current, name)
            rel = paths.relative_to(root, absolute)
            if any(rel == prefix or rel.startswith(prefix + "/") for prefix in exclude_prefixes):
                continue
            if os.path.islink(absolute):
                digest_parts.append((rel, "link:" + os.readlink(absolute)))
                continue
            try:
                digest_parts.append((rel, canon.file_sha256(absolute)))
            except OSError:
                digest_parts.append((rel, "unreadable"))
    payload = canon.canonical_json(digest_parts)
    return canon.sha256_tag(payload)
