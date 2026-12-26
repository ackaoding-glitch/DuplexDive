"""Linux AT-SPI 2.0 Accessibility Tree Inspector (`0.0 px` Exact Widget Grounding).

Queries the active Linux desktop application via system `/usr/bin/python3` (`gi.repository.Atspi`)
with a tight `0.45s` timeout. Interactive widgets (`button`, `entry`, `text`, `menu item`,
`page tab`, `link`, `check box`, `combo box`) are indexed `#1..#N` with exact screen bounding
boxes so `click #N` snaps straight to the widget center with zero pixel drift.
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import shutil
from typing import Any, Dict, List

SYSTEM_PYTHON3 = "/usr/bin/python3"

_ATSPI_HELPER_CODE = r"""
import json, sys
import gi
gi.require_version("Atspi", "2.0")
from gi.repository import Atspi

INTERACTIVE_ROLES = {
    "push button", "button", "toggle button", "radio button", "check box",
    "text", "entry", "password text", "search box", "combo box",
    "menu item", "check menu item", "radio menu item", "menu",
    "page tab", "link", "list item", "tree item", "icon", "tool bar",
}

max_items = int(sys.argv[1]) if len(sys.argv) > 1 else 50
screen_w = int(sys.argv[2]) if len(sys.argv) > 2 else 3840
screen_h = int(sys.argv[3]) if len(sys.argv) > 3 else 2160

desktop = Atspi.get_desktop(0)
results = []

def walk(node, depth=0):
    if node is None or depth > 11 or len(results) >= max_items:
        return
    try:
        st = node.get_state_set()
        if not st.contains(Atspi.StateType.SHOWING) or not st.contains(Atspi.StateType.VISIBLE):
            return
    except Exception:
        return
    try:
        role = (node.get_role_name() or "").lower()
        name = (node.get_name() or "").strip()
        comp = node.get_component_iface()
        if comp is not None and (role in INTERACTIVE_ROLES or (name and depth >= 3)):
            ext = comp.get_extents(Atspi.CoordType.SCREEN)
            x, y, w, h = int(ext.x), int(ext.y), int(ext.width), int(ext.height)
            if 8 <= w <= screen_w and 8 <= h <= int(screen_h * 0.6) and 0 <= x < screen_w and 0 <= y < screen_h:
                if role in INTERACTIVE_ROLES:
                    label = name[:48]
                    if label or role in ("text", "entry", "search box", "password text"):
                        results.append({"role": role, "name": label, "x": x, "y": y, "w": w, "h": h})
        n_child = min(64, node.get_child_count())
        for i in range(n_child):
            if len(results) >= max_items:
                break
            walk(node.get_child_at_index(i), depth + 1)
    except Exception:
        return

active_apps = []
other_apps = []
for i in range(desktop.get_child_count()):
    app = desktop.get_child_at_index(i)
    if app is None:
        continue
    app_name = (app.get_name() or "").lower()
    if "duplexdive" in app_name:
        continue
    for j in range(app.get_child_count()):
        win = app.get_child_at_index(j)
        if win is None:
            continue
        try:
            wst = win.get_state_set()
            if wst.contains(Atspi.StateType.ACTIVE):
                active_apps.append(win)
            elif wst.contains(Atspi.StateType.SHOWING):
                other_apps.append(win)
        except Exception:
            continue

for w in (active_apps or other_apps[:2]):
    walk(w, 0)

print(json.dumps(results, ensure_ascii=False))
"""


@dataclass
class AtspiWidget:
    index: int
    role: str
    name: str
    x: int
    y: int
    w: int
    h: int

    @property
    def center_x(self) -> int:
        return int(round(self.x + self.w / 2.0))

    @property
    def center_y(self) -> int:
        return int(round(self.y + self.h / 2.0))

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["cx"] = self.center_x
        d["cy"] = self.center_y
        return d


async def inspect_active_widgets(
    *,
    display_name: str | None = None,
    screen_w: int = 1920,
    screen_h: int = 1080,
    max_items: int = 45,
    timeout_s: float = 0.45,
) -> List[AtspiWidget]:
    """Dump visible interactive AT-SPI 2.0 widgets of the focused window."""
    py = SYSTEM_PYTHON3 if Path(SYSTEM_PYTHON3).exists() else (shutil.which("python3") or "")
    if not py:
        return []
    env = dict(os.environ)
    if display_name:
        env["DISPLAY"] = display_name
    try:
        proc = await asyncio.create_subprocess_exec(
            py,
            "-c",
            _ATSPI_HELPER_CODE,
            str(max_items),
            str(screen_w),
            str(screen_h),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
        if proc.returncode != 0 or not stdout:
            return []
        raw_list = json.loads(stdout.decode("utf-8", "ignore").strip() or "[]")
        widgets: List[AtspiWidget] = []
        seen: set[tuple[str, str, int, int]] = set()
        for item in raw_list:
            key = (str(item.get("role")), str(item.get("name")), int(item.get("x", 0)) // 6, int(item.get("y", 0)) // 6)
            if key in seen:
                continue
            seen.add(key)
            widgets.append(
                AtspiWidget(
                    index=len(widgets) + 1,
                    role=str(item.get("role") or "widget"),
                    name=str(item.get("name") or ""),
                    x=int(item.get("x", 0)),
                    y=int(item.get("y", 0)),
                    w=int(item.get("w", 16)),
                    h=int(item.get("h", 16)),
                )
            )
            if len(widgets) >= max_items:
                break
        return widgets
    except Exception:
        return []


def format_widgets_for_prompt(
    widgets: List[AtspiWidget],
    *,
    disp_x: int = 0,
    disp_y: int = 0,
    disp_w: int = 1920,
    disp_h: int = 1080,
) -> str:
    """Format AT-SPI widgets with `#N` IDs and `0-1000` normalized centers for the VLM."""
    if not widgets:
        return "AT-SPI2 Accessibility Widgets: (none exposed by active window; use visual coordinates)"
    lines: list[str] = []
    for w in widgets:
        nx = int(round((w.center_x - disp_x) * 1000.0 / max(1, disp_w)))
        ny = int(round((w.center_y - disp_y) * 1000.0 / max(1, disp_h)))
        label = f'"{w.name}"' if w.name else "(unlabeled)"
        lines.append(f"  #{w.index} [{w.role}] {label} @norm({nx},{ny})")
    return "AT-SPI2 Exact Widgets (prefer `click #N` when target is listed below for 0px error):\n" + "\n".join(lines)
