"""리포트 렌더 (`docs/PLAN.md` §9.1·§9.2) — 쓰지 않는다."""

from __future__ import annotations

from typing import Any

from .jsonio import one_line, sanitize
from .models import Report
from .timeutil import human_age, iso_z
from .units import format_pct

LIMITATIONS: tuple[str, ...] = (
    "사용량을 읽지 않습니다 — `Settings > Usage` 숫자를 사람이 `snapshot`으로 옮겨 적어야 합니다.",
    "비용 ≠ 쿼터 — `total_cost_usd`는 API 환산 추정이고 구독 사용량의 %가 아닙니다.",
    "귀속은 근사입니다 — `routines`·모델 규칙이 없으면 `pool_used`를 모르고 예산만 봅니다.",
)


def _section(lines: list[str], number: int, title: str) -> None:
    lines.append("")
    lines.append(f"## {number}. {title}")


def render_markdown(report: Report, *, max_rows: int = 200) -> str:
    """절 번호와 제목이 고정된 Markdown(테스트가 `## 4. 풀`을 찾는다)."""
    now = report.generated_at
    lines: list[str] = [f"# quota-pool-guard report — {iso_z(now)}"]

    _section(lines, 1, "창(window)")
    if report.weekly is None:
        lines.append("- 주간: 없음")
    else:
        weekly = report.weekly
        reset = "" if weekly.reset_at is None else f", 리셋 {iso_z(weekly.reset_at)}"
        lines.append(
            f"- 주간: 사용 {format_pct(weekly.used_ppm)} / 잔여 "
            f"{format_pct(weekly.remaining_ppm())} "
            f"(스냅샷 {human_age(weekly.age_sec(now))} 전{reset})"
        )
    if report.session is None:
        lines.append("- 세션(5h): 없음")
    else:
        session = report.session
        lines.append(
            f"- 세션(5h): 사용 {format_pct(session.used_ppm)} / 잔여 "
            f"{format_pct(session.remaining_ppm())} "
            f"(스냅샷 {human_age(session.age_sec(now))} 전)"
        )

    _section(lines, 2, "소모")
    burn = report.burn
    baseline = "없음" if burn.baseline_ppm is None else (
        f"{format_pct(burn.baseline_ppm)}({burn.baseline_days}일, {burn.baseline_ppm}ppm)"
    )
    lines.append(
        f"- 최근 24h {format_pct(burn.last24h_ppm)} / 기저 {baseline} / "
        f"최근 완결일 {format_pct(burn.last_day_ppm)}"
    )
    if burn.projection_exhaustion_at is None:
        lines.append("- 예측: 계산할 소모가 없습니다")
    else:
        days = burn.projection_days_x1000 or 0
        lines.append(
            f"- 예측: {days / 1000:.2f}일 뒤 소진({iso_z(burn.projection_exhaustion_at)})"
            f"  [{'기저 기준' if burn.baseline_ppm else '최근 24h 기준'}]"
        )
    if burn.insufficient:
        lines.append("- 기저를 계산할 날이 부족합니다(급증 탐지 생략, QPG-W005)")

    _section(lines, 3, "사다리")
    remaining = None if report.weekly is None else report.weekly.remaining_ppm()
    if remaining is None:
        lines.append("- unknown (주간 스냅샷이 없습니다)")
    else:
        lines.append(f"- {report.ladder} (잔여 {format_pct(remaining)})")

    _section(lines, 4, "풀")
    lines.append("| pool | 예산 | 사용 | 여유 | 홀드 | 마지막 판정 |")
    lines.append("|---|---:|---:|---:|---:|---|")
    for status in report.pools:
        used = "-" if status.used_ppm is None else format_pct(status.used_ppm)
        headroom = "-" if status.headroom_ppm is None else format_pct(status.headroom_ppm)
        lines.append(
            f"| {status.pool} | {format_pct(status.budget_ppm)} | {used} | {headroom} | "
            f"{status.holds} | {status.last_verdict or '-'} |"
        )

    _section(lines, 5, "동결(활성 홀드)")
    if not report.holds:
        lines.append("- 없음")
    else:
        for hold in report.holds[:max_rows]:
            lines.append(
                f"- {hold.hold_id[:8]}… {hold.pool} {hold.kind} "
                f"만료 {iso_z(hold.expires_at)} ({human_age(hold.seconds_left(now))} 남음) — "
                f"{one_line(hold.reason, limit=120)}"
            )

    _section(lines, 6, "이상 급증")
    if not report.anomalies:
        lines.append("- 없음")
    else:
        shown = report.anomalies[:max_rows]
        for anomaly in shown:
            lines.append(
                f"- {anomaly.day_start} {anomaly.severity} {format_pct(anomaly.day_ppm)} "
                f"(기저 {format_pct(anomaly.baseline_ppm)}, ×{anomaly.ratio_ppm / 1_000_000:.2f}) "
                f"원인 후보 1위 {anomaly.top_cause}({anomaly.confidence})"
            )
        hidden = len(report.anomalies) - len(shown)
        if hidden > 0:
            lines.append(f"- {hidden}건 생략(최근 {len(shown)}건만 표시)")

    _section(lines, 7, "수집 상태")
    if not report.ingestion:
        lines.append("- 없음")
    else:
        for counts in report.ingestion:
            lines.append(
                f"- {counts.source}: {counts.lines_seen}줄 / 수락 {counts.accepted} / "
                f"건너뜀 {counts.skipped} / 실패 {counts.failed}"
                + ("" if counts.error_code is None else f" ({counts.error_code})")
                + f" — {one_line(counts.path, limit=120)}"
            )

    _section(lines, 8, "무결성")
    lines.append(
        f"- chain seq {report.chain_seq} · 검증 {'OK' if report.chain_verified else '실패'}"
    )

    _section(lines, 9, "한계·주의")
    for item in LIMITATIONS:
        lines.append(f"- {item}")
    if report.warnings:
        lines.append("")
        lines.append("경고: " + ", ".join(report.warnings))

    lines.append("")
    return sanitize("\n".join(lines))


def to_dict(report: Report) -> dict[str, Any]:
    return report.to_dict()


def render_summary(report: Report) -> str:
    """사람용 한 줄 요약."""
    weekly = report.weekly
    remaining = "없음" if weekly is None else format_pct(weekly.remaining_ppm())
    return f"사다리 {report.ladder} · 주간 잔여 {remaining} · 활성 홀드 {len(report.holds)}건"
