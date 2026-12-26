import asyncio
from unittest.mock import Mock

import httpx
import pytest
import json
from unittest.mock import AsyncMock
from PIL import Image

from duplexdive import client
from duplexdive.linux.x11_input import X11Geometry
from duplexdive.server import app


def test_snapshot_to_action(monkeypatch):
    driver = Mock()
    driver.geometry.return_value = X11Geometry(":99", 0, 0, 1920, 1080)
    driver.cursor_position.return_value = (100, 100)
    driver.grab_rgb.return_value = Image.new("RGB", (1920, 1080))
    monkeypatch.setattr(client, "inspect_active_widgets", lambda **kw: asyncio.sleep(0, result=[]))
    monkeypatch.setattr(client, "list_open_windows", lambda: [])
    monkeypatch.setenv("DUPLEXDIVE_VLM_API_KEY", "test")
    monkeypatch.setenv("DUPLEXDIVE_COORD_SPACE", "norm1000")

    async def post(self, url, *, headers, json):
        content = json["messages"][1]["content"]
        assert content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,/9j/")
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"choices": [{"message": {"content": "click 500 500"}}]})

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    metadata, jpeg = asyncio.run(client.capture(driver, "点击中心"))
    receive = AsyncMock(side_effect=[
        {"type": "websocket.connect"},
        {"type": "websocket.receive", "text": json.dumps(metadata)},
        {"type": "websocket.receive", "bytes": jpeg},
    ])
    send = AsyncMock()
    scope = {"type": "websocket", "path": "/ws/dive", "headers": [], "query_string": b""}
    asyncio.run(app(scope, receive, send))
    accepted, response, closed = [call.args[0] for call in send.await_args_list]
    assert accepted["type"] == "websocket.accept"
    assert closed["code"] == 1000
    action, = json.loads(response["text"])["actions"]
    assert (action["op"], action["x"], action["y"]) == ("click", 960, 540)


@pytest.mark.parametrize("live,blocked", [(False, False), (True, True), (True, False)])
def test_no_unapproved_input(monkeypatch, live, blocked):
    driver = Mock()
    prompt = Mock(return_value="no")
    monkeypatch.setattr("builtins.input", prompt)
    actions = [{"op": "click", "x": 1, "y": 2, "label": "发送"}]
    if blocked:
        actions.append({"op": "shell", "command": "reboot"})
    asyncio.run(client.review(driver, actions, live))
    assert prompt.called == (live and not blocked)
    driver.click.assert_not_called()


def test_tts_preview(monkeypatch):
    speak = AsyncMock()
    monkeypatch.setattr(client, "speak", speak)
    actions = [{"op": "say", "text": "你好"}, {"op": "done"}]
    asyncio.run(client.review(Mock(), actions, False, tts=True))
    speak.assert_awaited_once_with("你好")
