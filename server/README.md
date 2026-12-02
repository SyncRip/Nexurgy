# Nexurgy server (v0.4)

FastAPI + PostgreSQL backend on native OCP (OpenCascade 7.9.3). It owns every
authoritative computation: geometry builds, STEP/GLB/drawing generation,
process planning, quoting, approvals, workflow execution and model calls.
The browser only talks to this API.

## CAD architecture (native OCP, 2026-11-04)

- **The API process is native OCP only.** Its env is created with `uv sync` from `uv.lock` and holds bare
  `cadquery-ocp-novtk` 7.9.3.1.1 (OCCT 7.9.3); it has no build123d, CadQuery or SimpleCADAPI.
  `app/cad/runtime_profile.py` refuses to start on any other stack, and `GET /api/v1/cad/tools` reports the profile
  (`api.profile`: `ocp_distribution`, `ocp_binding`, `occt`). STEP import / export, meshing and GLB, requirement
  checks, drawings, assemblies and face regions run on `app/cad/occ/` (plain `TopoDS_Shape` helpers).
  `KERNEL_VERSION` is `ocp-7.9.3/cad-engine-3` (`app/cad/race_build.py`).
- **Every build runs in a CAD tool worker process** (`cad_engines/`, see `cad_engines/README.md`): `cadquery`,
  `build123d`, `ocp` and `simplecadapi`, each in its own venv synced from a hashed lock in `cad_engines/envs/`.
- **Generation is the worker race.** Each LLM round's spec is lowered to protocol 3 and raced on every allowed, healthy
  tool at once; the candidates are read back, checked and compared, and the review picks the winner
  (`app/services/engine_pipeline.py` `RaceBuilder`, `app/cad/candidate_review.py`). Healing (H1 / H2 / H3) and
  diagnosis run on `ocp`. A whole-spec rebuild (save, preview, restore, templates, imports, the authoring preflight,
  verification) is a single-member `ocp` build (`app/cad/ocp_build.py`).
- **Workers are required.** No setting turns them off, and nothing builds in-process: without a tool's env that tool
  is unavailable, and without the `ocp` env builds fail `environment_unavailable`. Local development needs at least
  `var/engine-envs/ocp`; the reset procedure below builds all four.
- **No pre-switch data** (decision D8 of `.trellis/tasks/11-04-native-ocp-kernel/prd.md`): projects, revisions, engine
  records and derived exports made before the switch (tag `pre-native-ocp-switch`) are neither migrated nor
  supported. Reset with the procedure below.

## Run locally

Requirements: Docker (for PostgreSQL), [uv](https://docs.astral.sh/uv/), Python 3.12.

```bash
docker compose up -d db                 # from the repo root: PostgreSQL 16 on localhost:5544
cd server
uv sync                                 # the API env; Apple Silicon with an x86 uv: uv venv --python cpython-3.12-macos-aarch64-none first
uv run alembic upgrade head
uv run python -m app.seed               # dev users + DEMO project + model configs (accounts in app/seed.py)
uv run uvicorn app.main:app --port 8000 # API + inline workflow workers
```

The CAD tool worker envs must exist before the first build: the first block of the
[reset procedure](#reset-procedure) builds them from their locks (or one env by hand: `cad_engines/README.md` §1).
On a fresh checkout the reset procedure replaces the commands above up to the seed.

Open http://localhost:8000/docs for the OpenAPI UI. Copy `.env.example` to
`.env` to change settings. Model keys go into `.env` (or the environment) as
`GEMINI_API_KEY` / `OPENAI_API_KEY`; model configs reference them by name and
the keys never enter the database. Without a key, AI nodes fail with
`missing_key`, and every non-AI feature (manual editor, import, drawings,
planning, quoting, workflows) still works.

`PARTROUTE_AI_SIMULATION=true` swaps in a deterministic fake model for local
demos; its results are marked `simulated` everywhere.

Run workers as a separate process instead of inside the API:

```bash
PARTROUTE_INLINE_WORKER=false uv run uvicorn app.main:app --port 8000
uv run python -m app.worker
```

Tests, by tier (`unit` needs nothing; `fast` adds the database; `cad` and `full` need the worker envs, and so does `fast` until
`tests/tiers.json` is measured; results under `var/test-results/`): `uv run python scripts/run_tests.py unit|fast|cad|full [--workers N]`; in Docker from the
repository root: `bash server/scripts/test-docker.sh fast`. After a code change run only the tests it affects:
`uv run python scripts/run_tests.py affected [--list --explain]` (the files changed against `HEAD` per git, or
`--changed PATH ...`), in Docker `bash server/scripts/test-docker.sh affected`; `fast` before a push, `full` only in the
nightly job or a baseline. Each pytest process makes and drops its own database next to
`PARTROUTE_TEST_DATABASE_URL` (default: the compose database). Contract:
[.trellis/spec/backend/testing.md](../.trellis/spec/backend/testing.md).

## Reset procedure

Data made before the native OCP switch is not supported (D8); this gives every developer a clean start: a new API env
and four worker envs from their locks, an empty migrated database, empty blob storage, and the seed. Stop the API and
any `python -m app.worker` first: the database drop ends their connections.

The commands name no path and no database. They act on what the app's settings resolve to (the environment, then
`server/.env`, then the defaults): the database of `PARTROUTE_DATABASE_URL` (default `partroute` on localhost:5544),
the blob directory `PARTROUTE_STORAGE_DIR` (default `server/var/blobs`), the worker envs under
`PARTROUTE_ENGINE_ENV_ROOT` (default `server/var/engine-envs`), and the API env at `UV_PROJECT_ENVIRONMENT` (uv's
default `server/.venv`). Check `server/.env` first: the database it names is dropped. Set those variables to reset
other targets. Run each block from `server/` in bash or zsh; each block stands alone.

1. Environments. The API env (bare OCP; the runtime-profile check fails if build123d or CadQuery got into it), then the
   four worker envs, each recreated from its lock and probed (`"healthy": true`). The Python is the machine's native
   CPython 3.12 (an x86 uv on Apple Silicon would otherwise pick an x86 one); only these two platforms have locks.

```bash
case "$(uname -s)-$(uname -m)" in
  Darwin-arm64) py=cpython-3.12-macos-aarch64-none lock=macos-arm64 ;;
  Linux-x86_64) py=cpython-3.12-linux-x86_64-gnu lock=linux-x86_64 ;;
  *) py= lock= ; echo "no CAD tool locks for $(uname -s)-$(uname -m)" >&2 ;;
esac
uv venv --clear --python "${py:?}"
uv sync --frozen
uv run --frozen python -c "from app.cad.runtime_profile import require; require()"
root=$(uv run --frozen python -c "from app.config import get_settings; print(get_settings().engine_env_root)")
for pair in b123d:build123d cq:cadquery ocp:ocp scad:simplecadapi; do
  dir=${pair%%:*} tool=${pair#*:}
  uv venv --clear --python "${py:?}" "$root/$dir"
  uv pip sync --python "$root/$dir/bin/python" "cad_engines/envs/$dir.${lock:?}.lock"
  printf '%s: ' "$tool"
  "$root/$dir/bin/python" -I cad_engines/probe.py "$tool" | grep -o '"healthy": [a-z]*'
done
```

2. Database: drop and recreate it (as the database user of the URL, connected to `postgres`), then run every migration.

```bash
uv run --frozen python - <<'EOF'
from sqlalchemy import create_engine, make_url, text
from app.config import get_settings
url = make_url(get_settings().database_url)
admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
with admin.connect() as db:
    db.execute(text(f'drop database if exists "{url.database}" with (force)'))
    db.execute(text(f'create database "{url.database}"'))
print("empty database", url.render_as_string())
EOF
uv run --frozen alembic upgrade head
```

3. Blob storage. Every stored file is a blob, derived exports included (colored STEP / GLB, drawing packages, DWG
   conversions); their `derived_exports` cache rows went with the database. A `gcs` backend is refused here: empty
   that bucket with its own tools. Worker job folders need nothing: the runner deletes each one when its job ends.

```bash
uv run --frozen python - <<'EOF'
import shutil
from app.config import get_settings
s = get_settings()
if s.storage_backend != "local":
    raise SystemExit(f"storage backend {s.storage_backend}: empty bucket {s.gcs_bucket} with its own tools")
shutil.rmtree(s.storage_dir, ignore_errors=True)
print("empty blob storage", s.storage_dir)
EOF
```

4. Seed: dev users, the DEMO project and model configs (`app/seed.py`).

```bash
uv run --frozen python -m app.seed
```

Then start the API as in [Run locally](#run-locally). `GET /api/v1/cad/tools` shows the API profile and each tool's
health; in-process caches (tool health, the preflight verdicts) start empty with the new process.

## Layout

| Path | What |
|---|---|
| `app/api/` | HTTP routers (auth, projects, parts, files, revisions, drawings, manufacturing, workflows, ai, system; project management layer: tasks, assets, approval_requests, overview, template_library, milestone_reviews, process_modules, notifications) |
| `app/services/` | Business services shared by routers and workflow nodes |
| `app/cad/` | Geometry library on native OCP: operation schema (`ops.py`), OCP helpers (`occ/`), worker runner, race review and `BuildResult` adapter, imports, drawings, diff — no DB |
| `cad_engines/` | CAD tool workers (protocol 3, one process per job), their probes and env locks (`cad_engines/README.md`) |
| `app/ai/` | Model providers (Gemini, OpenAI, OpenAI-compatible), modeling and drawing-intake agents — no DB |
| `app/domain/` | Deterministic planning and costing rules — no DB, no clock |
| `app/modeling_guidance/` | Static CAD modeling guidance for agents (adapted from SimpleCADAPI, Apache-2.0; see `content/NOTICE`) and its stdlib-only loader — no DB |
| `app/workflow/` | Node catalog, graph validation, run engine, handlers, templates |
| `alembic/` | Database migrations |

Contracts between these parts: `.trellis/tasks/archive/2026-10/10-02-v04-platform/design.md`. The project management layer (tasks, asset catalogue, deliverables, approval requests, template versions, stage reviews, process modules, notifications) follows `docs/archive/project-task-asset-design.zh-CN.md`; its implementation contracts are `.trellis/tasks/archive/2026-10/10-05-project-task-asset/design.md` (P0–P2) and `.trellis/tasks/archive/2026-10/10-05-templates-stages/design.md` (P3–P4). The worker also dispatches outbox events into in-app notifications.

## Modeling guidance (agents)

`app/modeling_guidance/content/` holds nine short topics (feature ordering, repairing kernel errors by code, datums, validation and
reporting, requirements, ...). Two read-only surfaces serve them; neither changes the modeling prompts:

- **Registry tool** `read_modeling_guidance`: offered to the AI workspace ask agent and the main agent (not to agent profiles).
  `PARTROUTE_MODELING_GUIDANCE_TOOL=false` hides it.
- **Standalone MCP server** (stdio), for outside agents such as Claude Code or Codex. It is not part of the API server or the
  worker and needs the optional `guidance-mcp` dependency group (`mcp`), which the default install and the image do not contain:

  ```bash
  cd server && uv run --frozen --group guidance-mcp python -m app.modeling_guidance.mcp_server
  ```

  Register that command in your agent's MCP configuration, for example
  `claude mcp add partroute-guidance -- uv run --frozen --group guidance-mcp --directory <repo>/server python -m app.modeling_guidance.mcp_server`.
  Tools: `list_guidance`, `read_guidance(topic, section?)`, `search_guidance(query)`.

Not measured: whether agents use the look-ups or whether they improve results. The modeling agent itself has no tool loop and does not read them.

## Deploy (Google Cloud)

Deployed as a demo on 2026-10-10 (Cloud Run + Cloud SQL, Tokyo); the step-by-step runbook with the exact commands is [docs/deploy-gcp.zh-CN.md](../docs/deploy-gcp.zh-CN.md). Summary:

1. **Database**: Cloud SQL for PostgreSQL 16. Set `PARTROUTE_DATABASE_URL`
   (Cloud SQL connector or private IP) from Secret Manager.
2. **Files**: a GCS bucket; set `PARTROUTE_STORAGE_BACKEND=gcs` and
   `PARTROUTE_GCS_BUCKET`. The service account needs object read/write.
3. **Image**: `docker build --platform linux/amd64 -t REGION-docker.pkg.dev/PROJECT/partroute/server .`
   then push to Artifact Registry.
4. **API service**: Cloud Run with the image; env `PARTROUTE_ENV=prod`,
   `PARTROUTE_CORS_ORIGINS=https://<frontend-host>`, keys from Secret Manager
   (`GEMINI_API_KEY`, optionally `OPENAI_API_KEY`). Run migrations once per
   release with a Cloud Run job: `alembic upgrade head`.
5. **Workers**: either keep `PARTROUTE_INLINE_WORKER=true` with CPU always
   allocated and min instances ≥ 1, or deploy the same image as a second
   service running `python -m app.worker` with `PARTROUTE_INLINE_WORKER=false`
   on the API.
6. **Rollback**: Cloud Run revisions roll back independently of the frontend;
   migrations are additive so the previous revision keeps working.

Memory: the API's own OCCT work needs about 1 GiB. Every build adds worker processes (a race runs one per allowed
tool), each limited to `PARTROUTE_ENGINE_JOB_MEMORY_MB` (default 4096), at most `PARTROUTE_ENGINE_MAX_PARALLEL_JOBS`
(default 8) at once per API process.
