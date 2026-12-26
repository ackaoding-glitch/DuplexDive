"""Pure-Linux Dual-Engine Visual & Conversation Planner (`DuplexDive Brain`).

Strictly separates three execution modes so DuplexDive never performs gratuitous
or stupid mouse clicks during conversation, and hits sub-5px / 0px precision when acting:
  1. Pure Conversation / Screen Q&A -> `say "..."` + `done "..."` (ZERO mouse clicks!)
  2. Linux System / Shell Fast-Path -> `say "..."` + `shell "..."` (<30ms system execution)
  3. Pinpoint GUI Grounding ->
       - Window raise: `open "飞书"` (`_NET_ACTIVE_WINDOW` in <15ms, never blind `Super` key)
       - Exact widget snap: `click #N` (AT-SPI 2.0 accessibility bounding box center = 0.0px error)
       - Visual coordinate click: `click X Y` (`0-1000` norm1000 grid + hollow magenta cursor bullseye)
"""

from __future__ import annotations

import base64
import contextlib
from dataclasses import dataclass, field
import os
import re
import shlex
import time
from typing import Any, Dict, List, Optional

import httpx

NORM1000_MODEL_HINTS = ("glm-4v", "glm-4.5v", "glm-4.6v", "glm-4.1v", "qwen", "ui-tars", "uitars", "gemini")

SYSTEM_PROMPT = """You are DuplexDive, a real-time full-duplex voice & screen computer-use agent built natively for Linux workstations.
The user speaks to you aloud while sharing their Linux X11 screen. A hollow bright-magenta bullseye ring marks the current mouse cursor position without hiding what is underneath.

CRITICAL ROUTING RULES (READ CAREFULLY):
1. PURE CONVERSATION / SCREEN Q&A (NO GUI CLICKS!):
   - If the user is greeting you, chatting, asking a question, or asking you to read/explain what is currently visible on the screen (e.g., "你好", "屏幕上现在是什么", "帮我看看这封邮件写了啥"), emit ONLY `say "..."` and `done "answered"`.
   - NEVER move or click the mouse when no UI interaction was requested!
2. LINUX SHELL FAST-PATH (`shell "..."`):
   - If the user asks about Linux system info, GPU/CPU/RAM/disk usage, running processes, git status, files, or audio/network state, prefer `shell "..."` with a clean read-only Linux command (e.g., `nvidia-smi`, `free -h`, `git status`, `ls -la`) instead of clicking around a terminal!
3. PINPOINT LINUX GUI CONTROL:
   - To switch to or launch an application (e.g., 飞书/Feishu, Chrome, Terminal, VS Code), ALWAYS use `open "AppName"`. NEVER press `win`/`Super` to hunt for apps!
   - If the target button/input appears in the `AT-SPI2 Exact Widgets` list (`#1`, `#2`, ...), ALWAYS prefer `click #N` for 0-pixel exact clicking!
   - Otherwise, use visual coordinates `X Y` in the `0..1000` normalized screen grid (`0 0` = top-left, `1000 1000` = bottom-right, `500 500` = exact screen center). Look carefully at the hollow magenta cursor bullseye `@norm(cx, cy)` as your local ruler!
   - If the user asks you to "point out" or "show me where X is" without clicking, use `highlight X Y "Label"`.

OUTPUT FORMAT — emit ONLY plain command lines (no markdown fences, no prose explanations):
  say "Concise natural spoken reply in the user's language (no raw numbers/coordinates)"
  open "AppName or https://url"
  click #N
  click X Y "optional target label"
  double X Y "optional target label"
  right_click X Y "optional target label"
  move X Y
  drag X1 Y1 X2 Y2
  scroll X Y DX DY
  type "text to type"
  press KEY_OR_CHORD
  shell "linux command"
  highlight X Y "label"
  wait MS
  done "short summary"

GUIDELINES:
- Always start the first step of a user turn with ONE short, natural `say "..."` line (<40 chars) acknowledging or answering.
- Emit only the immediate atomic action(s) you can verify on the current screenshot; if clicking opens a new menu/window, stop after that click (do NOT emit `done` yet) so you will receive a fresh post-action screenshot!
- Emit `done "..."` ONLY when the user's request is completely fulfilled (or when answering a pure question).
"""


def auto_resolve_vlm_config() -> tuple[str, str, str, str]:
    """Return `(model, base_url, api_key, coord_space)` from DuplexDive environment variables."""
    model = os.environ.get("DUPLEXDIVE_VLM_MODEL", "").strip() or "glm-4.5v"
    base_url = os.environ.get("DUPLEXDIVE_VLM_BASE_URL", "").strip() or "https://open.bigmodel.cn/api/paas/v4"
    api_key = os.environ.get("DUPLEXDIVE_VLM_API_KEY", "").strip()
    coord_space = os.environ.get("DUPLEXDIVE_COORD_SPACE", "auto").strip().lower() or "auto"

    return model, base_url.rstrip("/"), api_key, coord_space


def uses_norm1000(model: str, coord_space: str) -> bool:
    if coord_space == "norm1000":
        return True
    if coord_space == "pixels":
        return False
    ml = (model or "").lower()
    return any(h in ml for h in NORM1000_MODEL_HINTS)


_WIDGET_REF_RE = re.compile(r"^#(\d+)$")


def parse_dsl_lines(
    raw_text: str,
    *,
    norm1000: bool,
    disp_x: int,
    disp_y: int,
    disp_w: int,
    disp_h: int,
    img_w: int,
    img_h: int,
    widgets_by_idx: Optional[Dict[int, Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Parse VLM DSL lines and map `norm1000` / image-pixel / `#N` widget refs to physical X11 coordinates."""
    widgets = widgets_by_idx or {}
    actions: List[Dict[str, Any]] = []

    def _to_phys(rx: float, ry: float) -> tuple[float, float]:
        if norm1000:
            nx = max(0.0, min(1000.0, float(rx)))
            ny = max(0.0, min(1000.0, float(ry)))
            return (
                round(disp_x + (nx / 1000.0) * disp_w, 1),
                round(disp_y + (ny / 1000.0) * disp_h, 1),
            )
        px = max(0.0, min(float(max(1, img_w - 1)), float(rx)))
        py = max(0.0, min(float(max(1, img_h - 1)), float(ry)))
        return (
            round(disp_x + (px / max(1.0, float(img_w))) * disp_w, 1),
            round(disp_y + (py / max(1.0, float(img_h))) * disp_h, 1),
        )

    for raw_line in (raw_text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("```") or line.startswith("#"):
            continue
        # Strip accidental bullet prefixes like "- click 500 500"
        if line.startswith(("- ", "* ")):
            line = line[2:].strip()

        try:
            tokens = shlex.split(line)
        except ValueError:
            # Handle unmatched quote gracefully
            tokens = line.split()
        if not tokens:
            continue

        verb = tokens[0].lower()
        rest_quoted = line[len(tokens[0]) :].strip().strip('"').strip("'")

        if verb == "say" and rest_quoted:
            actions.append({"op": "say", "text": " ".join(tokens[1:]) if len(tokens) == 2 else rest_quoted})
        elif verb == "done":
            actions.append({"op": "done", "summary": " ".join(tokens[1:]) if len(tokens) > 1 else "completed"})
        elif verb == "open" and len(tokens) >= 2:
            actions.append({"op": "open", "target": " ".join(tokens[1:])})
        elif verb == "shell" and len(tokens) >= 2:
            cmd_str = tokens[1] if len(tokens) == 2 else line[len(tokens[0]) :].strip()
            if len(cmd_str) >= 2 and cmd_str[0] == cmd_str[-1] and cmd_str[0] in ('"', "'"):
                cmd_str = cmd_str[1:-1]
            actions.append({"op": "shell", "command": cmd_str})
        elif verb == "type" and len(tokens) >= 2:
            txt = tokens[1] if len(tokens) == 2 else rest_quoted
            actions.append({"op": "type", "text": txt})
        elif verb == "press" and len(tokens) >= 2:
            actions.append({"op": "press", "key": tokens[1]})
        elif verb == "wait" and len(tokens) >= 2:
            with contextlib.suppress(ValueError):
                actions.append({"op": "wait", "ms": max(20, min(5000, int(float(tokens[1]))))})
        elif verb in ("click", "double", "right_click", "move", "highlight"):
            if len(tokens) >= 2 and (m := _WIDGET_REF_RE.match(tokens[1])):
                w_idx = int(m.group(1))
                w = widgets.get(w_idx)
                if w is not None:
                    actions.append(
                        {
                            "op": verb if verb != "highlight" else "highlight",
                            "x": float(w["cx"]),
                            "y": float(w["cy"]),
                            "w": float(w.get("w", 0)),
                            "h": float(w.get("h", 0)),
                            "widget_index": w_idx,
                            "label": str(w.get("name") or f"#{w_idx} {w.get('role', '')}").strip(),
                            "source": "atspi",
                        }
                    )
                    continue
            if len(tokens) >= 3:
                with contextlib.suppress(ValueError):
                    px, py = _to_phys(float(tokens[1]), float(tokens[2]))
                    lbl = " ".join(tokens[3:]) if len(tokens) >= 4 else ""
                    actions.append({"op": verb, "x": px, "y": py, "w": 0.0, "h": 0.0, "label": lbl, "source": "vlm"})
        elif verb == "drag" and len(tokens) >= 5:
            with contextlib.suppress(ValueError):
                x1, y1 = _to_phys(float(tokens[1]), float(tokens[2]))
                x2, y2 = _to_phys(float(tokens[3]), float(tokens[4]))
                actions.append({"op": "drag", "x1": x1, "y1": y1, "x2": x2, "y2": y2})
        elif verb == "scroll" and len(tokens) >= 5:
            with contextlib.suppress(ValueError):
                px, py = _to_phys(float(tokens[1]), float(tokens[2]))
                dx, dy = int(float(tokens[3])), int(float(tokens[4]))
                actions.append({"op": "scroll", "x": px, "y": py, "dx": dx, "dy": dy})

    return actions


@dataclass
class DuplexDivePlanner:
    """Stateless-client + multi-turn conversational visual planner."""

    model: str = ""
    base_url: str = ""
    api_key: str = ""
    coord_space: str = "auto"
    history: List[Dict[str, str]] = field(default_factory=list)
    _http: Optional[httpx.AsyncClient] = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        m, u, k, cs = auto_resolve_vlm_config()
        self.model = self.model or m
        self.base_url = (self.base_url or u).rstrip("/")
        self.api_key = self.api_key or k
        self.coord_space = self.coord_space if self.coord_space != "auto" else cs

    @property
    def is_norm1000(self) -> bool:
        return uses_norm1000(self.model, self.coord_space)

    async def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(
                trust_env=False,
                timeout=httpx.Timeout(35.0, connect=5.0),
                limits=httpx.Limits(max_connections=6, max_keepalive_connections=3),
            )
        return self._http

    async def close(self) -> None:
        if self._http is not None:
            with contextlib.suppress(Exception):
                await self._http.aclose()
            self._http = None

    def record_turn_memory(self, role: str, summary: str) -> None:
        s = (summary or "").strip()
        if not s:
            return
        self.history.append({"role": role, "text": s[:320]})
        if len(self.history) > 14:
            self.history = self.history[-14:]

    async def plan_step(
        self,
        *,
        user_goal: str,
        step_idx: int,
        jpeg_bytes: bytes,
        img_w: int,
        img_h: int,
        disp_x: int,
        disp_y: int,
        disp_w: int,
        disp_h: int,
        cursor_phys: tuple[int, int],
        windows_summary: str,
        atspi_prompt: str,
        widgets_by_idx: Dict[int, Dict[str, Any]],
        step_trace: List[str],
    ) -> Dict[str, Any]:
        """Run one VLM planning step and return parsed physical actions + raw DSL + latency."""
        if not self.api_key:
            return {
                "actions": [
                    {
                        "op": "say",
                        "text": "尚未配置视觉模型 API Key，请在环境变量设置 DUPLEXDIVE_VLM_API_KEY。",
                    },
                    {"op": "done", "summary": "missing_api_key"},
                ],
                "raw": "",
                "latency_ms": 0.0,
            }

        norm_mode = self.is_norm1000
        cx_p, cy_p = cursor_phys
        if norm_mode:
            cx_n = int(round((cx_p - disp_x) * 1000.0 / max(1, disp_w)))
            cy_n = int(round((cy_p - disp_y) * 1000.0 / max(1, disp_h)))
            coord_hint = f"Coordinate grid: 0..1000 normalized (`norm1000`). Current magenta cursor bullseye: @norm({cx_n}, {cy_n})."
        else:
            cx_i = int(round((cx_p - disp_x) * img_w / max(1, disp_w)))
            cy_i = int(round((cy_p - disp_y) * img_h / max(1, disp_h)))
            coord_hint = f"Coordinate grid: image pixels ({img_w}x{img_h}). Current magenta cursor bullseye: ({cx_i}, {cy_i})."

        mem_lines = [f"- {m['role']}: {m['text']}" for m in self.history[-8:]]
        mem_block = ("Recent conversation memory:\n" + "\n".join(mem_lines) + "\n\n") if mem_lines else ""
        trace_block = (
            "Actions already executed in this turn:\n" + "\n".join(f"  {i+1}. {t}" for i, t in enumerate(step_trace)) + "\n\n"
            if step_trace
            else ""
        )

        user_context = (
            f"{mem_block}"
            f"{windows_summary}\n"
            f"{coord_hint}\n"
            f"{atspi_prompt}\n\n"
            f"{trace_block}"
            f"Current user spoken request (step {step_idx + 1}): {user_goal}\n"
            "Emit ONLY valid DuplexDive DSL lines now:"
        )

        content: List[Dict[str, Any]] = [{"type": "text", "text": user_context}]
        if jpeg_bytes:
            b64 = base64.b64encode(jpeg_bytes).decode("ascii")
            content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})

        body: Dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": content},
            ],
            "temperature": 0.1,
            "max_tokens": 360,
        }
        if any(tag in self.model.lower() for tag in ("glm-4.5v", "glm-4.6v")):
            body["thinking"] = {"type": "disabled"}

        t0 = time.perf_counter()
        client = await self._client()
        resp = await client.post(
            f"{self.base_url}/chat/completions",
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            json=body,
        )
        resp.raise_for_status()
        data = resp.json()
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)

        raw = ""
        choices = data.get("choices") or []
        if choices:
            msg = choices[0].get("message") or {}
            raw = str(msg.get("content") or "").strip()

        actions = parse_dsl_lines(
            raw,
            norm1000=norm_mode,
            disp_x=disp_x,
            disp_y=disp_y,
            disp_w=disp_w,
            disp_h=disp_h,
            img_w=img_w,
            img_h=img_h,
            widgets_by_idx=widgets_by_idx,
        )
        return {"actions": actions, "raw": raw, "latency_ms": latency_ms}
