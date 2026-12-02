from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import app.main as chat_module

client = TestClient(chat_module.app)


@pytest.fixture(autouse=True)
def isolate_database(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CHAT_DATABASE_PATH", str(tmp_path / "chatbot.db"))


def test_health() -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_conversation_is_persisted_and_can_be_loaded() -> None:
    created = client.post("/api/conversations")
    assert created.status_code == 201
    conversation = created.json()

    listed = client.get("/api/conversations")
    messages = client.get(f"/api/conversations/{conversation['id']}/messages")

    assert listed.status_code == 200
    assert listed.json()[0]["id"] == conversation["id"]
    assert messages.status_code == 200
    assert messages.json() == []


def test_chat_streams_persists_and_uses_saved_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[dict[str, object]] = []
    client_closed = False

    class FakeResponse:
        status_code = 200

        async def aiter_lines(self) -> object:
            for line in (
                'data: {"choices":[{"delta":{"content":"Hello"}}]}',
                'data: {"choices":[{"delta":{"content":" there!"}}]}',
                "data: [DONE]",
            ):
                yield line

    class FakeStreamContext:
        async def __aenter__(self) -> FakeResponse:
            return FakeResponse()

        async def __aexit__(self, *_args: object) -> None:
            pass

    class FakeClient:
        def stream(self, method: str, url: str, **kwargs: object) -> FakeStreamContext:
            requests.append({"method": method, "url": url, **kwargs})
            return FakeStreamContext()

        async def aclose(self) -> None:
            nonlocal client_closed
            client_closed = True

    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("OPENROUTER_MODEL", "test/free")
    monkeypatch.setattr(chat_module.httpx, "AsyncClient", lambda **_kwargs: FakeClient())
    conversation = client.post("/api/conversations").json()

    response = client.post(
        "/api/chat",
        json={"message": "Hello", "conversation_id": conversation["id"]},
    )
    follow_up = client.post(
        "/api/chat",
        json={"message": "Again", "conversation_id": conversation["id"]},
    )
    messages = client.get(
        f"/api/conversations/{conversation['id']}/messages"
    ).json()
    updated_conversation = client.get("/api/conversations").json()[0]

    assert response.status_code == 200
    assert response.text == "Hello there!"
    assert follow_up.status_code == 200
    assert follow_up.text == "Hello there!"
    assert requests[0]["url"] == chat_module.OPENROUTER_URL
    assert requests[0]["json"]["model"] == "test/free"
    assert requests[1]["json"]["messages"][-3:] == [
        {"role": "user", "content": "Hello"},
        {"role": "assistant", "content": "Hello there!"},
        {"role": "user", "content": "Again"},
    ]
    assert [item["role"] for item in messages] == [
        "user",
        "assistant",
        "user",
        "assistant",
    ]
    assert messages[1]["content"] == "Hello there!"
    assert updated_conversation["title"] == "Hello"
    assert client_closed


def test_chat_requires_openrouter_key(monkeypatch: pytest.MonkeyPatch) -> None:
    conversation = client.post("/api/conversations").json()
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    response = client.post(
        "/api/chat",
        json={"message": "Hello", "conversation_id": conversation["id"]},
    )

    assert response.status_code == 503
    assert "OPENROUTER_API_KEY" in response.json()["detail"]


def test_chat_handles_rejected_openrouter_key(monkeypatch: pytest.MonkeyPatch) -> None:
    response = httpx.Response(
        401,
        json={"error": {"message": "invalid API key"}},
        request=httpx.Request("POST", chat_module.OPENROUTER_URL),
    )
    conversation = client.post("/api/conversations").json()

    class FakeStreamContext:
        async def __aenter__(self) -> httpx.Response:
            return response

        async def __aexit__(self, *_args: object) -> None:
            pass

    class FakeClient:
        def stream(self, *_args: object, **_kwargs: object) -> FakeStreamContext:
            return FakeStreamContext()

        async def aclose(self) -> None:
            pass

    monkeypatch.setenv("OPENROUTER_API_KEY", "invalid-test-key")
    monkeypatch.setattr(chat_module.httpx, "AsyncClient", lambda **_kwargs: FakeClient())

    result = client.post(
        "/api/chat",
        json={"message": "Hello", "conversation_id": conversation["id"]},
    )

    assert result.status_code == 502
    assert "valid" in result.json()["detail"]


def test_chat_rejects_unknown_conversation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")

    response = client.post(
        "/api/chat",
        json={"message": "Hello", "conversation_id": 999},
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Conversation not found."
