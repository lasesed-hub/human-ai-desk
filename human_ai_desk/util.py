"""Shared helpers: home directory resolution, timestamps, atomic writes, audit log."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Mapping, Optional

ENV_HOME = "HUMAN_AI_DESK_HOME"
DEFAULT_HOME_DIRNAME = ".human-ai-desk"


def resolve_home(arg: Optional[str] = None) -> Path:
    """Resolve the state directory: ``--home`` > ``HUMAN_AI_DESK_HOME`` > ``~/.human-ai-desk``."""
    if arg:
        return Path(arg).expanduser().resolve()
    env = os.environ.get(ENV_HOME)
    if env:
        return Path(env).expanduser().resolve()
    return (Path.home() / DEFAULT_HOME_DIRNAME).resolve()


def now_iso() -> str:
    """Local timezone ISO-8601 timestamp with second precision."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def iso_after(seconds: float) -> str:
    """ISO-8601 timestamp ``seconds`` from now (local timezone)."""
    return (datetime.now().astimezone() + timedelta(seconds=float(seconds))).isoformat(timespec="seconds")


def atomic_write_text(path: Path, text: str, executable: bool = False) -> Path:
    """Write ``text`` to ``path`` atomically (temp file in the same dir + ``os.replace``)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_name, 0o755 if executable else 0o644)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return path


def append_audit(home: Path, event: Mapping[str, Any]) -> Path:
    """Append one JSON line to ``<home>/audit.jsonl`` (local audit trail)."""
    home = Path(home)
    path = home / "audit.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"ts": now_iso()}
    record.update(event)
    line = json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(line)
    return path


def read_audit(home: Path, limit: int = 20) -> list:
    """Return up to ``limit`` most recent audit events (oldest first)."""
    path = Path(home) / "audit.jsonl"
    if not path.exists():
        return []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    events = []
    for line in lines[-limit:]:
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return events
