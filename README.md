# Nexurgy

Industrial AI agents for discrete manufacturing, with verified CAD adjustment.

Nexurgy combines CAD generation and editing, workflow canvases, process planning, quoting and engineering review. AI actions reuse the same versioned domain services and geometry checks as the object pages and workflow nodes. Model results, computed facts, human decisions and simulated fixtures remain distinguishable.

## Status

The approved [minimal-core refactor](docs/refactor-plan.zh-CN.md) is in progress. See the [current implementation and validation record](docs/minimal-core-status.zh-CN.md). Collaboration, tasks, stages, process modules and the public template library are frozen by default; their history remains readable. Frozen features and tables are retired only after the release observation and export gates.

| Part | Path | What |
|---|---|---|
| Backend | [server/](server/README.md) | FastAPI + PostgreSQL; cloud geometry kernel (build123d / OpenCascade) producing STEP, preview mesh and drawings from one build; Gemini / OpenAI adapters for AI modeling and drawing intake; deterministic process planning and quoting; approvals and staleness; DAG workflow engine |
| Frontend | [web/](web/README.md) | Vite + React + three.js + React Flow; projects, parts, files, part workspace (simplified CAD editor, AI panel, drawings, process, quote), workflow canvas and runs; English / Chinese |
| Database | `docker-compose.yml` | Local PostgreSQL 16 on port 5544 |

Quick start (two terminals):

```bash
docker compose up -d db
cd server && uv sync && uv run alembic upgrade head && uv run python -m app.seed && uv run uvicorn app.main:app --port 8000
```

```bash
cd web && npm install && npm run dev   # http://localhost:5188
```

AI features need a model key in `server/.env` (`GEMINI_API_KEY` or `OPENAI_API_KEY`); everything else works without one. The v0.3 browser-only prototype remains in git history (commit 8f8123b); the Windows CAD workstation bridge from v0.3 is dropped in v0.4.

To run the database, API and web app together in Docker, see the [local Docker deployment guide](deploy/local/README.zh-CN.md). It includes persistent storage, database initialization, health checks and optional proxy settings.

## Documents

| Document | Description |
|---|---|
| [Minimal-core status](docs/minimal-core-status.zh-CN.md) | Current implementation, verified evidence and remaining release gates |
| [Refactor plan](docs/refactor-plan.zh-CN.md) | Approved scope, product behavior and staged acceptance |
| [System baseline](docs/system-overview.zh-CN.md) | Architecture inventory before this refactor; historical baseline, not current feature availability |
| [CAD AI](docs/development/cad-ai/README.zh-CN.md) | Shared modeling and drawing contracts, checks and acceptance limitations |
| [Mechanical engineering](docs/development/mechanical-engineering/README.zh-CN.md) | Specifications, geometry, assemblies, drawings and integration validation |
| [Complex assemblies](docs/complex-assembly-implementation-status.zh-CN.md) | Agent-authored designs, deterministic part compilation, parameters / mirror / solved poses, real-model validation |
| [Agent development](docs/agent/README.zh-CN.md) | Main-agent direction, generation work and historical validation evidence |
| [Resources](docs/resources-knowledge-implementation-status.zh-CN.md) | Implementation history; knowledge surfaces now follow feature freezes |
| [Deployment](docs/deploy-gcp.zh-CN.md) | Existing Google Cloud deployment procedures; runtime retirement requires target preflight |
| [Backend](server/README.md) / [Frontend](web/README.md) | Local development and package commands |
| [Historical documents](docs/archive/README.md) | Superseded specifications, prototypes and handoff records |
| [Product video](video/README.md) | Test cut, subtitles, narration and Remotion project |

## Data honesty

All factory, rate, capacity and inventory data in this project are synthetic unless labelled otherwise.
