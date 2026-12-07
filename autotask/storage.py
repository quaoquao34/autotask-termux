"""Persistent JSON configuration, history, and file logging."""

from __future__ import annotations

import json
import os
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from .models import EngineConfig, EngineState, HistoryEntry


def default_data_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    if base:
        return Path(base) / "autotask-termux"
    return Path.home() / ".config" / "autotask-termux"


class Storage:
    """Reads and writes AUTOTASK PRO state and configuration."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir = Path(data_dir) if data_dir else default_data_dir()
        self.config_path = self.data_dir / "config.json"
        self.history_path = self.data_dir / "history.json"
        self.log_path = self.data_dir / "autotask.log"

    def ensure_dir(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)

    def load_config(self) -> EngineConfig:
        if not self.config_path.exists():
            return EngineConfig()
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return EngineConfig.from_dict(raw)
        except (OSError, json.JSONDecodeError):
            pass
        return EngineConfig()

    def save_config(self, config: EngineConfig) -> None:
        self.ensure_dir()
        tmp = self.config_path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(config.to_dict(), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        tmp.replace(self.config_path)

    def load_history(self) -> list[HistoryEntry]:
        if not self.history_path.exists():
            return []
        try:
            raw = json.loads(self.history_path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                return [HistoryEntry.from_dict(item) for item in raw if isinstance(item, dict)]
        except (OSError, json.JSONDecodeError):
            pass
        return []

    def save_history(self, history: list[HistoryEntry], max_entries: int = 500) -> None:
        self.ensure_dir()
        trimmed = history[:max_entries]
        tmp = self.history_path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps([asdict(h) for h in trimmed], indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        tmp.replace(self.history_path)

    def populate_state_stats(self, state: EngineState) -> None:
        history = self.load_history()
        state.history = history
        state.total_tasks = len(history)
        state.ok_tasks = sum(1 for h in history if h.status == "OK")
        state.fail_tasks = sum(1 for h in history if h.status != "OK")
        state.total_earned_usd = sum(
            h.reward_usd for h in history if h.status == "OK"
        )

    def append_file_log(self, level: str, message: str) -> None:
        try:
            self.ensure_dir()
            stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(f"[{stamp}] [{level}] {message}\n")
        except OSError:
            pass
