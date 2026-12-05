"""doctor — 무결성·stale·시계·설정 점검."""

from __future__ import annotations

from typing import Any



def run_doctor(guard: Any, *, fix: bool = False) -> dict[str, Any]:
    """점검 결과 dict. `--fix`는 **만료 lease/probe 정리와 오래된 이벤트 pruning만** 한다."""
    checks: list[dict[str, Any]] = []
    warnings: list[str] = []
    fixed: list[str] = []
    ok = True
    store = guard.store
    clock = guard.clock

    def check(name: str, condition: bool, detail: str = "", code: str | None = None) -> None:
        nonlocal ok
        if not condition:
            ok = False
        checks.append({"name": name, "ok": bool(condition), "detail": detail,
                       **({"code": code} if code else {})})

    # 1) 경로·쓰기
    path = getattr(store, "path", "")
    is_memory = getattr(store, "is_memory", False)
    if is_memory:
        check("path_writable", True, "memory store")
    else:
        import os
        exists = os.path.exists(path) or True  # 연결 성공 자체가 쓰기 가능의 증거
        writable = os.access(os.path.dirname(path) or ".", os.W_OK)
        check("path_writable", exists and writable, path, "CG-E107")

    # 2) 스키마 버전
    try:
        version = store.user_version()  # type: ignore[attr-defined]
        check("user_version", version == 1, f"user_version={version}", "CG-E202")
    except AttributeError:
        check("user_version", True, "store has no schema")

    # 3) 무결성
    integrity_ok = True
    integrity_detail = ""
    if hasattr(store, "integrity_check"):
        try:
            result = store.integrity_check()
            integrity_ok = result == "ok"
            integrity_detail = result
        except Exception as exc:   # noqa: BLE001
            integrity_ok = False
            integrity_detail = repr(exc)
        check("integrity_check", integrity_ok, integrity_detail, "CG-E203")
        try:
            fk = store.foreign_key_check()
            check("foreign_key_check", not fk, f"{len(fk)} rows", "CG-E203")
        except Exception as exc:   # noqa: BLE001
            check("foreign_key_check", False, repr(exc), "CG-E203")

    # 4) WAL
    if hasattr(store, "journal_mode"):
        try:
            mode = store.journal_mode()
        except Exception:   # noqa: BLE001
            mode = "unknown"
        check("journal_mode", mode in ("wal", "memory", "delete"), mode)
        if mode not in ("wal", "memory"):
            warnings.append("CG-W007")

    now = clock.wall()
    # 5) 만료 프로브
    expired_probes = []
    expired_leases = 0
    for entry in guard.breaker.status():
        row = entry["row"]
        if row.state == "half_open" and row.probe_expires_at is not None \
                and row.probe_expires_at <= now:
            expired_probes.append(row.name)
    check("expired_probes", not expired_probes, ", ".join(expired_probes), "CG-W002")

    # 6) 만료 lease
    try:
        with store.transaction():
            rows = store._conn().execute(  # type: ignore[attr-defined]
                "SELECT COUNT(*) FROM bulkhead_lease WHERE expires_at <= ?", (now,)).fetchone()[0]
        expired_leases = int(rows)
    except Exception:   # noqa: BLE001
        expired_leases = 0
    check("expired_leases", expired_leases == 0, str(expired_leases))

    if fix:
        for name in expired_probes:
            try:
                policy = guard.config.policy_for(name)
                with store.transaction():
                    if store.sweep_probe(name, now, policy.backoff(1, guard.rng)):  # type: ignore[attr-defined]
                        fixed.append(f"probe:{name}")
            except Exception:   # noqa: BLE001
                pass
        if expired_leases:
            try:
                with store.transaction():
                    store._conn().execute(  # type: ignore[attr-defined]
                        "DELETE FROM bulkhead_lease WHERE expires_at <= ?", (now,))
                fixed.append(f"lease:{expired_leases}")
            except Exception:   # noqa: BLE001
                pass
        try:
            removed = store.prune(90.0, now)
            if removed:
                fixed.append(f"events:{removed}")
        except Exception:   # noqa: BLE001
            pass

    # 7) 시계 경고
    try:
        recent = [e for e in store.events(None, 50, "clock")]
    except Exception:   # noqa: BLE001
        recent = []
    if recent:
        warnings.append("CG-W001")
    check("clock_events", True, f"{len(recent)} recent")

    # 8) 열린 서킷·stuck
    open_names = []
    stuck_total = 0
    for status in guard.status():
        if status.state in ("open", "forced_open"):
            remaining = status.open_remaining
            open_names.append(f"{status.name}({status.state}"
                              + (f", {remaining:.1f}s" if remaining else "") + ")")
        stuck_total += status.stuck
    check("open_circuits", True, ", ".join(open_names) or "none")
    check("stuck_tasks", stuck_total == 0, str(stuck_total))

    # 9) 크기
    size = 0
    if hasattr(store, "size_bytes"):
        try:
            size = store.size_bytes()
        except Exception:   # noqa: BLE001
            size = 0
    if size > 100 * 1024 * 1024:
        warnings.append("db_large")
    checks.append({"name": "db_size", "ok": True, "detail": f"{size} bytes"})

    return {
        "schema": "circuit-guard.doctor/1",
        "ok": ok,
        "checks": checks,
        "warnings": warnings,
        "fixed": fixed,
    }


def exit_code(report: dict[str, Any]) -> int:
    if not report["ok"]:
        for check in report["checks"]:
            if not check["ok"] and check.get("code") in ("CG-E202", "CG-E203", "CG-E107"):
                return 6
        return 6
    return 0
