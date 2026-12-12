"""가짜 /fire HTTP 서버 (본체는 support에 있다)."""

from __future__ import annotations

from support import start_fake_server, stop_servers  # noqa: F401

__all__ = ["start_fake_server", "stop_servers"]
