"""Frequency caps for NEEDS_HUMAN (PLAN §4.6, GS-A001..A004).

Alerts never change a verdict; they are the signal that a step needs its
contract fixed (declare ``pure`` or report ``effect: none``) or that a circuit /
budget is blocking the step for days without anyone noticing.
"""

from __future__ import annotations


def compute_streaks(entries) -> dict:
    """Highest trailing run of HELD per step, and whether the step ever was OK."""
    by_step: dict = {}
    for entry in sorted(entries, key=lambda item: item["at"]):
        by_step.setdefault(entry["step"], []).append(entry["verdict"])
    streaks = {}
    for step, verdicts in by_step.items():
        streak = 0
        best = 0
        for verdict in verdicts:
            if verdict == "HELD":
                streak += 1
                best = max(best, streak)
            else:
                streak = 0
        streaks[step] = {"held_streak": best, "ok": verdicts.count("OK")}
    return streaks


def compute_alerts(entries, status_cfg, *, dead_letters=None) -> list:
    alerts = []
    needs = {}
    for entry in entries:
        if entry["verdict"] == "NEEDS_HUMAN":
            needs[entry["step"]] = needs.get(entry["step"], 0) + 1
    for step, count in sorted(needs.items()):
        if count >= status_cfg.alert_needs_human_per_step:
            alerts.append({
                "id": "GS-A001", "detail": f"{step}({count})",
                "message": "같은 단계에서 결과 모름이 반복됐다. 자식이 외부 호출 전에 "
                           "판단 가능한 실패를 {\"effect\":\"none\"}으로 신고하거나 "
                           "실제로 pure면 pure: true 로 두라."})
    total = len(entries)
    needs_total = sum(needs.values())
    if total >= 20 and needs_total / total > status_cfg.alert_needs_human_ratio:
        alerts.append({
            "id": "GS-A002", "detail": f"{needs_total}/{total}",
            "message": "결과 모름 비율이 상한을 넘었다. status --json counts 의 "
                       "단계별 내역으로 원인 단계를 찾아라."})
    for step, info in sorted(compute_streaks(entries).items()):
        if (info["held_streak"] >= status_cfg.alert_held_streak
                and info["ok"] == 0):
            alerts.append({
                "id": "GS-A003", "detail": f"{step}({info['held_streak']})",
                "message": "이 단계가 연속 보류만 쌓였다. circuit-guard status·"
                           "budgetctl status 로 킬·서킷·쿨다운을 확인하라."})
    for item in dead_letters or []:
        alerts.append({
            "id": "GS-A004",
            "detail": f"{item.get('run')}/{item.get('step')}",
            "message": "시도가 소진됐다(DEAD_LETTER). run-journal recover 로 처리하라."})
    return alerts
