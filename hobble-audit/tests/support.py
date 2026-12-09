"""테스트 지원 (top-level `import support`).

`python -m unittest discover -s tests`의 top-level이 `tests/`이므로
`from tests.support import ...`는 쓰지 않는다(§15.4).
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from hobble_audit import cli, ledger, scanner  # noqa: E402
from hobble_audit.models import FileKind, Policy, ScanStats  # noqa: E402
from hobble_audit.rules import load_rules  # noqa: E402

PACK = load_rules()


class CliResult:
    def __init__(self, code: int, out: str, err: str) -> None:
        self.code = code
        self.out = out
        self.err = err

    @property
    def json(self):
        return json.loads(self.out)

    def __repr__(self) -> str:  # pragma: no cover - 디버그용
        return f"CliResult(code={self.code}, out={self.out[:200]!r}, err={self.err[:200]!r})"


def run_cli(*argv: str) -> CliResult:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main([str(a) for a in argv])
        except SystemExit as exc:  # pragma: no cover - argparse 방어
            code = int(exc.code or 0)
    return CliResult(int(code), out.getvalue(), err.getvalue())


def policy(root: Path, db: Path | None = None, **kwargs) -> Policy:
    root = Path(root)
    return Policy(root=root, db_path=Path(db) if db else root / ".hobble" / "ledger.db",
                  **kwargs)


def scan_file(text: str, rel: str = "CLAUDE.md",
              kind: FileKind = FileKind.CLAUDE_MD, *, root: Path | None = None,
              pack=None, policy_obj: Policy | None = None,
              stats: ScanStats | None = None, **policy_kwargs):
    root = Path(root) if root else Path(".")
    pol = policy_obj or policy(root, **policy_kwargs)
    st = stats if stats is not None else ScanStats()
    findings = scanner.scan_text(text, rel, kind, pack or PACK, pol, st)
    return findings, st


def finding_ids(findings) -> set[str]:
    return {f.finding_id for f in findings}


def rule_ids(findings) -> set[str]:
    return {f.rule_id for f in findings}


def write(path: Path, text: str, *, encoding: str = "utf-8",
          newline: str | None = "\n") -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding=encoding, newline=newline) as fh:
        fh.write(text)
    return path


def write_bytes(path: Path, data: bytes) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def make_ledger(base: Path, name: str = "root", **kwargs):
    """temp 아래에 root 디렉터리와 원장을 만들고 (root, db, con)을 돌려준다."""
    root = Path(base) / name
    root.mkdir(parents=True, exist_ok=True)
    db = Path(base) / f"{name}.db"
    ledger.initialize(db, root=root, rules_hash=PACK.sha256,
                      now=kwargs.pop("now", "2026-12-10T01:00:00.000Z"))
    con = ledger.open_ledger(db)
    return root, db, con


def complete_scan_run(con, *, run_id: str, root: Path, now: str,
                      stats: dict | None = None) -> None:
    with ledger.transaction(con):
        ledger.record_run_start(con, run_id=run_id, command="scan", root=str(root),
                                args_json="{}", rules_hash=PACK.sha256,
                                started_at=now)
        ledger.record_run_end(con, run_id=run_id, status="completed", exit_code=0,
                              stats_json=json.dumps(stats or {"files_scanned": 1,
                                                              "unexpected_skips": 0}),
                              finished_at=now)


def insert_findings(con, findings, *, run_id: str, now: str) -> None:
    with ledger.transaction(con):
        ledger.upsert_findings(con, run_id=run_id, findings=list(findings), now=now)


def make_decision(finding, action, reason: str, *, now: str,
                  decision_id: str | None = None, supersedes: str | None = None,
                  **kwargs):
    from hobble_audit.models import Action, Decision
    act = Action(action)
    return Decision(
        decision_id=decision_id or ("d" + format(abs(hash((finding.finding_id,
                                                          act.value, now))) % (16 ** 19),
                                                 "019x")[:19]),
        finding_id=finding.finding_id, action=act, reason=reason,
        rule_id=finding.rule_id, snippet_hash=finding.snippet_hash,
        decided_by=kwargs.pop("decided_by", "tester"),
        decided_at=now, supersedes_id=supersedes, **kwargs)


def eval_obj(suite: str = "suite-a", accuracy: float = 0.8, cost: float = 1.0,
             extra: dict | None = None) -> dict:
    metrics = {
        "accuracy": {"value": accuracy, "direction": "higher", "unit": "ratio"},
        "cost_usd": {"value": cost, "direction": "lower", "unit": "usd"},
    }
    if extra:
        metrics.update(extra)
    return {"schema": "hobble-eval/1", "suite": suite, "metrics": metrics}


def write_eval(path: Path, obj: dict) -> Path:
    return write(path, json.dumps(obj, ensure_ascii=False, indent=2))


def compare(before_obj: dict, after_obj: dict, *, sha_before: str = "a" * 64,
            sha_after: str = "b" * 64, **kwargs):
    """서로 다른 두 측정으로 비교한다(동일 sha 거부를 피하려고 다른 sha를 준다)."""
    from hobble_audit import eval_cmp
    before = eval_cmp.load_eval_dict(before_obj, sha256=sha_before)
    after = eval_cmp.load_eval_dict(after_obj, sha256=sha_after)
    return eval_cmp.compare_evals(before, after, **kwargs)


def report_json(obj: dict, sha: str = "a" * 64) -> str:
    from hobble_audit import eval_cmp
    return eval_cmp.report_json(eval_cmp.load_eval_dict(obj, sha256=sha))


def comparison_json(comparison) -> str:
    from hobble_audit import eval_cmp
    return eval_cmp.comparison_json(comparison)


class TempCase(unittest.TestCase):
    """임시 디렉터리를 자동 정리하는 기반 클래스."""

    def setUp(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix="hobble-test-"))
        self.addCleanup(shutil.rmtree, self._tmp, True)

    @property
    def tmp(self) -> Path:
        return self._tmp
