"""Linux X11 EWMH Window Discovery & Instant `<15ms` Window Activation (`_NET_ACTIVE_WINDOW`)."""

from __future__ import annotations

from dataclasses import dataclass
import os
import shutil
import subprocess
import time
from typing import List, Optional

_APP_ALIASES: dict[str, tuple[str, ...]] = {
    "飞书": ("feishu", "bytedance-feishu", "lark", "飞书"),
    "feishu": ("feishu", "bytedance-feishu", "lark", "飞书"),
    "lark": ("feishu", "bytedance-feishu", "lark", "飞书"),
    "浏览器": ("google-chrome", "chrome", "chromium", "firefox", "microsoft-edge"),
    "chrome": ("google-chrome", "chrome", "chromium"),
    "谷歌": ("google-chrome", "chrome"),
    "firefox": ("firefox",),
    "邮箱": ("proton mail", "mail", "thunderbird", "inbox"),
    "终端": ("gnome-terminal", "xfce4-terminal", "xterm", "konsole", "kitty", "alacritty", "terminal"),
    "terminal": ("gnome-terminal", "xfce4-terminal", "xterm", "konsole", "terminal"),
    "文件": ("nautilus", "files", "thunar", "dolphin", "pcmanfm"),
    "vscode": ("code", "visual studio code"),
    "代码": ("code", "visual studio code"),
    "wps": ("wps", "wpsoffice", "et", "wpp"),
    "表格": ("wps", "wpsoffice", ".xlsx", "libreoffice-calc"),
    "微信": ("wechat", "weixin", "微信"),
}

_IGNORE_TITLES = frozenset({"desktop icons", "desktop icons 1", "mutter guard window", "duplexdiveoverlay", ""})


@dataclass
class X11WindowInfo:
    wid: int
    wm_class: str
    title: str
    x: int
    y: int
    width: int
    height: int
    active: bool = False


def list_open_windows(display_name: str | None = None) -> List[X11WindowInfo]:
    """Query EWMH `_NET_CLIENT_LIST` (with root tree fallback for bare Xephyr displays)."""
    try:
        from Xlib import X
        from Xlib import display as xdisplay
    except Exception:
        return []

    disp = display_name or os.environ.get("DISPLAY") or ":0"
    d = xdisplay.Display(disp)
    try:
        root = d.screen().root
        net_list = d.intern_atom("_NET_CLIENT_LIST")
        net_active = d.intern_atom("_NET_ACTIVE_WINDOW")
        net_name = d.intern_atom("_NET_WM_NAME")
        utf8 = d.intern_atom("UTF8_STRING")

        act_prop = root.get_full_property(net_active, X.AnyPropertyType)
        active_wid = int(act_prop.value[0]) if (act_prop and len(act_prop.value) > 0) else 0

        prop = root.get_full_property(net_list, X.AnyPropertyType)
        wids = list(prop.value) if prop else [c.id for c in root.query_tree().children]

        out: List[X11WindowInfo] = []
        for wid in wids:
            w = d.create_resource_object("window", int(wid))
            try:
                attrs = w.get_attributes()
                if not prop and attrs.map_state != X.IsViewable:
                    continue
                np = w.get_full_property(net_name, utf8)
                title = (
                    np.value.decode("utf-8", "ignore").strip()
                    if (np and np.value)
                    else (w.get_wm_name() or "").strip()
                )
                cls_pair = w.get_wm_class() or ("", "")
                wm_cls = cls_pair[-1] or cls_pair[0] or ""
                if title.lower() in _IGNORE_TITLES and not wm_cls:
                    continue
                if "duplexdiveoverlay" in title.lower() or "duplexdiveoverlay" in wm_cls.lower():
                    continue
                geom = w.get_geometry()
                if geom.width < 80 or geom.height < 60:
                    continue
                tr = root.translate_coords(w, 0, 0)
                out.append(
                    X11WindowInfo(
                        wid=int(wid),
                        wm_class=wm_cls,
                        title=title or wm_cls,
                        x=int(tr.x),
                        y=int(tr.y),
                        width=int(geom.width),
                        height=int(geom.height),
                        active=(int(wid) == active_wid),
                    )
                )
            except Exception:
                continue
        return out
    finally:
        d.close()


def format_windows_context(windows: List[X11WindowInfo], limit: int = 16) -> str:
    if not windows:
        return "Open Linux X11 windows: (none)"
    ordered = sorted(windows, key=lambda w: (not w.active,))
    parts: list[str] = []
    for w in ordered[:limit]:
        tag = "[ACTIVE] " if w.active else ""
        parts.append(f'{tag}{w.wm_class or "Window"} "{w.title[:52]}"')
    return "Open Linux X11 windows (switch directly via `open \"Name\"`): " + "; ".join(parts)


def activate_or_launch_window(target: str, display_name: str | None = None) -> tuple[bool, str]:
    """Raise a matching open X11 window via `_NET_ACTIVE_WINDOW` or launch the app/URL."""
    q = (target or "").strip()
    if not q:
        return False, "empty target"

    disp = display_name or os.environ.get("DISPLAY") or ":0"
    child_env = dict(os.environ, DISPLAY=disp)

    if q.startswith(("http://", "https://", "mailto:")):
        if shutil.which("xdg-open"):
            subprocess.Popen(["xdg-open", q], env=child_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, f"opened URL {q}"
        return False, "xdg-open unavailable"

    ql = q.lower()
    search_terms = [ql]
    for k, aliases in _APP_ALIASES.items():
        if k in ql or ql in k:
            search_terms.extend(a.lower() for a in aliases)

    windows = list_open_windows(disp)
    best: Optional[X11WindowInfo] = None
    best_score = 0
    for w in windows:
        tl = w.title.lower()
        cl = w.wm_class.lower()
        score = 0
        for term in search_terms:
            if term == tl or term == cl:
                score = max(score, 100)
            elif term and term in cl:
                score = max(score, 86)
            elif term and term in tl:
                score = max(score, 76)
        if score > best_score:
            best_score = score
            best = w

    if best is not None and best_score >= 70:
        from Xlib import X, protocol
        from Xlib import display as xdisplay

        d = xdisplay.Display(disp)
        try:
            root = d.screen().root
            win = d.create_resource_object("window", best.wid)
            net_active = d.intern_atom("_NET_ACTIVE_WINDOW")
            ev = protocol.event.ClientMessage(
                window=win,
                client_type=net_active,
                data=(32, [2, X.CurrentTime, 0, 0, 0]),
            )
            root.send_event(ev, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
            win.configure(stack_mode=X.Above)
            win.set_input_focus(X.RevertToParent, X.CurrentTime)
            d.sync()
            time.sleep(0.10)
            return True, f'activated "{best.title}" ({best.wm_class})'
        except Exception as exc:
            return False, f"X11 activate error: {exc}"
        finally:
            d.close()

    for candidate in search_terms:
        bin_name = candidate.strip()
        if bin_name and " " not in bin_name and shutil.which(bin_name):
            subprocess.Popen([bin_name], env=child_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(0.35)
            return True, f"launched {bin_name} on {disp}"

    return False, f"no window or binary matched {q!r}"
