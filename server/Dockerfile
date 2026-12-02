# Nexurgy API / worker image (Cloud Run). Build from server/:
#   docker build -t partroute-server .
# Same image runs the API (default) or a worker:
#   docker run ... partroute-server python -m app.worker

# --------------------------------------------------------------------------- #
# LibreDWG 0.14 command-line tools for native DWG (app/cad/dwg.py, DWG_NOTES.md).
# Built from the pinned official GNU tarball, verified by sha256, on the same
# base image as the runtime so the binaries match its glibc. LibreDWG is
# GPL-3.0-or-later: the server only runs these tools as separate processes and
# never loads libredwg into Python. If this image is ever distributed, ship the
# tarball (or a written offer) with it; SOURCE below records what was built.
# --------------------------------------------------------------------------- #
FROM python:3.12-slim AS libredwg-build

ARG LIBREDWG_VERSION=0.14
ARG LIBREDWG_SHA256=cb6ee0b078c6d9e0f09d66f1feac33ba6342df88ae544e9f9335fab475218351

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl gcc libc6-dev make pkg-config \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /src
RUN curl -fsSLo libredwg.tar.gz "https://ftp.gnu.org/gnu/libredwg/libredwg-${LIBREDWG_VERSION}.tar.gz" \
 && echo "${LIBREDWG_SHA256}  libredwg.tar.gz" | sha256sum -c - \
 && tar -xzf libredwg.tar.gz \
 && cd "libredwg-${LIBREDWG_VERSION}" \
 && ./configure --prefix=/opt/libredwg --disable-bindings --disable-static --disable-docs \
        LDFLAGS="-Wl,-rpath,/opt/libredwg/lib" \
 && make -j"$(nproc)" \
 && make install-strip \
 && out=/opt/libredwg-runtime \
 && mkdir -p "$out/bin" "$out/lib" "$out/share/licenses/libredwg" \
 && cp /opt/libredwg/bin/dwg2dxf /opt/libredwg/bin/dxf2dwg /opt/libredwg/bin/dwgread /opt/libredwg/bin/dwgwrite "$out/bin/" \
 && cp -P /opt/libredwg/lib/libredwg.so* "$out/lib/" \
 && cp COPYING "$out/share/licenses/libredwg/" \
 && printf 'LibreDWG %s (GPL-3.0-or-later)\nsource: https://ftp.gnu.org/gnu/libredwg/libredwg-%s.tar.gz\nsha256: %s\nconfigure: --prefix=/opt/libredwg --disable-bindings --disable-static --disable-docs LDFLAGS=-Wl,-rpath,/opt/libredwg/lib\nbuild: make install-strip; copied: bin/dwg2dxf bin/dxf2dwg bin/dwgread bin/dwgwrite lib/libredwg.so*\n' \
        "${LIBREDWG_VERSION}" "${LIBREDWG_VERSION}" "${LIBREDWG_SHA256}" > "$out/share/licenses/libredwg/SOURCE"

# --------------------------------------------------------------------------- #
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PORT=8080

# OCCT (via cadquery-ocp) needs a few shared libraries that slim images lack.
# Fonts let ezdxf measure text (DXF/DWG extents; the slim image has none):
# fonts-dejavu-core (~3 MB) is ezdxf's fallback font and covers Latin and the
# drawing symbols (Ø × ↧ ⌴); fonts-wqy-microhei (~5 MB, one TTC) is a small
# CJK font covering GB2312/GBK for Chinese drawings, where Noto CJK would add
# about 100 MB.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libxrender1 libxext6 \
        fonts-dejavu-core fonts-wqy-microhei \
 && rm -rf /var/lib/apt/lists/*

# Tesseract OCR for raster drawing recognition (app/recognition/ocr.py): the Debian packages of the engine and the
# English and Simplified Chinese trained data. Tesseract and its tessdata are Apache-2.0; the server only runs the
# `tesseract` CLI as a separate process (TSV output) and records its version and languages on every page read.
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng tesseract-ocr-chi-sim \
 && rm -rf /var/lib/apt/lists/* \
 && tesseract --version && tesseract --list-langs

# LibreDWG: only the four CLI tools, the shared library and the licence/source note.
COPY --from=libredwg-build /opt/libredwg-runtime /opt/libredwg
ENV PATH="/opt/libredwg/bin:$PATH"
RUN dwg2dxf --version && dxf2dwg --version && dwgread --version && dwgwrite --version

COPY --from=ghcr.io/astral-sh/uv:0.10 /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock ./
# --no-cache: uv's download cache would otherwise stay in the layer next to the venv (about doubling it).
RUN uv sync --frozen --no-dev --extra gcs --no-install-project --no-cache

# The four CAD tool environments (cad_engines/README.md): each its own venv synced from its hashed Linux lock, so the
# full (CadQuery) and novtk OCP distributions never share a site-packages. The API venv above is bare OCP
# (cadquery-ocp-novtk 7.9.3.1.1, OCCT 7.9.3; no build123d or CadQuery: every build runs in a worker); SimpleCADAPI
# 2.2.7 (scad) carries its own statically linked OCCT 7.9.3, which its probe checks separately. No other CAD stack is
# in this image.
# One temporary cache and hardlinks: the envs that pin the same wheel (cadquery-ocp-novtk in b123d, ocp and scad) share
# one copy of its files in this layer, and the cache itself is deleted in the same step so it never reaches the image.
COPY cad_engines/envs ./cad_engines/envs
RUN export UV_CACHE_DIR=/tmp/uv-cache UV_LINK_MODE=hardlink \
 && for env in b123d cq ocp scad; do \
      uv venv --python /usr/local/bin/python3.12 "/app/var/engine-envs/$env" \
      && uv pip sync --python "/app/var/engine-envs/$env/bin/python" "cad_engines/envs/$env.linux-x86_64.lock" \
      || exit 1; \
    done \
 && rm -rf /tmp/uv-cache

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
COPY cad_engines ./cad_engines
# Benchmark graders (E3): vendored oracles and their runner, started under python -I by app/evaluation/graders.py.
COPY eval_graders ./eval_graders

ENV PATH="/app/.venv/bin:$PATH"
# Warm the OCP import cache and ezdxf's font cache so the first request is not slow; refuse to build an image whose
# API or tool environments are not the target CAD profile (the same checks the API runs at startup and per tool).
RUN python -c "import OCP; from ezdxf.fonts import fonts; fonts.build_system_font_cache()" \
 && python -c "from app.cad.runtime_profile import require; require()" \
 && /app/var/engine-envs/b123d/bin/python -I cad_engines/probe.py build123d >/dev/null \
 && /app/var/engine-envs/cq/bin/python -I cad_engines/probe.py cadquery >/dev/null \
 && /app/var/engine-envs/ocp/bin/python -I cad_engines/probe.py ocp >/dev/null \
 && /app/var/engine-envs/scad/bin/python -I cad_engines/probe.py simplecadapi >/dev/null

EXPOSE 8080
# tini as PID 1 reaps orphans: a CAD worker's process group is killed on timeout or interrupt (app/cad/engine_runner.py),
# and a grandchild left behind would otherwise stay a zombie until the container ends. -s makes it a subreaper when it
# is not PID 1 (compose `init: true`). A command (`docker run ... python -m app.worker`) still runs under it; Cloud Run's
# --command replaces the ENTRYPOINT (the migration job, deploy/gcp/deploy.sh), which then runs without it. `exec`: tini
# forwards SIGTERM to its child only, and this image's sh does not exec a lone -c command by itself, so without it sh
# would take the SIGTERM and exit, and uvicorn would be killed with the container instead of shutting down.
RUN apt-get update \
 && apt-get install -y --no-install-recommends tini \
 && rm -rf /var/lib/apt/lists/* \
 && tini --version
ENTRYPOINT ["tini", "-s", "--"]
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]
