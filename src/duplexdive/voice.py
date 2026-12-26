"""Local voice service clients. Audio is mono signed PCM16LE at 16 kHz."""
import argparse
import asyncio
import os
from collections.abc import AsyncIterator

import httpx


async def lingyu_version() -> str:
    url = os.getenv("LINGYU_VERSION_URL", "http://127.0.0.1:12347/version")
    async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
        response = await client.get(url)
        response.raise_for_status()
        return response.json()["version"]


async def synthesize(text: str) -> AsyncIterator[bytes]:
    base = os.getenv("MING_TTS_URL", "http://127.0.0.1:9014").rstrip("/")
    payload = {"text": text, "sample_rate": 16000,
               "fm_steps": int(os.getenv("MING_TTS_FM_STEPS", "10"))}
    async with httpx.AsyncClient(trust_env=False, timeout=20) as client:
        async with client.stream("POST", base + "/v1/tts/stream", json=payload) as response:
            response.raise_for_status()
            if response.headers.get("content-type", "").split(";")[0] != "application/octet-stream":
                raise ValueError("Ming TTS 未返回二进制音频")
            size = 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                yield chunk
            if not size or size % 2:
                raise ValueError("Ming TTS 返回空音频或不完整的 PCM16 样本")


async def speak(text: str):
    player = await asyncio.create_subprocess_exec(
        "aplay", "-q", "-t", "raw", "-f", "S16_LE", "-r", "16000", "-c", "1",
        stdin=asyncio.subprocess.PIPE,
    )
    try:
        async for chunk in synthesize(text):
            player.stdin.write(chunk)
            await player.stdin.drain()
        player.stdin.close()
        if await player.wait():
            raise RuntimeError("aplay 播放失败，请检查音频输出设备")
    finally:
        if player.returncode is None:
            player.kill()
            await player.wait()


async def check():
    print("LingYu /version", await lingyu_version())
    size = 0
    async for chunk in synthesize("你好，语音测试。"):
        size += len(chunk)
    print(f"Ming TTS 16 kHz PCM16, {size} bytes, {size / 32000:.2f} s")


def main():
    parser = argparse.ArgumentParser(description="检查本地语音 API，默认不播放声音")
    parser.add_argument("--say", help="调用 Ming TTS 并播放指定文字")
    args = parser.parse_args()
    asyncio.run(speak(args.say) if args.say else check())


if __name__ == "__main__":
    main()
