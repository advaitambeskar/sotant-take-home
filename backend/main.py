import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

import psycopg
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from langgraph.errors import GraphRecursionError
from openai import OpenAIError
from pydantic import BaseModel, StringConstraints
from starlette.concurrency import run_in_threadpool

from agents.assistant import run_agent
from backend import project_store, vendor_store
from backend.google_workspace import router as google_router
from backend.personas import router as personas_router
from backend.notifications import router as inbox_router
from backend.project_contracts import router as project_contracts_router
from backend.project_quotes import router as project_quotes_router
from backend.project_rankings import router as project_rankings_router
from backend.project_negotiations import router as project_negotiations_router
from backend.project_rfqs import router as project_rfqs_router
from backend.projects import router as projects_router
from backend.vendors import router as vendor_router

load_dotenv(Path(__file__).resolve().parents[1] / ".env")


@asynccontextmanager
async def lifespan(app: FastAPI):
    if database_url := os.getenv("DATABASE_URL", "").strip():
        await run_in_threadpool(vendor_store.initialize, database_url)
        await run_in_threadpool(project_store.initialize, database_url)
    yield


app = FastAPI(title="Agent playground", lifespan=lifespan)
app.include_router(google_router)
app.include_router(vendor_router)
app.include_router(projects_router)
app.include_router(project_rfqs_router)
app.include_router(project_quotes_router)
app.include_router(project_rankings_router)
app.include_router(project_negotiations_router)
app.include_router(inbox_router)
app.include_router(project_contracts_router)
app.include_router(personas_router)
logger = logging.getLogger(__name__)


class AgentRequest(BaseModel):
    prompt: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4_000)
    ]


class AgentResponse(BaseModel):
    reply: str


@app.get("/api/health")
def health() -> dict[str, str]:
    if database_url := os.getenv("DATABASE_URL"):
        try:
            with psycopg.connect(database_url, connect_timeout=3) as connection:
                connection.execute("SELECT 1")
        except psycopg.Error as error:
            logger.warning("Database health check failed (%s)", type(error).__name__)
            raise HTTPException(status_code=503, detail="Database is unavailable.") from error
    return {"status": "ok"}


@app.post("/api/agent")
def ask_agent(request: AgentRequest) -> AgentResponse:
    if not os.getenv("OPENAI_API_KEY", "").strip():
        raise HTTPException(
            status_code=503,
            detail="Set OPENAI_API_KEY in .env and restart the backend.",
        )

    try:
        reply = run_agent(request.prompt)
    except (OpenAIError, GraphRecursionError) as error:
        logger.warning("Agent request failed (%s)", type(error).__name__)
        raise HTTPException(
            status_code=502,
            detail="The agent could not complete the request. Check the backend logs.",
        ) from error

    if not reply:
        raise HTTPException(status_code=502, detail="The agent returned an empty response.")
    return AgentResponse(reply=reply)
