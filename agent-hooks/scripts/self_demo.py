#!/usr/bin/env python3
"""self-demo — 임시 타깃에 install → doctor → simulate를 실제 실행하고 리포트를 만든다.

사용:
    python scripts/self_demo.py [--target DIR] [--keep]

결과:
    reports/self-demo.md        사람이 읽는 리포트
    reports/self-demo.json      기계용(설치·doctor·시뮬레이션·테스트)
    reports/self-demo-sim.md    시뮬레이터 원본 리포트(보조)
"""

from __future__ import annotations

import argparse
import json
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent_hooks import __version__  # noqa: E402
from agent_hooks.installer import (  # noqa: E402
    doctor,
    doctor_exit,
    format_checks,
    install,
    settings_path,
)
from agent_hooks.simulator import simulate  # noqa: E402

USER_SETTINGS = {
    "model": "opus",
    "permissions": {"allow": ["Bash(ls:*)"]},
    "hooks": {
        "PreToolUse": [
            {
                "matcher": "Bash",
                "hooks": [{"type": "command", "command": "/usr/bin/true", "timeout": 5}],
            }
        ]
    },
}


def scaffold(target: Path) -> None:
    (target / "src").mkdir(parents=True, exist_ok=True)
    (target / "tests").mkdir(parents=True, exist_ok=True)
    (target / "src" / "app.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
    (target / "tests" / "test_app.py").write_text("from src.app import greet\n", encoding="utf-8")
    (target / "README.md").write_text("# demo project\n\nagent-hooks self-demo\n", encoding="utf-8")
    claude = target / ".claude"
    claude.mkdir(parents=True, exist_ok=True)
    (claude / "settings.json").write_text(json.dumps(USER_SETTINGS, indent=2) + "\n", encoding="utf-8")


def run_tests() -> dict:
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=600,
    )
    output = (proc.stdout or "") + (proc.stderr or "")
    summary = ""
    for line in output.strip().splitlines():
        if line.startswith("Ran ") or line in ("OK", "FAILED"):
            summary += line + " · "
    return {
        "command": f"{Path(sys.executable).name} -m unittest discover -s tests",
        "exit": proc.returncode,
        "summary": summary.rstrip(" ·"),
        "tail": output.strip().splitlines()[-3:],
    }


def demote(markdown: str) -> str:
    """시뮬레이터 리포트의 제목 단계를 한 칸 내린다."""
    lines = []
    for line in markdown.splitlines():
        if line.startswith("### "):
            lines.append("#### " + line[4:])
        elif line.startswith("## "):
            lines.append("### " + line[3:])
        elif line.startswith("# "):
            continue  # 전체 제목은 우리가 따로 쓴다
        else:
            lines.append(line)
    return "\n".join(lines).strip()


def compose(
    target: Path,
    install_report,
    checks,
    doctor_code: int,
    simulation,
    tests: dict,
    before_settings: str,
    after_settings: str,
    artifacts: list[str],
    target_note: str = "",
) -> str:
    lines: list[str] = []
    lines.append("# agent-hooks 실측 리포트 — install → doctor → simulate")
    lines.append("")
    lines.append("임시 타깃 프로젝트에 훅을 실제로 설치하고, 점검하고, 격리된 디렉터리에서")
    lines.append("설치된 명령 문자열을 그대로 실행해 계약을 확인한 기록입니다.")
    lines.append("")
    lines.append("## 1. 환경")
    lines.append("")
    lines.append(f"- 생성: {simulation.generated_at}")
    lines.append(f"- 툴킷: agent-hooks {__version__}")
    lines.append(f"- Python: {sys.version.split()[0]}")
    lines.append(f"- 플랫폼: {platform.platform()}")
    lines.append(f"- 타깃 프로젝트: `{target}`" + (f" {target_note}" if target_note else ""))
    lines.append(f"- 설치 산출물: " + ", ".join(f"`{a}`" for a in artifacts))
    lines.append("")
    lines.append("## 2. 설치 (`install`)")
    lines.append("")
    lines.append("기존 `settings.json`에는 사용자 훅 1개(`/usr/bin/true`)와 `permissions`, `model`이 있었습니다.")
    lines.append("")
    lines.append("```text")
    lines.append(install_report.summary())
    lines.append("```")
    lines.append("")
    lines.append("### 병합 전 → 후")
    lines.append("")
    lines.append("```json")
    lines.append(before_settings.strip())
    lines.append("```")
    lines.append("")
    lines.append("설치 후 (요약: 키 보존 확인):")
    lines.append("")
    after = json.loads(after_settings)
    lines.append("```json")
    lines.append(
        json.dumps(
            {
                "model": after.get("model"),
                "permissions": after.get("permissions"),
                "hooks": {event: f"{len(groups)}개 그룹" for event, groups in after["hooks"].items()},
                "user_hook_preserved": any(
                    h.get("command") == "/usr/bin/true"
                    for groups in after["hooks"].values()
                    for group in groups
                    for h in group.get("hooks", [])
                ),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    lines.append("```")
    lines.append("")
    lines.append("## 3. 점검 (`doctor`)")
    lines.append("")
    lines.append(f"```text\nexit={doctor_code}\n{format_checks(checks)}\n```")
    lines.append("")
    lines.append("## 4. 시뮬레이션 (`simulate`, 21 시나리오)")
    lines.append("")
    lines.append(demote(simulation.markdown()))
    lines.append("")
    lines.append("## 5. 테스트")
    lines.append("")
    lines.append(f"- 명령: `{tests['command']}`")
    lines.append(f"- 결과: exit {tests['exit']} · {tests['summary']}")
    lines.append("")
    for tail in (line for line in tests["tail"] if line.strip()):
        lines.append(f"  `{tail}`")
    lines.append("")
    lines.append("## 6. 메모")
    lines.append("")
    lines.append("- `settings.json`은 병합만 하고 `.bak`에 최초 원본을 보존합니다(위 install 요약 참조).")
    lines.append("- 시뮬레이터는 시나리오마다 **새 임시 디렉터리**에 설치해 읽기 상태가 섞이지 않습니다.")
    lines.append("- 훅은 도구 호출마다 파이썬 프로세스를 띄웁니다(수십 ms). 그래서 이벤트 6개만 등록했습니다.")
    lines.append("- Windows 실기는 이 환경에 없습니다. 경로 정규화·인용은 단위 테스트로 검증했습니다.")
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", help="데모 대상 디렉터리(기본: 임시 디렉터리)")
    parser.add_argument("--keep", action="store_true", help="임시 디렉터리 보존")
    args = parser.parse_args(argv)

    created_temp = False
    if args.target:
        target = Path(args.target).expanduser().resolve()
        if target.exists() and any(target.iterdir()):
            print(f"대상이 비어 있지 않습니다: {target}", file=sys.stderr)
            return 2
    else:
        target = Path(tempfile.mkdtemp(prefix="agent-hooks-demo-")) / "demo-project"
        created_temp = True
    target.mkdir(parents=True, exist_ok=True)
    scaffold(target)

    before_settings = settings_path(target).read_text(encoding="utf-8")
    install_report = install(target, profile="strict-dev")
    after_settings = settings_path(target).read_text(encoding="utf-8")

    checks = doctor(target)
    doctor_code = doctor_exit(checks)

    reports = ROOT / "reports"
    simulation = simulate(
        out=reports / "self-demo-sim.md",
        json_out=reports / "self-demo.json",
    )

    tests = run_tests()

    artifacts = [
        install_report.settings,
        str(install_report.backup),
        install_report.entrypoint,
        install_report.config,
    ]
    markdown = compose(
        target,
        install_report,
        checks,
        doctor_code,
        simulation,
        tests,
        before_settings,
        after_settings,
        artifacts,
        target_note="(임시 디렉터리 — 데모 후 정리됨)" if (created_temp and not args.keep) else "",
    )
    (reports / "self-demo.md").write_text(markdown, encoding="utf-8")

    payload = json.loads((reports / "self-demo.json").read_text(encoding="utf-8"))
    payload["install"] = {
        "target": install_report.target,
        "profile": install_report.profile,
        "settings": install_report.settings,
        "backup": install_report.backup,
        "entrypoint": install_report.entrypoint,
        "config": install_report.config,
        "events": install_report.events,
    }
    payload["doctor"] = {
        "exit": doctor_code,
        "checks": [{"name": c.name, "status": c.status, "detail": c.detail} for c in checks],
    }
    payload["tests"] = tests
    (reports / "self-demo.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"install: {'OK' if doctor_code == 0 else 'CHECK'}  doctor exit={doctor_code}  simulate {simulation.verdict} {simulation.passed}/{simulation.total}")
    print(f"리포트: {reports / 'self-demo.md'}")
    print(f"JSON:   {reports / 'self-demo.json'}")
    if created_temp and not args.keep:
        shutil.rmtree(target.parent, ignore_errors=True)
    return 0 if simulation.failed == 0 and doctor_code == 0 and tests["exit"] == 0 else 10


if __name__ == "__main__":
    sys.exit(main())
