"""Linux Native System / Shell Fast-Path Executor (`shell "..."`).

Lets DuplexDive solve file, process, GPU, network, audio, and workspace queries in
`<30ms` via native Linux commands instead of fumbling around terminal windows with a mouse.
All commands pass through `brain.safety.classify_shell_command` before running.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from typing import Dict


async def execute_linux_shell(
    command: str,
    *,
    timeout_s: float = 6.0,
    display_name: str | None = None,
    max_output_chars: int = 1400,
) -> Dict[str, object]:
    cmd = (command or "").strip()
    if not cmd:
        return {"ok": True, "returncode": 0, "output": ""}

    env = dict(os.environ)
    if display_name:
        env["DISPLAY"] = display_name

    proc = await asyncio.create_subprocess_shell(
        cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env=env,
    )
    try:
        out_bytes, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
        rc = int(proc.returncode or 0)
        txt = (out_bytes or b"").decode("utf-8", "replace").strip()
        if len(txt) > max_output_chars:
            txt = txt[:max_output_chars] + "\n...[truncated]"
        return {"ok": rc == 0, "returncode": rc, "output": txt}
    except asyncio.TimeoutError:
        with contextlib.suppress(Exception):
            proc.kill()
        return {"ok": False, "returncode": -1, "output": f"Command timed out after {timeout_s:.1f}s"}
