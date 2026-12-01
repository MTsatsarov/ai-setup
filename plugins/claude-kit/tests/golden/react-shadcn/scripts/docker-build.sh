#!/usr/bin/env bash
# =====================================================
# docker-build.sh — run one verify BUILD step of React Shadcn in Docker
# =====================================================
#
#   docker-build.sh [--worktree <path>] <step-name>
#   docker-build.sh --list                 the steps this script can run
#
# Generated because project.docker_builds is on. verify.sh calls it for every
# build and lint step; tests stay on the host. Read the docker-env skill for
# the why and the knobs.
#
# It takes a STEP NAME, never a command. The repo is mounted read-write, so an
# arbitrary command (`git reset --hard`, say) would get past every hook that
# guards the host; the table below is rendered from the fragments' verify
# steps, which makes "what can run in here" the same list verify.sh runs. The
# repo's git data is mounted read-only on top, for the same reason.
#
# Prints the step's output and exits with its exit code. Docker not running, a
# container killed at its memory limit, or a toolchain image that cannot be
# built prints one `CAUSE:` line to stderr and exits 125 — verify.sh turns it
# into a no-retry verdict, because none of them is a code problem.
#
# Why each piece exists:
#   - --memory caps the container, so a build can never take the whole host,
#     and one machine-wide lock runs one build container at a time, across
#     every project and worktree: two big builds in parallel are exactly what
#     pushes a laptop into swap.
#   - The repo is mounted at its own absolute path, so compiler errors name
#     files the caller can open, and build output lands where the host's own
#     test step expects it.
#   - node_modules comes from a Docker volume per lockfile, never the host's:
#     the host's has macOS/Windows native binaries (esbuild, SWC, lightningcss)
#     that do not run in a Linux container, and installing Linux ones into the
#     host's tree would break the host.
#   - .NET builds write to obj/docker/ (artifacts output), never into each
#     project's bin/ and obj/: the host's IDE restores into those with host
#     paths, and the two would keep invalidating each other. verify.sh's host
#     test step runs the test DLLs built here directly (`dotnet test <dll>`),
#     with no second build. It must not run `dotnet test --no-build` against
#     the solution with this ArtifactsPath: the restore output names NuGet
#     paths that exist only in the container, the test SDK is not imported,
#     and every test is skipped with a PASS.
#   - Containers run as the host user, so build output in the repo is owned by
#     you. A thin image layered on the pinned toolchain registers that uid,
#     because .NET's named mutexes fail for a uid with no passwd entry.
#
# Memory: DOCKER_BUILD_MEMORY (default 6g). Node heap: DOCKER_BUILD_NODE_HEAP_MB
# (default 4096). Needs perl or flock(1) for the lock — present on macOS, Linux
# and Git for Windows. Bash 3.2 compatible (macOS).
# =====================================================
set -uo pipefail

MEMORY="${DOCKER_BUILD_MEMORY:-6g}"
NODE_HEAP_MB="${DOCKER_BUILD_NODE_HEAP_MB:-4096}"
# Machine-wide on purpose: the lock exists to keep builds of DIFFERENT
# projects and worktrees from running at the same time.
LOCK_FILE="${DOCKER_BUILD_HOME:-$HOME/.cache/claude-kit-docker}/build.flock"

# --- the step table (rendered from the fragments' verify steps) ---------------
# step_def <name> → sets TOOLCHAIN IMAGE APP_DIR RUN, or returns 1
step_def() {
  case "$1" in
    backend-build)
      TOOLCHAIN='dotnet'; IMAGE='mcr.microsoft.com/dotnet/sdk:10.0.301-noble'; APP_DIR='src/ReactShadcn.Api'
      RUN='dotnet build ReactShadcn.slnx -v q --nologo' ;;
    frontend-lint)
      TOOLCHAIN='node'; IMAGE='node:24.19.0-bookworm-slim'; APP_DIR='apps/web'
      RUN='npm --prefix apps/web run lint' ;;
    frontend-build)
      TOOLCHAIN='node'; IMAGE='node:24.19.0-bookworm-slim'; APP_DIR='apps/web'
      RUN='npm --prefix apps/web run build' ;;
    *) return 1 ;;
  esac
}
STEPS="backend-build frontend-lint frontend-build"
# Every app directory with its own node_modules, overlaid together when the
# lockfile sits at the repo root (npm workspaces).
NODE_APP_DIRS="apps/web"

# --- helpers -------------------------------------------------------------------
hash12() { if command -v sha256sum >/dev/null; then sha256sum | cut -c1-12; else shasum -a 256 | cut -c1-12; fi; }

# Git Bash rewrites POSIX-looking arguments to native programs; that is turned
# off so container paths stay POSIX, and docker gets C:/... for host paths.
host_path() { printf '%s\n' "$1"; }
case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*)
    export MSYS_NO_PATHCONV=1
    host_path() { cygpath -m "$1"; } ;;
esac

# take_lock <fd> <file> [waiting message] — exclusive lock held until exit. A
# kernel lock, released when its holder dies: no stale lock to clean up.
take_lock() {
  local fd="$1" file="$2" msg="${3:-}"
  mkdir -p "$(dirname "$file")"
  eval "exec $fd>>\"\$file\"" || return 1
  if command -v flock >/dev/null 2>&1; then
    flock -n "$fd" && return 0
    [[ -n "$msg" ]] && echo "$msg" >&2
    flock "$fd"
  else
    perl -MFcntl=:flock -e 'open(my $f, ">&=", $ARGV[0]) or exit 2; exit(flock($f, LOCK_EX | LOCK_NB) ? 0 : 1)' "$fd" && return 0
    [[ -n "$msg" ]] && echo "$msg" >&2
    perl -MFcntl=:flock -e 'open(my $f, ">&=", $ARGV[0]) or exit 2; exit(flock($f, LOCK_EX) ? 0 : 1)' "$fd"
  fi
}

# --- arguments -----------------------------------------------------------------
WT=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --worktree) WT="$2"; shift 2 ;;
    --list)     printf '%s\n' $STEPS; exit 0 ;;
    -h|--help)  sed -n '2,12p' "$0"; exit 0 ;;
    -*)         echo "docker-build.sh: unknown option '$1'" >&2; exit 2 ;;
    *)          break ;;
  esac
done
[[ $# -eq 1 ]] || { echo "docker-build.sh: expected exactly one step name ($STEPS)" >&2; exit 2; }
NAME="$1"
step_def "$NAME" || { echo "docker-build.sh: '$NAME' is not a Docker build step — refused (known: $STEPS)" >&2; exit 2; }
[[ -n "$WT" ]] || WT=$(git rev-parse --show-toplevel 2>/dev/null) || { echo "docker-build.sh: not in a git repo and no --worktree" >&2; exit 2; }
WT=$(cd "$WT" && pwd) || exit 2

if ! docker info >/dev/null 2>&1; then
  echo "CAUSE: DOCKER_UNAVAILABLE" >&2
  echo "HINT: start Docker Desktop (or the daemon), then rerun. Builds do not fall back to the host." >&2
  exit 125
fi

CID=""
trap '[[ -n "$CID" ]] && docker rm -f "$CID" >/dev/null 2>&1' EXIT
trap 'exit 130' INT TERM
take_lock 9 "$LOCK_FILE" "⏳ waiting for another Docker build to finish" || exit 125

# --- the toolchain image --------------------------------------------------------
# The pinned upstream image plus one layer that lets an arbitrary host uid run
# it. Tagged by a hash of its own Dockerfile, so editing it rebuilds.
DOCKERFILE=$(cat <<EOF
FROM $IMAGE
RUN chmod a+w /etc/passwd /etc/group \\
 && mkdir -p /home/kit /cache \\
 && chmod 1777 /home/kit /cache \\
 && printf '%s\\n' '#!/bin/sh' \\
    'uid=\$(id -u); gid=\$(id -g)' \\
    'grep -q "^[^:]*:[^:]*:\$gid:" /etc/group || echo "kit:x:\$gid:" >>/etc/group' \\
    'grep -q "^[^:]*:[^:]*:\$uid:" /etc/passwd || echo "kit:x:\$uid:\$gid:kit:/home/kit:/bin/sh" >>/etc/passwd' \\
    'exec "\$@"' >/usr/local/bin/kit-entrypoint \\
 && chmod 755 /usr/local/bin/kit-entrypoint
ENV HOME=/home/kit DOTNET_CLI_HOME=/home/kit DOTNET_NOLOGO=1 DOTNET_CLI_TELEMETRY_OPTOUT=1 \\
    DOTNET_SKIP_FIRST_TIME_EXPERIENCE=1 DOTNET_GENERATE_ASPNET_CERTIFICATE=false \\
    NUGET_PACKAGES=/cache/nuget NUGET_XMLDOC_MODE=skip npm_config_cache=/cache/npm \\
    npm_config_update_notifier=false
ENTRYPOINT ["/usr/local/bin/kit-entrypoint"]
EOF
)
TAG="react-shadcn-toolchain:$(printf '%s' "$DOCKERFILE" | hash12)"
if ! docker image inspect "$TAG" >/dev/null 2>&1; then
  echo "▶ building $TAG from $IMAGE (first use, or the toolchain changed)" >&2
  printf '%s\n' "$DOCKERFILE" | docker build -q -t "$TAG" - >&2 \
    || { echo "CAUSE: IMAGE_BUILD_FAILED" >&2; echo "HINT: could not pull $IMAGE or build on it — check the network and 'docker pull $IMAGE'." >&2; exit 125; }
fi

USER_ARG="$(id -u):$(id -g)"
# A new named volume is root-owned; containers run as the host user.
volume() {
  docker volume inspect "$1" >/dev/null 2>&1 && return 0
  docker volume create "$1" >/dev/null && docker run --rm -u 0 --entrypoint chown -v "$1:/v" "$TAG" "$USER_ARG" /v
}

ARGS=(
  --init -u "$USER_ARG"
  --memory "$MEMORY" --memory-swap "$MEMORY"
  -v "$(host_path "$WT"):$WT" -w "$WT"
)

# The repo's git data, read-only. A main checkout has .git inside the mount
# (overlay it); a linked worktree's .git points into the main checkout's .git.
[[ -d "$WT/.git" ]] && ARGS+=(-v "$(host_path "$WT/.git"):$WT/.git:ro")
GIT_COMMON=$(cd "$WT" && git rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)
[[ -n "$GIT_COMMON" ]] && GIT_COMMON=$(cd "$GIT_COMMON" && pwd)
[[ -n "$GIT_COMMON" && "$GIT_COMMON" != "$WT/.git" ]] && ARGS+=(-v "$(host_path "$GIT_COMMON"):$GIT_COMMON:ro")

case "$TOOLCHAIN" in
  dotnet)
    volume react-shadcn-nuget || exit 125
    ARGS+=(
      -v react-shadcn-nuget:/cache/nuget
      -e UseArtifactsOutput=true -e "ArtifactsPath=$WT/obj/docker"
      # Server GC sizes its heaps per core, and by default the GC stops at 75%
      # of the container limit, where a big compile spins in GC instead of
      # finishing. One node, no reuse: nothing outlives the container.
      -e DOTNET_gcServer=0 -e DOTNET_GCHeapHardLimitPercent=0x5F
      -e MSBUILDDISABLENODEREUSE=1
    ) ;;
  node)
    volume claude-kit-npm-cache || exit 125
    ARGS+=(
      -v claude-kit-npm-cache:/cache/npm
      # Builders start a worker per core and esbuild's Go heap grows unbounded;
      # these keep a frontend build inside the container limit. Raise them with
      # the memory on a bigger machine.
      -e "NODE_OPTIONS=--max-old-space-size=$NODE_HEAP_MB"
      -e "NG_BUILD_MAX_WORKERS=${DOCKER_BUILD_NG_WORKERS:-1}"
      -e "GOMEMLIMIT=${DOCKER_BUILD_GOMEMLIMIT:-1536MiB}"
    ) ;;
esac

run() {
  CID=$(docker create "${ARGS[@]}" "$@") || return 125
  docker start -a "$CID"
  local rc=$? oom
  oom=$(docker inspect -f '{{.State.OOMKilled}}' "$CID" 2>/dev/null)
  docker rm -f "$CID" >/dev/null 2>&1; CID=""
  if [[ "$oom" == "true" || $rc -eq 137 ]]; then
    echo "CAUSE: OOM" >&2
    echo "HINT: killed at the ${MEMORY} container limit. Raise DOCKER_BUILD_MEMORY (and the Docker VM, if it is smaller)." >&2
    return 125
  fi
  return $rc
}

# --- node_modules: one set of volumes per lockfile -----------------------------
# The app's own package-lock.json wins; otherwise the root's, which with npm
# workspaces installs into the root and every workspace's node_modules — all of
# them overlaid, so nothing Linux-native lands in the host's tree.
if [[ "$TOOLCHAIN" == node ]]; then
  if [[ -f "$WT/$APP_DIR/package-lock.json" ]]; then
    LOCK_DIR="$APP_DIR"; NM_DIRS="$APP_DIR"
  elif [[ -f "$WT/package-lock.json" ]]; then
    LOCK_DIR="."; NM_DIRS=". $NODE_APP_DIRS"
  else
    echo "docker-build.sh: no package-lock.json in $APP_DIR or the repo root — run npm install on the host first" >&2
    exit 2
  fi
  LOCK_HASH=$(hash12 <"$WT/$LOCK_DIR/package-lock.json")
  FIRST_VOL=""
  for d in $NM_DIRS; do
    vol="react-shadcn-nm-$LOCK_HASH-$(printf '%s' "$d" | hash12)"
    volume "$vol" || exit 125
    [[ -z "$FIRST_VOL" ]] && FIRST_VOL="$vol"
    if [[ "$d" == "." ]]; then ARGS+=(-v "$vol:$WT/node_modules"); else ARGS+=(-v "$vol:$WT/$d/node_modules"); fi
  done
  # Installed once per lockfile; the sentinel marks a complete install, so an
  # interrupted one is redone rather than trusted.
  if ! docker run --rm --entrypoint test -v "$FIRST_VOL:/nm" "$TAG" -f /nm/.kit-installed; then
    echo "▶ npm ci into Docker volumes (first use of this package-lock.json)" >&2
    if [[ "$LOCK_DIR" == "." ]]; then SENTINEL="$WT/node_modules/.kit-installed"; else SENTINEL="$WT/$LOCK_DIR/node_modules/.kit-installed"; fi
    run -w "$WT/$LOCK_DIR" "$TAG" sh -c "npm ci --no-audit --no-fund && touch '$SENTINEL'" >&2 || exit $?
  fi
fi

run "$TAG" bash -c "$RUN"
