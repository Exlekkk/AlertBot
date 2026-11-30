"""Independent event log and replay. Default: local file only, not sent outward."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Iterable

# Independent of formal state files and Telegram. Default stays off.
DEFAULT_LOG_PATH = "logs/event_sidecar.jsonl"
ENV_ENABLED = "AMST_EVENT_SIDECAR_ENABLED"
ENV_PATH = "AMST_EVENT_SIDECAR_PATH"


def sidecar_enabled() -> bool:
    return os.environ.get(ENV_ENABLED, "0").strip() == "1"


def sidecar_path(path: str | os.PathLike[str] | None = None) -> Path:
    raw = path or os.environ.get(ENV_PATH) or DEFAULT_LOG_PATH
    return Path(raw)


def write_event(
    record: dict[str, Any],
    *,
    path: str | os.PathLike[str] | None = None,
    enabled: bool | None = None,
) -> bool:
    """Append one JSONL record when explicitly enabled. Never sends externally."""
    if enabled is None:
        enabled = sidecar_enabled()
    if not enabled:
        return False
    target = sidecar_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(record)
    payload.setdefault("channel", "sidecar")
    payload.setdefault("external_send", False)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=True, sort_keys=True) + "\n")
    return True


def replay_events(path: str | os.PathLike[str] | None = None) -> list[dict[str, Any]]:
    target = sidecar_path(path)
    if not target.exists():
        return []
    rows: list[dict[str, Any]] = []
    with target.open("r", encoding="utf-8") as handle:
        for line in handle:
            text = line.strip()
            if not text:
                continue
            rows.append(json.loads(text))
    return rows


def iter_events(path: str | os.PathLike[str] | None = None) -> Iterable[dict[str, Any]]:
    yield from replay_events(path)


__all__ = [
    "DEFAULT_LOG_PATH",
    "ENV_ENABLED",
    "ENV_PATH",
    "iter_events",
    "replay_events",
    "sidecar_enabled",
    "sidecar_path",
    "write_event",
]
