"""Async Python controller for DuplexDive's GTK3/Cairo click-through X11 overlay."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from pathlib import Path
import shutil
from typing import Any, Dict, Optional

SYSTEM_PYTHON3 = "/usr/bin/python3"
DAEMON_SCRIPT = Path(__file__).with_name("overlay_daemon.py")


class X11OverlayController:
    """Spawns and streams JSONL highlight/confirm commands to `overlay_daemon.py`."""

    def __init__(self, display_name: str | None = None, enabled: bool = True) -> None:
        self.display_name = display_name or os.environ.get("DISPLAY") or ""
        self.enabled = bool(enabled and self.display_name)
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._lock = asyncio.Lock()

    @property
    def active(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    async def start(self) -> bool:
        if not self.enabled:
            return False
        py = SYSTEM_PYTHON3 if Path(SYSTEM_PYTHON3).exists() else (shutil.which("python3") or "")
        if not py or not DAEMON_SCRIPT.exists():
            self.enabled = False
            return False
        env = dict(os.environ)
        env["DISPLAY"] = self.display_name
        try:
            self._proc = await asyncio.create_subprocess_exec(
                py,
                str(DAEMON_SCRIPT),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                env=env,
            )
            await asyncio.sleep(0.08)
            if self._proc.returncode is not None:
                self._proc = None
                self.enabled = False
                return False
            return True
        except Exception:
            self._proc = None
            self.enabled = False
            return False

    async def send(self, payload: Dict[str, Any]) -> None:
        if not self.enabled or self._proc is None or self._proc.returncode is not None or self._proc.stdin is None:
            return
        line = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        async with self._lock:
            with contextlib.suppress(Exception):
                self._proc.stdin.write(line)
                await self._proc.stdin.drain()

    async def show_target_ring(
        self,
        x: float,
        y: float,
        label: str = "",
        color: str = "cyan",
        ttl_ms: int = 1200,
    ) -> None:
        await self.send({"op": "ring", "x": round(x, 1), "y": round(y, 1), "label": label, "color": color, "ttl_ms": ttl_ms})

    async def show_widget_box(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        label: str = "",
        color: str = "emerald",
        ttl_ms: int = 1400,
    ) -> None:
        await self.send(
            {
                "op": "box",
                "x": round(x, 1),
                "y": round(y, 1),
                "w": round(w, 1),
                "h": round(h, 1),
                "label": label,
                "color": color,
                "ttl_ms": ttl_ms,
            }
        )

    async def show_voice_confirm(
        self,
        x: float,
        y: float,
        detail: str,
        w: float = 0.0,
        h: float = 0.0,
        ttl_ms: int = 25000,
    ) -> None:
        await self.send(
            {
                "op": "confirm",
                "x": round(x, 1),
                "y": round(y, 1),
                "w": round(w, 1),
                "h": round(h, 1),
                "detail": detail,
                "label": "说「确认」执行 · 说「取消」放弃",
                "ttl_ms": ttl_ms,
            }
        )

    async def clear_confirm(self) -> None:
        await self.send({"op": "clear_confirm"})

    async def show_status(self, text: str, color: str = "cyan", ttl_ms: int = 2400) -> None:
        await self.send({"op": "status", "text": text, "color": color, "ttl_ms": ttl_ms})

    async def clear(self) -> None:
        await self.send({"op": "clear"})

    async def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        with contextlib.suppress(Exception):
            if proc.stdin is not None:
                proc.stdin.write(b"quit\n")
                await proc.stdin.drain()
                proc.stdin.close()
            await asyncio.wait_for(proc.wait(), timeout=1.0)
        if proc.returncode is None:
            with contextlib.suppress(Exception):
                proc.kill()
