# Universal Context-Aware Software Intelligence Assistant

A modular, language-agnostic software intelligence platform that ingests repositories and software artifacts, parses code and documentation with Tree-sitter and extensible adapters, generates embeddings stored in Qdrant, and answers developer questions using Retrieval-Augmented Generation (RAG).

## Project Structure

```text
universal-software-assistant/
├── backend/        # Django + Django REST Framework API & domain services
├── frontend/       # Vite + React (JavaScript) web client
├── docs/           # Architecture and environment documentation
├── .gitignore
└── README.md
```

## Prerequisites

- **Python** 3.12+
- **Node.js** 20+ and **npm**
- **MySQL** 8.0+ / 9.x (configured via `DATABASE_URL`)
- **Qdrant** (configured in later phases via `QDRANT_URL`)

## Quick Start (Phase 0 Foundation)

### Backend

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
copy .env.example .env   # Update DJANGO_SECRET_KEY and DATABASE_URL
python manage.py check
python manage.py runserver
```

### Frontend

```powershell
cd frontend
npm install
copy .env.example .env
npm run dev
```

See [docs/environment.md](docs/environment.md) for full environment variable documentation.
