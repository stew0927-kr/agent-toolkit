import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def run_git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", *args],
        cwd=str(repo),
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


class GitRepoTestCase(unittest.TestCase):
    """Base class that creates a throwaway git repository per test."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="merge-gate-test-")
        self.repo = Path(self._tmp.name)
        run_git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "README.md").write_text("# fixture\n", encoding="utf-8")
        run_git(self.repo, "add", ".")
        run_git(self.repo, "commit", "-q", "-m", "init")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write(self, rel: str, content: str | bytes) -> Path:
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
        return path

    def stage(self) -> None:
        run_git(self.repo, "add", "-A")

    def commit(self, message: str = "change") -> None:
        run_git(self.repo, "commit", "-q", "-m", message)
