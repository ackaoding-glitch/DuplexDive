"""Capture one X11 snapshot and review a proposed action batch locally."""
import argparse
import asyncio
import io
import json
import os
from contextlib import closing

from PIL import ImageDraw
from websockets.asyncio.client import connect

from .voice import speak
from .brain.safety import evaluate_action_batch
from .linux.atspi_inspector import format_widgets_for_prompt, inspect_active_widgets
from .linux.bash_tool import execute_linux_shell
from .linux.overlay import X11OverlayController
from .linux.x11_input import X11InputDriver
from .linux.x11_wm import activate_or_launch_window, format_windows_context, list_open_windows


async def capture(driver, goal):
    g = driver.geometry()
    bounds = dict(disp_x=g.x, disp_y=g.y, disp_w=g.width, disp_h=g.height)
    widgets = await inspect_active_widgets(screen_w=g.width, screen_h=g.height)
    image = driver.grab_rgb(g)
    x, y = driver.cursor_position()
    cx, cy = x - g.x, y - g.y
    ImageDraw.Draw(image).ellipse((cx-12, cy-12, cx+12, cy+12), outline="magenta", width=3)
    image.thumbnail((1600, 1200))
    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=88)
    return dict(
        **bounds, user_goal=goal, img_w=image.width, img_h=image.height,
        cursor_phys=(x, y), windows_summary=format_windows_context(list_open_windows()),
        atspi_prompt=format_widgets_for_prompt(widgets, **bounds),
        widgets_by_idx={w.index: w.to_dict() for w in widgets},
    ), buf.getvalue()


async def execute(driver, action):
    op = action["op"]
    if op in ("click", "double", "right_click"):
        driver.click(action["x"], action["y"], button="right" if op == "right_click" else "left",
                     count=2 if op == "double" else 1)
    elif op == "move":
        driver.move(action["x"], action["y"])
    elif op == "drag":
        driver.drag(action["x1"], action["y1"], action["x2"], action["y2"])
    elif op == "scroll":
        driver.scroll(action["x"], action["y"], action["dx"], action["dy"])
    elif op == "press":
        driver.press(action["key"])
    elif op == "type":
        driver.type_text(action["text"])
    elif op == "wait":
        await asyncio.sleep(action["ms"] / 1000)
    elif op == "shell":
        result = await execute_linux_shell(action["command"])
        print(repr(result["output"]))
        return result["ok"]
    elif op == "open":
        ok, message = activate_or_launch_window(action["target"])
        print(repr(message))
        return ok
    elif op == "highlight":
        overlay = X11OverlayController()
        try:
            if not await overlay.start():
                return False
            await overlay.show_target_ring(action["x"], action["y"], action.get("label", ""))
            await asyncio.sleep(1.3)
        finally:
            await overlay.close()
    else:
        raise ValueError("Unsupported action")
    return True


async def review(driver, actions, live, tts=False):
    print(repr(actions))
    # Check the whole batch for hard blocks before prompting or executing.
    verdict = evaluate_action_batch(actions, require_confirm=False)
    if verdict.level == "block":
        print(repr(verdict.reason))
        return
    if tts:
        for action in actions:
            if action["op"] == "done":
                break
            if action["op"] == "say":
                await speak(action["text"])
    if not live or not any(a["op"] not in ("say", "done") for a in actions):
        return
    if input("执行以上整批动作？输入 yes 后有 3 秒切换到目标窗口 > ") != "yes":
        return
    await asyncio.sleep(3)
    for action in actions:
        if action["op"] == "done":
            break
        if action["op"] != "say" and not await execute(driver, action):
            print("执行失败，已停止")
            break


async def run(goal, live, tts=False):
    url = os.getenv("DUPLEXDIVE_SERVER_URL", "ws://127.0.0.1:18766/ws/dive")
    with closing(X11InputDriver(live=live)) as driver:
        metadata, jpeg = await capture(driver, goal)
        async with connect(url) as ws:
            await ws.send(json.dumps(metadata))
            await ws.send(jpeg)
            response = json.loads(await asyncio.wait_for(ws.recv(), 50))
        await review(driver, response["actions"], live, tts)


def main():
    parser = argparse.ArgumentParser(description="发送当前 X11 截图和窗口信息，默认只预览动作")
    parser.add_argument("goal")
    parser.add_argument("--execute", action="store_true", help="本地确认后执行一批动作")
    parser.add_argument("--tts", action="store_true", help="使用本地 Ming TTS 朗读回复")
    args = parser.parse_args()
    asyncio.run(run(args.goal, args.execute, args.tts))


if __name__ == "__main__":
    main()
