#!/usr/bin/env bash
# Run one test tier in Docker against a throwaway in-memory PostgreSQL and a read-only mount of the checkout.
#
#   bash server/scripts/test-docker.sh <unit|fast|cad|full> [-- <extra pytest args>]
#   bash server/scripts/test-docker.sh affected [--base REF | --changed PATH ...] [--depth 1|2] [--tier full|fast]
#                                      [--list] [--explain] [-- <extra pytest args>]
#
# affected: only the test files a change affects (run_tests.py affected). The changed paths are --changed
# (repository-relative) or, from git on this host (the image has none), the working tree and the index against --base
# (default HEAD) plus untracked files; the selection is made in the container. No changed path: exit 0, no container.
# The paths go in as a file, <results>/changed.txt (--changed-from /out/changed.txt; hundreds of paths would exceed the
# Windows command line), which stays with the results (a listing removes it with its folder).
#
# Git Bash (Windows), Linux and macOS. Env: PARTROUTE_TEST_MEMORY (tests container, default 2560m; an explicit value is
# never lowered: below the headroom the run is refused, exit 3), PARTROUTE_TEST_DB_MEMORY (512m), PARTROUTE_TEST_CPUS (2),
# PARTROUTE_TEST_WORKERS (2), PARTROUTE_TEST_SESSIONS (1: run_tests.py --sessions, separate pytest processes so a 4 GB
# Docker VM holds a whole run; not for affected). Results: server/var/test-results/<stamp>-<tier>/. Contract:
# .trellis/spec/backend/testing.md
set -euo pipefail
export MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*'

usage() {
  echo "usage: test-docker.sh <unit|fast|cad|full> [-- pytest args]" >&2
  echo "       test-docker.sh affected [--base REF | --changed PATH ...] [--depth 1|2] [--tier full|fast] [--list]" \
       "[--explain] [-- pytest args]" >&2
  exit 2
}
TIER="${1:-}"
case "$TIER" in unit|fast|cad|full|affected) shift ;; *) usage ;; esac

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Git Bash: path conversion is off (above), so docker.exe must get Windows paths (C:/...) for the build context, -f
# files and bind mounts; Git Bash's own tools accept that form too. Elsewhere `pwd -W` does not exist: the plain path.
SERVER_DIR="$(cd "$SCRIPT_DIR/.." && { pwd -W 2>/dev/null || pwd; })"
REPO_DIR="$(cd "$SCRIPT_DIR/../.." && { pwd -W 2>/dev/null || pwd; })"
REPO_POSIX="$(cd "$SCRIPT_DIR/../.." && pwd)"

# A --changed path as the container needs it: repository-relative with `/`. One that exists from this shell's folder,
# and an absolute one inside the checkout (C:/..., C:\..., /c/...), is made relative to the checkout; any other passes
# as given (a deleted file, or already repository-relative), and run_tests.py refuses one that is still absolute.
repo_relative() {
  local p="${1//\\//}" dir
  if [ -e "$p" ]; then
    dir="$(cd "$(dirname "$p")" && pwd)"
    p="${dir%/}/$(basename "$p")"
  fi
  case "$p" in
    "$REPO_POSIX"/*) p="${p#"$REPO_POSIX"/}" ;;
    "$REPO_DIR"/*) p="${p#"$REPO_DIR"/}" ;;
  esac
  printf '%s\n' "$p"
}

# affected: the options before `--` are the selection's; the changed list is made here, before any container.
SELECT=()
LIST=0
if [ "$TIER" = affected ]; then
  BASE=""
  GIVEN=0
  CHANGED=()
  while [ "$#" -gt 0 ] && [ "$1" != "--" ]; do
    case "$1" in
      --base) [ "$#" -ge 2 ] || usage; BASE="$2"; shift 2 ;;
      --base=*) BASE="${1#--base=}"; shift ;;
      --changed)
        shift; GIVEN=1
        while [ "$#" -gt 0 ] && [ "${1#-}" = "$1" ]; do CHANGED+=("$(repo_relative "$1")"); shift; done ;;
      --depth|--tier) [ "$#" -ge 2 ] || usage; SELECT+=("$1" "$2"); shift 2 ;;
      --depth=*|--tier=*|--explain) SELECT+=("$1"); shift ;;
      --list) LIST=1; SELECT+=("$1"); shift ;;
      *) echo "test-docker.sh affected: unknown option $1" >&2; usage ;;
    esac
  done
  if [ "$GIVEN" -eq 1 ] && [ -n "$BASE" ]; then
    echo "test-docker.sh affected: --base and --changed exclude each other" >&2
    exit 2
  fi
  if [ "$GIVEN" -eq 1 ] && [ "${#CHANGED[@]}" -eq 0 ]; then
    echo "test-docker.sh affected: --changed needs at least one path" >&2
    usage
  fi
  if [ "$GIVEN" -eq 0 ]; then
    BASE="${BASE:-HEAD}"
    command -v git >/dev/null 2>&1 || { echo "refused: git not found: pass --changed PATH ..." >&2; exit 2; }
    git -C "$REPO_DIR" rev-parse --verify --quiet "${BASE}^{commit}" >/dev/null \
      || { echo "refused: --base $BASE names no commit" >&2; exit 2; }
    LISTED="$(mktemp)"
    if ! { git -C "$REPO_DIR" diff --name-only --no-renames -z "$BASE" -- \
           && git -C "$REPO_DIR" diff --cached --name-only --no-renames -z "$BASE" -- \
           && git -C "$REPO_DIR" ls-files --others --exclude-standard -z; } > "$LISTED"; then
      rm -f "$LISTED"
      echo "refused: git could not list the changes against $BASE" >&2
      exit 2
    fi
    while IFS= read -r -d '' f; do CHANGED+=("$f"); done < <(sort -zu "$LISTED")
    rm -f "$LISTED"
  fi
  if [ "${#CHANGED[@]}" -eq 0 ]; then
    echo "affected: no changed paths${BASE:+ (against $BASE)}: nothing to run"
    exit 0
  fi
  echo "affected: ${#CHANGED[@]} changed paths${BASE:+ (against $BASE)}"
fi
[ "${1:-}" = "--" ] && shift

COMPOSE="$SERVER_DIR/tests/docker/compose.yaml"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
NONCE="$(od -An -N2 -tx1 /dev/urandom | tr -d ' \n')"
PROJECT="pr-test-$(printf %s "$STAMP" | tr A-Z a-z)-${NONCE}"
OUT="$SERVER_DIR/var/test-results/${STAMP}-${TIER}"

to_mib() {  # 2560m | 8g | 512 (MiB) -> MiB
  local v; v="$(printf %s "$1" | tr A-Z a-z)"
  case "$v" in
    *g) echo $(( ${v%g} * 1024 )) ;;
    *m) echo "${v%m}" ;;
    *) echo "$v" ;;
  esac
}

DB_MEM="${PARTROUTE_TEST_DB_MEMORY:-512m}"
EXPLICIT=0; [ -n "${PARTROUTE_TEST_MEMORY:-}" ] && EXPLICIT=1
TESTS_MIB="$(to_mib "${PARTROUTE_TEST_MEMORY:-2560m}")"
DB_MIB="$(to_mib "$DB_MEM")"
MIN_TESTS_MIB=1536

# 1. Headroom: memory the Docker VM can still give, before anything is created.
AVAIL_KB="$(docker run --rm postgres:16-alpine sh -c "grep MemAvailable /proc/meminfo" | awk '{print $2}')"
[ -n "$AVAIL_KB" ] || { echo "cannot read the Docker VM's available memory" >&2; exit 3; }
AVAIL_MIB=$(( AVAIL_KB / 1024 ))
NEED_MIB=$(( TESTS_MIB + DB_MIB + 256 ))
if [ "$AVAIL_MIB" -lt "$NEED_MIB" ]; then
  if [ "$EXPLICIT" -eq 0 ]; then
    while [ "$TESTS_MIB" -gt "$MIN_TESTS_MIB" ] && [ $(( TESTS_MIB + DB_MIB + 256 )) -gt "$AVAIL_MIB" ]; do
      TESTS_MIB=$(( TESTS_MIB - 128 ))
    done
  fi
  NEED_MIB=$(( TESTS_MIB + DB_MIB + 256 ))
  if [ "$AVAIL_MIB" -lt "$NEED_MIB" ] || [ "$TESTS_MIB" -lt "$MIN_TESTS_MIB" ]; then
    echo "refused: Docker has ${AVAIL_MIB} MiB available, this run needs ${NEED_MIB} MiB" \
         "(tests ${TESTS_MIB}, database ${DB_MIB}, 256 headroom; minimum tests memory ${MIN_TESTS_MIB})." \
         "Free memory or raise the Docker Desktop VM limit." >&2
    exit 3
  fi
  echo "memory: tests container lowered to ${TESTS_MIB} MiB (available ${AVAIL_MIB} MiB)"
fi
export PARTROUTE_TEST_MEMORY="${TESTS_MIB}m" PARTROUTE_TEST_DB_MEMORY="$DB_MEM"

# 2. Images (layer-cached; the production Dockerfile is used unchanged).
BUILD_ARGS=()
[ -n "${HTTP_PROXY:-}" ] && BUILD_ARGS+=(--build-arg "HTTP_PROXY=$HTTP_PROXY")
[ -n "${HTTPS_PROXY:-}" ] && BUILD_ARGS+=(--build-arg "HTTPS_PROXY=$HTTPS_PROXY")
docker build ${BUILD_ARGS[@]+"${BUILD_ARGS[@]}"} -t partroute-server:test-base "$SERVER_DIR"
docker build ${BUILD_ARGS[@]+"${BUILD_ARGS[@]}"} --build-arg BASE=partroute-server:test-base -t partroute-server:test \
  -f "$SERVER_DIR/tests/docker/Dockerfile" "$SERVER_DIR"

# 3. Run; everything of this project is removed on exit, error or interrupt.
#    `docker compose run` runs in the background and the script waits for it: bash runs a trap only after a foreground
#    command returns, and under Git Bash a signal never reaches docker.exe (a native process), so a foreground run went
#    on after Ctrl-C (seen 2026-11-21). On INT / TERM the run container gets SIGINT (run_tests.py passes it to pytest,
#    which writes its summary and junit), the script waits up to 120 s for it to stop (a second Ctrl-C: at once), then
#    the EXIT trap removes the project. `-T`: no tty even from a terminal; with one, run_tests.py would take the SIGINT
#    for a terminal Ctrl-C that pytest already got and not pass it on.
mkdir -p "$OUT"
export PARTROUTE_TEST_OUT="$OUT"
RUN_NAME="${PROJECT}-tests"
RUN_PID=""
RUN_DONE=""
cleanup() {
  trap '' INT TERM  # a repeated Ctrl-C must not cut the removal short
  # Interrupted before the run container existed (compose still creating the network or db): stop the client, or it
  # would go on creating the project after `down`. Once the container exists, compose ends with it (`rm -f` below).
  if [ -n "$RUN_PID" ] && [ -z "$RUN_DONE" ] && ! docker inspect "$RUN_NAME" >/dev/null 2>&1; then
    kill -KILL "$RUN_PID" >/dev/null 2>&1 || true
    wait "$RUN_PID" >/dev/null 2>&1 || true
  fi
  docker rm -f "$RUN_NAME" >/dev/null 2>&1 || true
  docker compose -p "$PROJECT" -f "$COMPOSE" down -v --remove-orphans >/dev/null 2>&1 || true
  if [ "$LIST" -eq 1 ]; then  # a listing writes no results
    rm -f "$OUT/changed.txt"
    rmdir "$OUT" >/dev/null 2>&1 || true
  fi
}
interrupted() {
  trap 'exit 130' INT TERM
  echo "interrupted: stopping the test run (up to 120 s for pytest's summary; Ctrl-C again to stop at once)" >&2
  docker kill --signal INT "$RUN_NAME" >/dev/null 2>&1 || true
  local _
  for _ in $(seq 120); do
    [ "$(docker inspect -f '{{.State.Running}}' "$RUN_NAME" 2>/dev/null)" = true ] || break
    sleep 1
  done
  exit 130
}
trap cleanup EXIT
trap interrupted INT TERM
echo "project: $PROJECT  results: $OUT"
EXTRA=(); [ "$#" -gt 0 ] && EXTRA=(-- "$@")
if [ "$TIER" = affected ]; then
  printf '%s\n' "${CHANGED[@]}" > "$OUT/changed.txt"  # /out/changed.txt in the container
  RUN_ARGS=(affected ${SELECT[@]+"${SELECT[@]}"} --changed-from /out/changed.txt
            --workers "${PARTROUTE_TEST_WORKERS:-2}")
else
  RUN_ARGS=("$TIER" --workers "${PARTROUTE_TEST_WORKERS:-2}" --sessions "${PARTROUTE_TEST_SESSIONS:-1}")
fi
NO_DEPS=(); [ "$LIST" -eq 1 ] && NO_DEPS=(--no-deps)  # a listing needs no database
set +e
docker compose -p "$PROJECT" -f "$COMPOSE" run --rm -T --name "$RUN_NAME" ${NO_DEPS[@]+"${NO_DEPS[@]}"} tests \
  "${RUN_ARGS[@]}" ${EXTRA[@]+"${EXTRA[@]}"} &
RUN_PID=$!
wait "$RUN_PID"
CODE=$?
RUN_DONE=1
set -e
if [ "$LIST" -eq 1 ]; then echo "listed (exit $CODE)"; else echo "results: $OUT (exit $CODE)"; fi
exit "$CODE"
