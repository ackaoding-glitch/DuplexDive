"""Pure-Linux X11 Screen Capture & XTest Input Driver (`python-xlib` + `mss`).

Works identically on both the user's primary physical X11 display (`:0` / `:1`)
and DuplexDive's isolated Shadow Virtual Desktop (`Xephyr :99`).
"""

from __future__ import annotations

from dataclasses import dataclass
import os
import shutil
import subprocess
import threading
import time
from typing import Optional

from PIL import Image

_X11_KEYSYM_NAMES: dict[str, str] = {
    "return": "Return",
    "enter": "Return",
    "tab": "Tab",
    "space": "space",
    "backspace": "BackSpace",
    "delete": "BackSpace",
    "forwarddelete": "Delete",
    "del": "Delete",
    "escape": "Escape",
    "esc": "Escape",
    "home": "Home",
    "end": "End",
    "pageup": "Prior",
    "pgup": "Prior",
    "pagedown": "Next",
    "pgdn": "Next",
    "left": "Left",
    "right": "Right",
    "up": "Up",
    "down": "Down",
    "capslock": "Caps_Lock",
    "super": "Super_L",
    "cmd": "Super_L",
    "win": "Super_L",
    "shift": "Shift_L",
    "alt": "Alt_L",
    "option": "Alt_L",
    "ctrl": "Control_L",
    "control": "Control_L",
    "=": "equal",
    "+": "plus",
    "-": "minus",
    "[": "bracketleft",
    "]": "bracketright",
    "'": "apostrophe",
    ";": "semicolon",
    "\\": "backslash",
    ",": "comma",
    "/": "slash",
    ".": "period",
    "`": "grave",
    **{f"f{i}": f"F{i}" for i in range(1, 13)},
}

_BUTTON_MAP: dict[str, int] = {"left": 1, "middle": 2, "right": 3}


@dataclass
class X11Geometry:
    display_name: str
    x: int
    y: int
    width: int
    height: int


class X11InputDriver:
    """Thread-safe X11 XTest mouse/keyboard controller + fast screen capture."""

    def __init__(self, display_name: str | None = None, live: bool = True) -> None:
        self.display_name = display_name or os.environ.get("DISPLAY") or ":0"
        self.live = bool(live)
        self._lock = threading.Lock()
        self._display = None
        self._root = None
        self._scratch_keycode = 255
        self._X = None
        self._XK = None
        self._xtest = None

        from Xlib import X, XK
        from Xlib import display as xdisplay
        from Xlib.ext import xtest

        self._X = X
        self._XK = XK
        self._xtest = xtest
        self._display = xdisplay.Display(self.display_name)
        self._root = self._display.screen().root
        self._scratch_keycode = self._pick_scratch_keycode()

    def close(self) -> None:
        with self._lock:
            if self._display is not None:
                try:
                    self._display.close()
                except Exception:
                    pass
                self._display = None

    def _pick_scratch_keycode(self) -> int:
        assert self._display is not None
        min_kc = self._display.display.info.min_keycode
        max_kc = self._display.display.info.max_keycode
        mapping = self._display.get_keyboard_mapping(min_kc, max_kc - min_kc + 1)
        for offset in range(len(mapping) - 1, -1, -1):
            if all(v == 0 for v in mapping[offset]):
                return int(min_kc + offset)
        return int(max_kc)

    def geometry(self) -> X11Geometry:
        with self._lock:
            assert self._root is not None
            g = self._root.get_geometry()
            # Check RandR primary monitor if multi-head, fallback to root geometry
            try:
                from Xlib.ext import randr

                res = randr.get_screen_resources(self._root)
                for crtc_id in res.crtcs:
                    info = randr.get_crtc_info(self._root, crtc_id, res.config_timestamp)
                    if info.width >= 320 and info.height >= 240 and len(info.outputs) > 0:
                        return X11Geometry(self.display_name, int(info.x), int(info.y), int(info.width), int(info.height))
            except Exception:
                pass
            return X11Geometry(self.display_name, 0, 0, int(g.width), int(g.height))

    def cursor_position(self) -> tuple[int, int]:
        with self._lock:
            assert self._root is not None
            qp = self._root.query_pointer()
            return int(qp.root_x), int(qp.root_y)

    def grab_rgb(self, geom: Optional[X11Geometry] = None) -> Image.Image:
        g = geom or self.geometry()
        region = {"left": int(g.x), "top": int(g.y), "width": int(g.width), "height": int(g.height)}
        import mss

        try:
            with mss.mss(display=self.display_name) as sct:
                shot = sct.grab(region)
                return Image.frombytes("RGB", shot.size, shot.rgb)
        except TypeError:
            with mss.mss() as sct:
                shot = sct.grab(region)
                return Image.frombytes("RGB", shot.size, shot.rgb)

    def _resolve_keycode(self, key: str) -> tuple[int, bool]:
        assert self._display is not None and self._XK is not None
        k = key.strip()
        sym_name = _X11_KEYSYM_NAMES.get(k.lower())
        need_shift = False
        if sym_name is not None:
            ks = self._XK.string_to_keysym(sym_name)
        elif len(k) == 1:
            ks = self._XK.string_to_keysym(k)
            if ks == 0:
                cp = ord(k)
                ks = cp if cp <= 0xFF else (0x01000000 | cp)
        else:
            ks = self._XK.string_to_keysym(k)
        if ks == 0:
            raise ValueError(f"Unsupported X11 key: {key!r}")
        kc = self._display.keysym_to_keycode(ks)
        if kc:
            plain_ks = self._display.keycode_to_keysym(kc, 0)
            shift_ks = self._display.keycode_to_keysym(kc, 1)
            if plain_ks != ks and shift_ks == ks:
                need_shift = True
            return int(kc), need_shift
        self._display.change_keyboard_mapping(self._scratch_keycode, [(ks, ks, ks, ks)])
        self._display.sync()
        return int(self._scratch_keycode), False

    def move(self, x: float, y: float) -> None:
        if not self.live:
            return
        with self._lock:
            self._xtest.fake_input(self._display, self._X.MotionNotify, x=int(round(x)), y=int(round(y)))
            self._display.sync()

    def click(self, x: float, y: float, button: str = "left", count: int = 1) -> None:
        if not self.live:
            return
        btn = _BUTTON_MAP.get(button, 1)
        ix, iy = int(round(x)), int(round(y))
        with self._lock:
            self._xtest.fake_input(self._display, self._X.MotionNotify, x=ix, y=iy)
            self._display.sync()
            time.sleep(0.015)
            for idx in range(max(1, count)):
                self._xtest.fake_input(self._display, self._X.ButtonPress, btn)
                self._display.sync()
                time.sleep(0.025)
                self._xtest.fake_input(self._display, self._X.ButtonRelease, btn)
                self._display.sync()
                if idx + 1 < count:
                    time.sleep(0.045)

    def drag(self, x1: float, y1: float, x2: float, y2: float, steps: int = 14) -> None:
        if not self.live:
            return
        with self._lock:
            self._xtest.fake_input(self._display, self._X.MotionNotify, x=int(round(x1)), y=int(round(y1)))
            self._display.sync()
            time.sleep(0.02)
            self._xtest.fake_input(self._display, self._X.ButtonPress, 1)
            self._display.sync()
            for s in range(1, max(2, steps) + 1):
                t = s / float(max(2, steps))
                mx = int(round(x1 + (x2 - x1) * t))
                my = int(round(y1 + (y2 - y1) * t))
                self._xtest.fake_input(self._display, self._X.MotionNotify, x=mx, y=my)
                self._display.sync()
                time.sleep(0.012)
            self._xtest.fake_input(self._display, self._X.ButtonRelease, 1)
            self._display.sync()

    def scroll(self, x: float, y: float, dx: int = 0, dy: int = 0) -> None:
        if not self.live:
            return
        with self._lock:
            self._xtest.fake_input(self._display, self._X.MotionNotify, x=int(round(x)), y=int(round(y)))
            if dy != 0:
                # Positive dy scrolls up (button 4), negative dy scrolls down (button 5)
                btn = 4 if dy > 0 else 5
                for _ in range(min(30, abs(int(dy)))):
                    self._xtest.fake_input(self._display, self._X.ButtonPress, btn)
                    self._xtest.fake_input(self._display, self._X.ButtonRelease, btn)
            if dx != 0:
                btn = 7 if dx > 0 else 6
                for _ in range(min(30, abs(int(dx)))):
                    self._xtest.fake_input(self._display, self._X.ButtonPress, btn)
                    self._xtest.fake_input(self._display, self._X.ButtonRelease, btn)
            self._display.sync()

    def press(self, key_combo: str) -> None:
        """Press a single key (`Return`, `Escape`) or chord (`ctrl+l`, `ctrl+shift+t`)."""
        if not self.live:
            return
        parts = [p.strip() for p in key_combo.replace("-", "+").split("+") if p.strip()]
        if key_combo.strip() in ("+", "-"):
            parts = [key_combo.strip()]
        if not parts:
            return
        with self._lock:
            resolved = [self._resolve_keycode(p) for p in parts]
            shift_kc = self._display.keysym_to_keycode(self._XK.XK_Shift_L)
            # Press modifiers + final key
            for kc, need_shift in resolved:
                if need_shift and shift_kc:
                    self._xtest.fake_input(self._display, self._X.KeyPress, shift_kc)
                self._xtest.fake_input(self._display, self._X.KeyPress, kc)
            self._display.sync()
            time.sleep(0.02)
            for kc, need_shift in reversed(resolved):
                self._xtest.fake_input(self._display, self._X.KeyRelease, kc)
                if need_shift and shift_kc:
                    self._xtest.fake_input(self._display, self._X.KeyRelease, shift_kc)
            self._display.sync()

    def _paste_via_clipboard(self, text: str) -> bool:
        """Fast CJK/Unicode paste via `xclip` or `xsel` on the target X11 display."""
        env = dict(os.environ, DISPLAY=self.display_name)
        tool = None
        if shutil.which("xclip"):
            tool = ["xclip", "-selection", "clipboard"]
        elif shutil.which("xsel"):
            tool = ["xsel", "--clipboard", "--input"]
        if tool is None:
            return False
        try:
            subprocess.run(tool, input=text.encode("utf-8"), env=env, timeout=1.2, check=True)
            time.sleep(0.025)
            self.press("ctrl+v")
            time.sleep(0.03)
            return True
        except Exception:
            return False

    def type_text(self, text: str) -> None:
        if not self.live or not text:
            return
        has_non_ascii = any(ord(ch) > 127 for ch in text)
        if has_non_ascii and self._paste_via_clipboard(text):
            return
        with self._lock:
            shift_kc = self._display.keysym_to_keycode(self._XK.XK_Shift_L)
            for ch in text:
                if ch == "\n":
                    kc, _ = self._resolve_keycode("Return")
                    self._xtest.fake_input(self._display, self._X.KeyPress, kc)
                    self._xtest.fake_input(self._display, self._X.KeyRelease, kc)
                    self._display.sync()
                    continue
                if ch == "\t":
                    kc, _ = self._resolve_keycode("Tab")
                    self._xtest.fake_input(self._display, self._X.KeyPress, kc)
                    self._xtest.fake_input(self._display, self._X.KeyRelease, kc)
                    self._display.sync()
                    continue
                cp = ord(ch)
                ks = cp if (0x20 <= cp <= 0x7E) else (0x01000000 | cp)
                kc = self._display.keysym_to_keycode(ks)
                need_shift = False
                if kc:
                    plain_ks = self._display.keycode_to_keysym(kc, 0)
                    shift_ks = self._display.keycode_to_keysym(kc, 1)
                    if plain_ks != ks and shift_ks == ks:
                        need_shift = True
                else:
                    kc = self._scratch_keycode
                    self._display.change_keyboard_mapping(kc, [(ks, ks, ks, ks)])
                    self._display.sync()
                if need_shift and shift_kc:
                    self._xtest.fake_input(self._display, self._X.KeyPress, shift_kc)
                self._xtest.fake_input(self._display, self._X.KeyPress, kc)
                self._xtest.fake_input(self._display, self._X.KeyRelease, kc)
                if need_shift and shift_kc:
                    self._xtest.fake_input(self._display, self._X.KeyRelease, shift_kc)
                self._display.sync()
                time.sleep(0.008)
