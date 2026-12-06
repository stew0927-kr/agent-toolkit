"""Human-readable rendering of command results (§14.3)."""

from . import TOOL_NAME


def qualify_lines(result):
    if result.get("verdict") == "PLANNED":
        return ["%s  PLANNED  frozen %s  closure %s" % (
            TOOL_NAME, result.get("frozen"), result.get("closure"))]
    counts = result.get("counts") or {}
    lines = ["%s  %s  %s" % (TOOL_NAME, result.get("verdict"), result.get("code") or "")]
    lines.append("  base %s  tests %s  collected %s" % (
        (result.get("base_commit") or "")[:7], result.get("tier") or "-",
        counts.get("collected", 0)))
    for warning in result.get("warnings") or []:
        lines.append("  warn %s" % warning)
    return lines


def verify_lines(result):
    lines = ["%s  %s  round %s/%s%s" % (
        TOOL_NAME, result.get("verdict"), result.get("round"),
        result.get("max_rounds"),
        "  " + result["code"] if result.get("code") else "")]
    for check in result.get("checks") or []:
        lines.append("  %-2s %-18s %s" % (check.get("id"), check.get("name"),
                                          (check.get("status") or "").upper()))
    for warning in result.get("warnings") or []:
        lines.append("  warn %s" % warning)
    assurance = result.get("assurance") or {}
    if assurance:
        # The assurance block is part of the verdict, not a hidden extra: a
        # consumer that reads only the checks should still see what the tool
        # does *not* guarantee (audit E-4).
        lines.append("  assurance network=%s in_process_forgery=%s anchor=%s" % (
            assurance.get("network"), assurance.get("in_process_forgery"),
            assurance.get("anchor")))
    return lines


def selftest_lines(result):
    lines = ["%s  selftest  %d cases (%d skipped)" % (
        TOOL_NAME, result["cases"], result["skipped"])]
    for category, bucket in sorted(result.get("by_category", {}).items()):
        lines.append("  %-8s %d/%d" % (category, bucket["ok"], bucket["total"]))
    lines.append("  false_accept %d  false_pass %d" % (
        result["false_accept"], result["false_pass"]))
    lines.append("  false_accept_rate %s  false_pass_rate %s" % (
        result["false_accept_rate"], result["false_pass_rate"]))
    return lines
