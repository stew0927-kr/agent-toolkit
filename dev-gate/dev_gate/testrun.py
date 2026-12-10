"""격리 안 테스트 계획(§6.5).

merge-gate는 `--test-command` 문자열 하나를 격리 복사본 루트에서 실행한다.
이 저장소 테스트는 도구 폴더마다 `cwd`·`PYTHONPATH`가 달라서 진입 파일
(`run_tests.py`) 하나가 계획을 받아 폴더별로 돈다.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

RUNNER = "dev-gate/run_tests.py"


def module_of(test_id: str) -> str:
    """`tests.test_x.TestY.test_z` → `tests.test_x`."""
    parts = str(test_id).split(".")
    if len(parts) >= 2 and parts[0] == "tests":
        return ".".join(parts[:2])
    if len(parts) >= 1:
        return parts[0]
    return str(test_id)


def module_exists(unit_root: Path, module: str) -> bool:
    relative = module.replace(".", "/")
    return (unit_root / (relative + ".py")).is_file() or (unit_root / relative / "__init__.py").is_file()


def build_plan(
    units,
    *,
    bundle=None,
    affected: dict | None = None,
    stale: dict | None = None,
    nonpy_all: bool = True,
) -> list:
    """도구별 테스트 목록. `None`은 `ALL`(discover)."""
    affected = affected or {}
    stale = stale or {}
    plan: list = []
    bundle_tool = None
    if bundle is not None:
        # 번들이 다루는 도구는 번들 *파일* 위치가 아니라 대상 경로의 첫 성분이다.
        candidates = list(getattr(bundle, "target_paths", ()) or ()) + \
            list(getattr(bundle, "frozen_paths", ()) or ())
        for path in candidates:
            parts = str(path).split("/")
            if len(parts) >= 2:
                bundle_tool = parts[0]
                break

    for unit in units:
        names: list = []
        all_tests = False
        if unit.tool in stale:
            all_tests = True
        if bundle is not None and bundle_tool == unit.tool:
            names.extend(bundle.test_ids)
            names.extend(bundle.p2p)
        names.extend(affected.get(unit.tool, ()))
        if unit.nonpy and nonpy_all:
            all_tests = True
        if not unit.has_python and not unit.nonpy:
            continue
        if all_tests:
            plan.append((unit.tool, None))
            continue
        explicit_modules = {module_of(name) for name in names if str(name).count(".") >= 2}
        filtered = []
        for name in names:
            if str(name).count(".") == 1 and name in explicit_modules:
                # 같은 모듈의 특정 테스트가 이미 계획에 있다 — 모듈 전체를 또 돌리지 않는다.
                continue
            name = str(name).strip()
            if not name or name in filtered:
                continue
            if not module_exists(unit.root, module_of(name)):
                continue
            filtered.append(name)
        if filtered:
            plan.append((unit.tool, sorted(filtered)))
    return plan


def plan_command(plan, *, python: str | None = None, runner: str = RUNNER) -> str | None:
    """merge-gate에 넘길 명령 문자열. 공백 없는 상대 경로만 쓴다."""
    if not plan:
        return None
    parts = [python or "python", runner]
    for tool, names in plan:
        if any(ch in tool for ch in " \"'"):
            continue
        value = "ALL" if names is None else ",".join(names)
        parts += ["--unit", "%s=%s" % (tool, value)]
    if len(parts) == 2:
        return None
    return " ".join(parts)


def parse_unit_specs(argv) -> list:
    specs = []
    index = 0
    while index < len(argv):
        item = argv[index]
        if item == "--unit" and index + 1 < len(argv):
            tool, _, names = argv[index + 1].partition("=")
            names_list = None if names in ("", "ALL") else [n for n in names.split(",") if n]
            specs.append((tool, names_list))
            index += 2
            continue
        index += 1
    return specs


def _unittest_summary(text: str) -> tuple:
    ran = 0
    failures = 0
    errors = 0
    for line in text.splitlines():
        if line.startswith("Ran ") and " test" in line:
            token = line.split()[1]
            if token.isdigit():
                ran = int(token)
        elif line.startswith("FAILED ("):
            body = line[len("FAILED ("):].rstrip(")")
            for part in body.split(","):
                key, _, value = part.strip().partition("=")
                if key == "failures" and value.isdigit():
                    failures += int(value)
                if key == "errors" and value.isdigit():
                    errors += int(value)
    return ran, failures, errors


def _spawn(argv, directory, env, attempts: int = 3):
    """프로세스를 띄운다. 일시적 자원 고갈(EAGAIN/ENOMEM)은 조금 기다려 다시 시도한다."""
    last = None
    for attempt in range(attempts):
        try:
            return subprocess.run(argv, cwd=str(directory), env=env, capture_output=True,
                                  text=True), None
        except OSError as exc:
            last = exc
            time.sleep(0.3 * (attempt + 1))
    return None, last


def run_plan(specs, *, root: Path, python: str | None = None, stream=None) -> int:
    """계획을 도구 폴더별로 실행하고 merge-gate가 읽는 요약을 낸다."""
    out = stream or sys.stdout
    err = sys.stderr
    total_ran = 0
    total_failures = 0
    total_errors = 0
    failed_units = []
    started = time.monotonic()
    root = Path(root)
    for tool, names in specs:
        directory = root / tool
        if not directory.is_dir():
            err.write("[run_tests] skip missing unit: %s\n" % tool)
            total_errors += 1
            failed_units.append(tool)
            continue
        argv = [python or sys.executable, "-m", "unittest"]
        argv += list(names) if names else ["discover", "-s", "tests", "-t", "."]
        env = dict(os.environ)
        parts = [str(directory)]
        if env.get("PYTHONPATH"):
            parts.append(env["PYTHONPATH"])
        env["PYTHONPATH"] = os.pathsep.join(parts)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc, spawn_error = _spawn(argv, directory, env)
        if proc is None:  # pragma: no cover - 자원 고갈은 환경 문제다
            err.write("[run_tests] %s → 스폰 실패: %s\n" % (tool, spawn_error))
            total_errors += 1
            failed_units.append(tool)
            continue
        text = (proc.stdout or "") + (proc.stderr or "")
        err.write("[run_tests] %s → exit %d\n" % (tool, proc.returncode))
        for line in text.splitlines()[-6:]:
            err.write("    " + line + "\n")
        ran, failures, errors = _unittest_summary(text)
        total_ran += ran
        total_failures += failures
        total_errors += errors
        if proc.returncode != 0:
            failed_units.append(tool)
            if failures == 0 and errors == 0:
                total_errors += 1
    duration = time.monotonic() - started
    out.write("Ran %d tests in %.3fs\n" % (total_ran, duration))
    ok = not failed_units and total_ran > 0 and total_failures == 0 and total_errors == 0
    if ok:
        out.write("OK\n")
    else:
        out.write("FAILED (failures=%d, errors=%d)\n" % (total_failures, total_errors))
    out.flush()
    return 0 if ok else 1
