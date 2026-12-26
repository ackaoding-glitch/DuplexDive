import asyncio
import json

import httpx
import pytest

from duplexdive import voice


@pytest.mark.parametrize("body", [b"", b"123", b"1234"])
def test_ming_stream(monkeypatch, body):
    def respond(request):
        assert str(request.url) == "http://localhost:9014/v1/tts/stream"
        assert json.loads(request.content) == {"text": "测试", "sample_rate": 16000, "fm_steps": 8}
        return httpx.Response(200, content=body, headers={"content-type": "application/octet-stream"})

    monkeypatch.setenv("MING_TTS_URL", "http://localhost:9014/")
    monkeypatch.setenv("MING_TTS_FM_STEPS", "8")
    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client)

    async def collect():
        return b"".join([chunk async for chunk in voice.synthesize("测试")])

    if len(body) == 4:
        assert asyncio.run(collect()) == body
    else:
        with pytest.raises(ValueError):
            asyncio.run(collect())
