# Autonomous Multi-Model AI Coding Agent

A local-first, provider-independent autonomous software development workstation built with Python (FastAPI, SQLAlchemy 2, Alembic) and React (TypeScript, Vite, Tailwind CSS, Monaco Editor).

## Key Features

- **Multi-Model Provider Independence**: First-class support for Anthropic Claude, Google Gemini, OpenAI, Ollama, LM Studio, vLLM, and a comprehensive offline Mock Provider.
- **Mid-Task Provider Switching**: Switch models seamlessly during active tasks without losing conversation history, plan progress, tool results, or project state.
- **Autonomous & Supervised Execution Modes**: Configure fine-grained approval policies for terminal commands, file deletions, and Git operations.
- **Full Coding Workstation UI**:
  - File Explorer with real-time directory tree
  - Monaco Code Editor with syntax highlighting and file tabs
  - Unified Git Diff Viewer
  - Real-time Agent Chat with markdown streaming and tool execution cards
  - Real-time event updates via Server-Sent Events (SSE)
- **Local & Remote Projects**:
  - Open local directory projects in place (strictly jailing execution to project workspace and strictly isolating `DPC/`)
  - Clone remote Git repositories with branch management and credentials
- **Local Secret Encryption**: API keys stored at rest using AES / Fernet symmetric encryption.

## Getting Started

### Prerequisites

- Python 3.12+
- Node.js 18+ and npm

### Installation

1. Install Python backend dependencies:
```bash
pip install -r requirements.txt
```

2. Run database migrations:
```bash
alembic upgrade head
```

3. Build the frontend application:
```bash
cd frontend
npm install
npm run build
cd ..
```

### Running the Application

Start the backend server (which also serves the frontend SPA):
```bash
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```
Open your browser at `http://localhost:8000`.

### Running Tests

Run backend unit, provider, git, and end-to-end tests:
```bash
pytest
```
