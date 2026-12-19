"""本地演示。每个随机会话拥有独立模拟订单，令牌只通过请求头发送。"""

import os
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from .agent import model_decide
from .config import load_config
from .service import Conflict, Missing, Service


class Confirm(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=0, le=2**53 - 1)


class Turn(Confirm):
    text: str = Field(min_length=1, max_length=800)


Session = Annotated[str, Header(alias="X-Session", min_length=24, max_length=64)]


def create_app(path=None):
    load_config()
    app = FastAPI(title="AfterCare Agent")
    mode = os.getenv("AFTERCARE_MODE", "local")
    if mode not in ("local", "model"):
        raise RuntimeError("AFTERCARE_MODE 只能是 local 或 model")
    if mode == "model" and not all(os.getenv(k) for k in ("AFTERCARE_BASE_URL", "AFTERCARE_MODEL")):
        raise RuntimeError("模型模式需要 AFTERCARE_BASE_URL 与 AFTERCARE_MODEL")
    service = Service(
        path or os.getenv("AFTERCARE_DB", "data/aftercare.sqlite"),
        model_decide if mode == "model" else None,
    )

    @app.exception_handler(Conflict)
    @app.exception_handler(Missing)
    def problem(request: Request, exc: Exception):
        return JSONResponse(
            {"detail": str(exc)}, status_code=409 if isinstance(exc, Conflict) else 404
        )

    @app.post("/api/sessions")
    def create(
        previous: Annotated[
            str | None, Header(alias="X-Session", min_length=24, max_length=64)
        ] = None,
    ):
        return {"token": service.create(previous_sid=previous)}

    @app.get("/api/session")
    def get(token: Session):
        return service.get(token)

    @app.post("/api/turn")
    def turn(body: Turn, token: Session):
        if not body.text.strip():
            raise HTTPException(422, "请填写消息")
        return service.turn(token, body.revision, body.text)

    @app.post("/api/confirm")
    def confirm(body: Confirm, token: Session):
        return service.confirm(token, body.revision)

    app.mount("/", StaticFiles(directory=Path(__file__).with_name("static"), html=True))
    return app
