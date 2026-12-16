---
name: docker-env
description: How React Shadcn's builds run in Docker — verify.sh runs every build and lint step through .claude/scripts/docker-build.sh in a memory-limited container, one at a time machine-wide, so parallel /deliver and /verify-change runs stop pushing the host into swap, while tests stay on the host. Covers what the wrapper mounts, where build output lands, the memory settings, the lock, and what each Docker CAUSE means. Use when the user says "/docker-env", "docker build", "why is the build waiting", "CAUSE: DOCKER_UNAVAILABLE", "CAUSE: OOM", "CAUSE: IMAGE_BUILD_FAILED", or a build was OOM-killed.
---

# /docker-env — builds run in Docker

Build and lint steps never run on the host. `verify.sh` hands each of them, **by
step name**, to `.claude/scripts/docker-build.sh`. Tests run on the host exactly as
before.

| Step | Toolchain image |
|---|---|
| `backend-build` | `mcr.microsoft.com/dotnet/sdk:10.0.301-noble` |
| `frontend-lint` | `node:24.19.0-bookworm-slim` |
| `frontend-build` | `node:24.19.0-bookworm-slim` |

`.claude/scripts/docker-build.sh --list` prints the same list. Anything not on it is
refused: the container has the repo mounted read-write, so it only ever runs a
command a fragment declared, never one an agent composed.

## Why

Parallel `/deliver`, `/pr-watch` and `/verify-change` runs each build the whole app. Two
of those at once on a laptop is how a machine ends up in swap, and a swapping
machine makes every run slower, not just the extra one. In a container with
`--memory`, a build can take at most its limit, never the host's RAM, and the lock
lets only one build container run at a time, across every project and worktree on
the machine.

## How it works

| Piece | What | Why |
|---|---|---|
| Image | the pinned toolchain image above, plus one thin layer | the layer registers your uid, so build output in the repo is owned by you and .NET's named mutexes work. Built on first use; its tag is a hash of its Dockerfile |
| Repo mount | the repo at its own absolute path; `.git` read-only on top | compiler errors name files you can open, and nothing in the container can rewrite history |
| `node_modules` | Docker volumes `react-shadcn-nm-<lockfile hash>-…`, `npm ci` on first use | the host's has native binaries for macOS/Windows (esbuild, SWC, lightningcss) that do not run in Linux. Your host `node_modules` is never touched |
| .NET build output | `obj/docker/` (MSBuild artifacts layout) | never each project's `bin/` and `obj/`: your IDE restores into those with host paths and the two would keep invalidating each other. the host test step runs the test DLLs built here (`dotnet test obj/docker/bin/<Project>/debug/<Project>.dll`), with no second build |
| NuGet cache | volume `react-shadcn-nuget` | restores are not repeated per run |
| npm cache | volume `claude-kit-npm-cache` | shared by every project on the machine |

| `--memory` | `DOCKER_BUILD_MEMORY`, default `6g` | a build can never take the whole host |
| Lock | one build container at a time, machine-wide | a waiting build prints `⏳ waiting for another Docker build to finish` and then runs |

## Settings (environment variables)

| Variable | Default | Effect |
|---|---|---|
| `DOCKER_BUILD_MEMORY` | `6g` | container memory limit, swap included. Keep it below the Docker VM's memory |
| `DOCKER_BUILD_NODE_HEAP_MB` | `4096` | Node's heap inside the container |
| `DOCKER_BUILD_NG_WORKERS` / `DOCKER_BUILD_GOMEMLIMIT` | `1` / `1536MiB` | frontend build workers and esbuild's Go memory. Raise both together with the memory on a bigger machine |
| `DOCKER_BUILD_HOME` | `~/.cache/claude-kit-docker` | where the machine-wide lock lives |

## Causes

Each one stops the run as a `CAUSE:` in the verdict, and none of them is a code
problem. **Never** "fix" one by changing code or by running the build on the host.

| Cause | Do |
|---|---|
| `CAUSE: DOCKER_UNAVAILABLE` | start Docker Desktop (or the daemon), then rerun |
| `CAUSE: OOM` | the build hit `DOCKER_BUILD_MEMORY`. Raise it, and the Docker VM if needed (Docker Desktop → Settings → Resources) |
| `CAUSE: IMAGE_BUILD_FAILED` | the image could not be pulled or built, usually no network on first use. `docker pull` the image named in the error, then rerun |

## Turning it off

It is a project option, not a stack choice: set `"docker_builds": false` in
`.claude-kit/answers.json` and regenerate the setup. `verify.sh` then runs every
step on the host again, and this skill and `docker-build.sh` are no longer
generated.

## Cleanup

.NET build output lives in each worktree's `obj/docker/`, so it goes with the
worktree. The volumes and images are shared; to drop them:

```bash
docker volume rm $(docker volume ls -q --filter name=react-shadcn-nm-)
docker volume rm react-shadcn-nuget

docker image rm $(docker image ls -q react-shadcn-toolchain)
```
