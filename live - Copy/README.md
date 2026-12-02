# Chatbot Web Application

## Structure

- `backend/` - FastAPI application managed with `uv`
- `frontend/` - React application built with Vite
- `docker-compose.yml` - local Docker orchestration

## Configure the model

Copy `.env.example` to `.env` in the project root and set your OpenRouter key:

```dotenv
OPENROUTER_API_KEY=your_openrouter_api_key
OPENROUTER_MODEL=openrouter/free
```

Keep the key in the backend environment; do not put it in frontend code or
commit it. Restart the backend after changing `.env`.

## Run locally

Start the backend in one PowerShell terminal:

```powershell
Set-Location .\backend
uv sync
uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Start the frontend in a second terminal:

```powershell
Set-Location .\frontend
npm install
npm run dev
```

- Chat: http://localhost:5173
- Backend API: http://localhost:8000
- API docs: http://localhost:8000/docs

The Vite server proxies `/api` requests to FastAPI.

## Chat history database

The backend creates a SQLite database automatically at
`backend/data/chatbot.db`. Conversations and messages are saved there and
loaded into the chat list when the app starts. Set `CHAT_DATABASE_PATH` to use
a different location.

Docker Compose stores the database in its persistent `chatbot-data` volume.
Rebuilding containers does not remove that volume.

This is a local, single-user setup without login or access control. The local
servers bind to loopback by default; do not expose them to a network or public
internet until authentication, HTTPS, and per-user conversation access are
implemented.

## Run with Docker Compose

With Docker Desktop running, use the project root:

```powershell
docker compose up --build
```

The app is available at http://localhost:5173.
