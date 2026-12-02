import asyncio
import json
import logging
import os
import sqlite3
from collections.abc import AsyncIterator
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from starlette.responses import StreamingResponse

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FIRST_EVENT_TIMEOUT_SECONDS = 60
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
load_dotenv(PROJECT_ROOT / ".env", override=True)

app = FastAPI(title="Chatbot API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ChatMessage(BaseModel):
    message: str = Field(min_length=1, max_length=10000)
    conversation_id: int = Field(gt=0)


class Conversation(BaseModel):
    id: int
    title: str
    created_at: str
    updated_at: str


class StoredMessage(BaseModel):
    id: int
    role: str
    content: str
    created_at: str


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


def _connect_database() -> sqlite3.Connection:
    default_path = Path(__file__).resolve().parents[1] / "data" / "chatbot.db"
    database_path = Path(os.getenv("CHAT_DATABASE_PATH", str(default_path))).resolve()
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database_path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL DEFAULT 'New chat',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
            content TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_messages_conversation_id
            ON messages(conversation_id, id);
        """
    )
    connection.commit()
    return connection


@app.get("/api/conversations", response_model=list[Conversation])
def list_conversations() -> list[Conversation]:
    with closing(_connect_database()) as connection:
        rows = connection.execute(
            """
            SELECT id, title, created_at, updated_at
            FROM conversations
            ORDER BY updated_at DESC, id DESC
            """
        ).fetchall()
    return [Conversation(**dict(row)) for row in rows]


@app.post(
    "/api/conversations",
    response_model=Conversation,
    status_code=status.HTTP_201_CREATED,
)
def create_conversation() -> Conversation:
    with closing(_connect_database()) as connection, connection:
        cursor = connection.execute("INSERT INTO conversations DEFAULT VALUES")
        row = connection.execute(
            """
            SELECT id, title, created_at, updated_at
            FROM conversations
            WHERE id = ?
            """,
            (cursor.lastrowid,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=500, detail="Could not create a conversation.")
    return Conversation(**dict(row))


@app.get(
    "/api/conversations/{conversation_id}/messages",
    response_model=list[StoredMessage],
)
def get_conversation_messages(conversation_id: int) -> list[StoredMessage]:
    with closing(_connect_database()) as connection:
        conversation = connection.execute(
            "SELECT id FROM conversations WHERE id = ?", (conversation_id,)
        ).fetchone()
        if conversation is None:
            raise HTTPException(status_code=404, detail="Conversation not found.")
        rows = connection.execute(
            """
            SELECT id, role, content, created_at
            FROM messages
            WHERE conversation_id = ?
            ORDER BY id
            """,
            (conversation_id,),
        ).fetchall()
    return [StoredMessage(**dict(row)) for row in rows]


def _openrouter_error_response(response: httpx.Response) -> HTTPException:
    status_code = response.status_code
    try:
        body = response.json()
        provider_detail = body.get("error", {}).get("message")
    except (json.JSONDecodeError, AttributeError):
        provider_detail = None

    if status_code in (400, 401, 403):
        detail = (
            "OpenRouter rejected the request. Check OPENROUTER_API_KEY and "
            "make sure the key is valid."
        )
    elif status_code == 404:
        detail = "The configured OpenRouter model was not found. Check OPENROUTER_MODEL."
    elif status_code == 429:
        detail = "OpenRouter quota or rate limit reached. Check your OpenRouter account."
    elif status_code >= 500:
        detail = "OpenRouter is temporarily unavailable. Please try again shortly."
    else:
        detail = provider_detail or "OpenRouter could not start the response."
    logger.warning("OpenRouter request failed with status %s", status_code)
    return HTTPException(status_code=503 if status_code in (429, 502, 503) else 502, detail=detail)


@app.post(
    "/api/chat",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/plain": {}}}},
)
async def chat(payload: ChatMessage) -> StreamingResponse:
    with closing(_connect_database()) as connection:
        conversation = connection.execute(
            "SELECT id, title FROM conversations WHERE id = ?",
            (payload.conversation_id,),
        ).fetchone()
        if conversation is None:
            raise HTTPException(status_code=404, detail="Conversation not found.")
        history_rows = connection.execute(
            """
            SELECT role, content
            FROM messages
            WHERE conversation_id = ?
            ORDER BY id DESC
            LIMIT 40
            """,
            (payload.conversation_id,),
        ).fetchall()

    api_key = os.getenv("OPENROUTER_API_KEY")
    if not api_key or not api_key.strip():
        raise HTTPException(
            status_code=503,
            detail=(
                "Chat generation is not configured. Add OPENROUTER_API_KEY to "
                "the project .env file or backend environment, then restart the backend."
            ),
        )

    model = os.getenv("OPENROUTER_MODEL", "openrouter/free")
    india_timezone = timezone(timedelta(hours=5, minutes=30), name="IST")
    current_date = datetime.now(india_timezone).date().isoformat()
    messages = [
        {
            "role": "system",
            "content": (
                f"You are a helpful assistant. The current date is {current_date} "
                "in the Asia/Kolkata timezone. Give clear, accurate, useful answers."
            ),
        },
        *[
            {"role": row["role"], "content": row["content"]}
            for row in reversed(history_rows)
        ],
        {"role": "user", "content": payload.message},
    ]
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": os.getenv("OPENROUTER_SITE_URL", "http://localhost:5173"),
        "X-Title": os.getenv("OPENROUTER_APP_NAME", "Chatbot"),
    }
    client = httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0))
    stream_context = client.stream(
        "POST",
        OPENROUTER_URL,
        headers=headers,
        json={
            "model": model,
            "messages": messages,
            "stream": True,
        },
    )

    try:
        async with asyncio.timeout(FIRST_EVENT_TIMEOUT_SECONDS):
            response = await stream_context.__aenter__()
            if response.status_code >= 400:
                await stream_context.__aexit__(None, None, None)
                await client.aclose()
                raise _openrouter_error_response(response)
    except TimeoutError as error:
        await stream_context.__aexit__(None, None, None)
        await client.aclose()
        logger.warning("OpenRouter did not start streaming before the timeout")
        raise HTTPException(
            status_code=504,
            detail="OpenRouter took too long to start the response. Please try again.",
        ) from error

    with closing(_connect_database()) as connection, connection:
        connection.execute(
            """
            INSERT INTO messages (conversation_id, role, content)
            VALUES (?, 'user', ?)
            """,
            (payload.conversation_id, payload.message),
        )
        connection.execute(
            """
            UPDATE conversations
            SET title = CASE
                    WHEN title = 'New chat' THEN substr(?, 1, 60)
                    ELSE title
                END,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (payload.message, payload.conversation_id),
        )

    async def response_chunks() -> AsyncIterator[str]:
        answer_parts: list[str] = []
        try:
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if not data or data == "[DONE]":
                    continue
                try:
                    event = json.loads(data)
                except json.JSONDecodeError:
                    continue
                content = event.get("choices", [{}])[0].get("delta", {}).get("content")
                if content:
                    answer_parts.append(content)
                    yield content
            if not answer_parts:
                empty_answer = "The model returned an empty response. Please try again."
                answer_parts.append(empty_answer)
                yield empty_answer
        finally:
            try:
                await stream_context.__aexit__(None, None, None)
            finally:
                await client.aclose()
            if answer_parts:
                with closing(_connect_database()) as connection, connection:
                    connection.execute(
                        """
                        INSERT INTO messages (conversation_id, role, content)
                        VALUES (?, 'assistant', ?)
                        """,
                        (payload.conversation_id, "".join(answer_parts)),
                    )
                    connection.execute(
                        """
                        UPDATE conversations
                        SET updated_at = CURRENT_TIMESTAMP
                        WHERE id = ?
                        """,
                        (payload.conversation_id,),
                    )

    return StreamingResponse(
        response_chunks(),
        media_type="text/plain",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )