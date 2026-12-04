"""结构化日志。

两个去向：

* ``logs/<项目>/<日期>.jsonl`` —— 机器可读，每行一个事件，含 stage/action/detail。
* 控制台 —— 人可读，通过 ``rich`` 渲染。

写 EDA 的每一步都必须过 ``Logger.event``，这样 execution_log.json 可以由日志重建。
"""

from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any


class Logger:
    def __init__(self, log_dir: Path | None = None, *, echo: bool = True, name: str = "pcb_art") -> None:
        self.name = name
        self.log_dir = log_dir
        self.echo = echo
        self._lock = threading.Lock()
        self._events: list[dict[str, Any]] = []
        if log_dir is not None:
            log_dir.mkdir(parents=True, exist_ok=True)

    # ---- 路径 ----

    @property
    def log_file(self) -> Path | None:
        if self.log_dir is None:
            return None
        return self.log_dir / f"{datetime.now():%Y-%m-%d}.jsonl"

    # ---- 记录 ----

    def event(self, stage: str, action: str, *, status: str = "ok", **detail: Any) -> dict[str, Any]:
        """记录一个事件并返回它（便于调用方一并写进自己的报告）。"""
        rec = {
            "ts": datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "logger": self.name,
            "stage": stage,
            "action": action,
            "status": status,
        }
        if detail:
            rec["detail"] = _jsonable(detail)
        with self._lock:
            self._events.append(rec)
            path = self.log_file
            if path is not None:
                with path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        if self.echo:
            _echo(rec)
        return rec

    def debug(self, stage: str, action: str, **detail: Any) -> dict[str, Any]:
        return self.event(stage, action, status="debug", **detail)

    def warn(self, stage: str, action: str, **detail: Any) -> dict[str, Any]:
        return self.event(stage, action, status="warn", **detail)

    def error(self, stage: str, action: str, **detail: Any) -> dict[str, Any]:
        return self.event(stage, action, status="error", **detail)

    # ---- 读取 ----

    @property
    def events(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._events)

    def dump(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(self.events, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return path


def _jsonable(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return repr(value)


_COLORS = {"ok": "green", "warn": "yellow", "error": "red", "debug": "dim"}


def _echo(rec: dict[str, Any]) -> None:
    try:
        from rich.console import Console

        color = _COLORS.get(rec["status"], "white")
        console = Console(highlight=False)
        detail = rec.get("detail") or {}
        tail = ""
        if detail:
            text = json.dumps(detail, ensure_ascii=False)
            tail = f" [dim]{text if len(text) <= 300 else text[:297] + '...'}[/dim]"
        console.print(
            f"[dim]{rec['ts'][11:19]}[/dim] "
            f"[{color}]{rec['status']:5s}[/{color}] "
            f"[cyan]{rec['stage']}[/cyan] · {rec['action']}{tail}"
        )
    except ImportError:  # pragma: no cover
        print(f"{rec['ts']} {rec['status']:5s} {rec['stage']} · {rec['action']} {rec.get('detail', '')}")


class NullLogger(Logger):
    def __init__(self) -> None:
        super().__init__(None, echo=False, name="null")
