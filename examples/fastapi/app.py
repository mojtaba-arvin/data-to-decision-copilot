"""Minimal FastAPI host for the current DuckDB-backed D2D alpha.

This example deliberately uses the internal application factory because the
stable public Engine API is not part of the 0.0.1 alpha contract.
"""
from __future__ import annotations

import os
from collections.abc import Callable
from contextlib import asynccontextmanager
from typing import cast

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from d2d.application import CopilotService, build_service


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2_000)


def _build_from_environment() -> CopilotService:
    catalog = os.environ.get("D2D_CATALOG")
    if not catalog:
        raise RuntimeError("D2D_CATALOG must point to an existing DuckDB catalog")
    return build_service(
        catalog_path=catalog,
        evidence_path=os.environ.get("D2D_EVIDENCE_DB", "d2d-evidence.sqlite"),
        history_path=os.environ.get("D2D_HISTORY_DB", "d2d-history.sqlite"),
        trace_path=os.environ.get("D2D_TRACE_DB", "d2d-traces.sqlite"),
        provider=os.environ.get("D2D_PROVIDER", "rules"),
        model=os.environ.get("D2D_MODEL", "qwen3:8b"),
    )


def create_app(
    service_factory: Callable[[], CopilotService] = _build_from_environment,
) -> FastAPI:
    """Create the host app; service resources are opened and closed per lifespan."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        service = service_factory()
        app.state.d2d_service = service
        try:
            yield
        finally:
            service.close()

    app = FastAPI(title="D2D FastAPI example", lifespan=lifespan)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/ask")
    async def ask(request: AskRequest) -> dict[str, object]:
        service = cast(CopilotService, app.state.d2d_service)
        try:
            return await service.query(request.question)
        except Exception as exc:
            # Do not expose exception text, paths, or provider details to clients.
            raise HTTPException(status_code=503, detail="query_unavailable") from exc

    return app


app = create_app()
