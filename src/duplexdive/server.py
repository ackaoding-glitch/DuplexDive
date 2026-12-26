"""One planning request per WebSocket. Desktop control stays on the client."""
import os

import httpx
import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, PositiveInt

from .brain.planner import DuplexDivePlanner

app = FastAPI()


class ScreenRequest(BaseModel):
    user_goal: str
    disp_x: int
    disp_y: int
    disp_w: PositiveInt
    disp_h: PositiveInt
    img_w: PositiveInt
    img_h: PositiveInt
    cursor_phys: tuple[int, int]
    windows_summary: str
    atspi_prompt: str
    widgets_by_idx: dict[int, dict]


@app.websocket("/ws/dive")
async def dive(ws: WebSocket):
    if "origin" in ws.headers:
        await ws.close()
        return
    await ws.accept()
    planner = DuplexDivePlanner()
    try:
        request = ScreenRequest(**await ws.receive_json())
        jpeg = await ws.receive_bytes()
        result = await planner.plan_step(
            **request.model_dump(), jpeg_bytes=jpeg, step_idx=1, step_trace=[]
        )
        await ws.send_json({"actions": result["actions"]})
        await ws.close()
    except WebSocketDisconnect:
        pass
    except (httpx.HTTPError, ValueError, TypeError, KeyError, IndexError):
        await ws.close(code=1011, reason="Invalid request or model response")
    finally:
        await planner.close()


def main():
    uvicorn.run(app, host=os.getenv("DUPLEXDIVE_HOST", "127.0.0.1"),
                port=int(os.getenv("DUPLEXDIVE_PORT", "18766")))


if __name__ == "__main__":
    main()
