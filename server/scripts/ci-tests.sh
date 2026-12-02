#!/usr/bin/env bash
# Provision and run one test tier on a Linux x86_64 CI runner (non-root shell executor, no Docker, no sudo), or on any
# Linux machine. Contract: .trellis/spec/backend/testing.md and design.md section 9.
#
#   bash server/scripts/ci-tests.sh <unit|fast|cad|full> [--tools DIR] [--postgres-url URL]
#                                   [--python PATH] [--engine-envs DIR] [-- <extra pytest args>]
#
#   --tools DIR         owned tools folder (default $CI_PROJECT_DIR/.ci-tools in CI, else server/var/ci-tools)
#   --postgres-url URL  use this server (it must allow CREATE DATABASE) instead of a job-local PostgreSQL 16
#   --python PATH       use this interpreter's environment (it must have the locked dev group); skips uv and the sync
#   --engine-envs DIR   use existing engine environments (b123d cq ocp scad); skips their installation
#
# Pinned downloads (HTTPS), versions and sha256 recorded 2026-11-20:
#   uv 0.13.9  uv-x86_64-unknown-linux-gnu.tar.gz   sha256 from the release's published .sha256 file
#   micromamba 2.10.0-0  micromamba-linux-64        sha256 computed at download on 2026-11-20 (the release publishes none)
# Egress needed: github.com (+ release assets), pypi.org / files.pythonhosted.org (uv sync), conda.anaconda.org
# (conda-forge, only for the job-local PostgreSQL). tier unit needs no database and no engine environments.
set -euo pipefail

UV_VERSION=0.13.9
UV_SHA256=a7fbaff2b9a271d85c1bdb540941090fd1ce011797b4abeb48e4dcd39c2471d5
MM_VERSION=2.10.0-0
MM_SHA256=701f39c06f8e6a670a0e186c8479b9e5c0502a2f0cda6cef65d83bdd2875e8bd
PG_SPEC='postgresql=16'
ENVS=(b123d cq ocp scad)
declare -A PROBE=([b123d]=build123d [cq]=cadquery [ocp]=ocp [scad]=simplecadapi)

die() { echo "ci-tests: $*" >&2; exit 1; }

SERVER="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
tier="${1:-}"; [[ $# -gt 0 ]] && shift
case "${tier}" in unit|fast|cad|full) ;; *) die "usage: ci-tests.sh <unit|fast|cad|full> [options]" ;; esac

tools=""; pg_url=""; py=""; env_root=""; extra=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --tools) tools="${2:?}"; shift 2 ;;
    --postgres-url) pg_url="${2:?}"; shift 2 ;;
    --python) py="${2:?}"; shift 2 ;;
    --engine-envs) env_root="${2:?}"; shift 2 ;;
    --) shift; extra=("$@"); break ;;
    *) die "unknown option: $1" ;;
  esac
done

[[ "$(uname -s)-$(uname -m)" == Linux-x86_64 ]] || die 'Linux x86_64 only.'
for tool in python3 tar curl sha256sum; do
  command -v "${tool}" >/dev/null || die "required tool missing: ${tool}"
done

in_ci=0
if [[ "${CI_PROJECT_DIR:-}" == /* ]]; then in_ci=1; fi
if [[ -z "${tools}" ]]; then
  if (( in_ci )); then tools="${CI_PROJECT_DIR}/.ci-tools"; else tools="${SERVER}/var/ci-tools"; fi
fi
# Same ownership rule as deploy/gitlab/bootstrap.sh: never use a symlink or a folder this script did not create.
if [[ -L "${tools}" || ( -e "${tools}" && ! -f "${tools}/.nexurgy-bootstrap" ) ]]; then
  die "refusing to use an unmanaged or symlinked tools folder: ${tools}"
fi
mkdir -p "${tools}"
tools="$(cd "${tools}" && pwd)"
touch "${tools}/.nexurgy-bootstrap"

download() { # url destination
  echo "Downloading $1" >&2
  curl -fsSL --retry 3 --connect-timeout 30 -o "$2" "$1"
}
check_sha() { # file expected
  [[ "$(sha256sum "$1" | cut -d' ' -f1)" == "$2" ]] || die "sha256 verification failed: $1"
}

# 1. uv and the Python environment --------------------------------------------------------------------------------
export UV_CACHE_DIR="${tools}/uv-cache" UV_PYTHON_INSTALL_DIR="${tools}/python" UV_LINK_MODE=copy
uv=""
if [[ -z "${py}" || ( "${tier}" =~ ^(cad|full)$ && -z "${env_root}" ) ]]; then
  uv="${tools}/uv-${UV_VERSION}/uv"
  if [[ ! -x "${uv}" ]]; then
    mkdir -p "${tools}/uv-${UV_VERSION}"
    archive="${tools}/uv.tar.gz"
    download "https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-x86_64-unknown-linux-gnu.tar.gz" "${archive}"
    check_sha "${archive}" "${UV_SHA256}"
    tar -xzf "${archive}" -C "${tools}/uv-${UV_VERSION}" --strip-components=1
    rm -f "${archive}"
  fi
fi
if [[ -z "${py}" ]]; then
  export UV_PROJECT_ENVIRONMENT="${tools}/venv"
  (cd "${SERVER}" && "${uv}" sync --frozen --group dev --extra gcs --no-install-project --python 3.12)
  py="${tools}/venv/bin/python"
fi
[[ -x "${py}" ]] || die "no interpreter at ${py}"

# 2. PostgreSQL 16 (not for unit) -----------------------------------------------------------------------------------
pg_tmp=""
cleanup() {
  if [[ -n "${pg_tmp}" ]]; then
    "${tools}/pg/bin/pg_ctl" -D "${pg_tmp}/data" -m immediate stop >/dev/null 2>&1 || true
    rm -rf -- "${pg_tmp}"
  fi
}
trap cleanup EXIT
if [[ "${tier}" == unit ]]; then
  : # unit tests never reach a database; conftest.pytest_configure points the URL at a closed port under --tier unit
elif [[ -n "${pg_url}" ]]; then
  export PARTROUTE_TEST_DATABASE_URL="${pg_url}"
else
  (( EUID != 0 )) || die 'PostgreSQL refuses to run as root: pass --postgres-url, or run as a normal user.'
  mm="${tools}/micromamba-${MM_VERSION}"
  if [[ ! -x "${mm}" ]]; then
    download "https://github.com/mamba-org/micromamba-releases/releases/download/${MM_VERSION}/micromamba-linux-64" "${mm}.part"
    check_sha "${mm}.part" "${MM_SHA256}"
    chmod 0755 "${mm}.part"; mv "${mm}.part" "${mm}"
  fi
  if [[ ! -x "${tools}/pg/bin/initdb" ]]; then
    MAMBA_ROOT_PREFIX="${tools}/mamba" "${mm}" create -y -q -p "${tools}/pg" -c conda-forge --override-channels "${PG_SPEC}"
  fi
  pg_tmp="$(mktemp -d "${TMPDIR:-/tmp}/partroute-pg.XXXXXX")"
  "${tools}/pg/bin/initdb" -D "${pg_tmp}/data" -U partroute --auth=trust -E UTF8 >/dev/null
  port="$("${py}" -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')"
  "${tools}/pg/bin/pg_ctl" -D "${pg_tmp}/data" -l "${pg_tmp}/pg.log" -w \
    -o "-p ${port} -k ${pg_tmp} -c listen_addresses=127.0.0.1 -c fsync=off -c synchronous_commit=off -c full_page_writes=off -c max_connections=200" start >/dev/null \
    || { cat "${pg_tmp}/pg.log" >&2; die 'job-local PostgreSQL did not start'; }
  export PARTROUTE_TEST_DATABASE_URL="postgresql+psycopg://partroute@127.0.0.1:${port}/partroute_test"
  echo "job-local PostgreSQL 16 on 127.0.0.1:${port}"
fi

# 3. Engine environments (cad, full) --------------------------------------------------------------------------------
if [[ "${tier}" =~ ^(cad|full)$ ]]; then
  if [[ -z "${env_root}" ]]; then
    env_root="${tools}/engine-envs"
    for env in "${ENVS[@]}"; do
      dest="${env_root}/${env}"
      if [[ -x "${dest}/bin/python" ]] && "${dest}/bin/python" -I "${SERVER}/cad_engines/probe.py" "${PROBE[$env]}" >/dev/null 2>&1; then
        continue
      fi
      rm -rf -- "${dest}"
      "${uv}" venv --python 3.12 "${dest}"
      "${uv}" pip sync --python "${dest}/bin/python" "${SERVER}/cad_engines/envs/${env}.linux-x86_64.lock"
      "${dest}/bin/python" -I "${SERVER}/cad_engines/probe.py" "${PROBE[$env]}" >/dev/null
    done
  fi
  export PARTROUTE_ENGINE_ENV_ROOT="${env_root}"
fi

# 4. Run -------------------------------------------------------------------------------------------------------------
args=("${tier}")
if (( in_ci )); then args+=(--out "${CI_PROJECT_DIR}/test-results"); fi
if [[ "${tier}" == full ]]; then args+=(--strict-tiers); fi
set +e
(cd "${SERVER}" && "${py}" scripts/run_tests.py "${args[@]}" ${extra[@]+-- "${extra[@]}"})
status=$?
set -e
exit "${status}"
