# Docker guide

Written Dec 23, 2026, and checked Dec 24, 2026, against `main` after PR #11. The Dockerfiles haven’t changed since the guide was written; the notes on ECR, Bedrock and running the agents image are updated.

## How to read this guide

The `docker/` folder holds two Dockerfiles, one for each container image the backend runs as in AWS Lambda. Both start from AWS’s Lambda Python 3.13 base image and install the exact Python versions in `uv.lock`:

- **`api.Dockerfile`** (14 lines): a lean image for the API and the daily cleanup job.
- **`agents.Dockerfile`** (39 lines): a bigger image for the planner, researcher and trader, which also carries Node, the pinned Node MCP servers and Massive’s MCP server, because the agents start those as child processes.

You never build or push these by hand: every deploy builds them, pushes them to ECR and points the Lambdas at them. This guide covers `main` line by line, then `.dockerignore`, how the deploy uses the images, how to try one on your Mac, and what to watch when you change them. The [Backend code guide](BACKEND_CODE_GUIDE.md) explains the code inside them, and the [AWS infrastructure and deploy guide](AWS_DEPLOY_GUIDE.md) explains the stacks they run in.

```mermaid
flowchart TB
  subgraph API["api.Dockerfile"]
    A1["Lambda Python 3.13 base"] --> A2["Locked Python deps (uv.lock, hashes checked)"]
    A2 --> A3["backend/ code"]
    A3 --> A4["api image: no Node, no MCP servers"]
    A4 --> A5["api and cleanup Lambdas"]
  end
  subgraph NODE["agents.Dockerfile, stage 1"]
    N1["Node 22 slim: npm ci for Tavily and memory MCP servers"]
  end
  subgraph AG["agents.Dockerfile, stage 2"]
    B1["Lambda Python 3.13 base"] --> B2["Node binary and Node servers"]
    B2 --> B3["Massive MCP server in its own venv"]
    B3 --> B4["Locked Python deps"]
    B4 --> B5["backend/ code"]
    B5 --> B6["agents image: one image, three handlers"]
    B6 --> B7["planner, researcher, trader Lambdas"]
  end
  N1 -- "copied in" --> B2
```

Each group reads top to bottom as the layers of one image. The only link between the two Dockerfiles’ stages is the Node stage (stage 1), whose installed packages are copied into the agents image; nothing from it ships otherwise.

## 1. `docker/api.Dockerfile`

The image for the **api** and **cleanup** Lambdas, 14 lines. Neither function runs an agent, so this image has no Node and no MCP servers, which keeps it small and quick to start.

```dockerfile
# syntax=docker/dockerfile:1
ARG LAMBDA_BASE=public.ecr.aws/lambda/python:3.13
FROM ${LAMBDA_BASE}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
```

- **`# syntax=docker/dockerfile:1`** asks for the current Dockerfile syntax, so BuildKit features behave the same on every machine.
- **`FROM public.ecr.aws/lambda/python:3.13`**: AWS’s official Lambda base image for Python 3.13. It already contains the Lambda runtime client, which receives each invocation and calls your handler, plus the runtime interface emulator for local testing. It’s an `ARG`, so you could point it at a mirror without editing the file.
- **`PYTHONDONTWRITEBYTECODE=1`** stops Python writing `.pyc` files (the image’s file system is read-only at run time anyway), and **`PYTHONUNBUFFERED=1`** sends prints and logs straight to CloudWatch instead of holding them in a buffer.

```dockerfile
COPY pyproject.toml uv.lock /tmp/build/
RUN pip install --no-cache-dir uv==0.11.32 \
    && uv export --project /tmp/build --frozen --no-dev --no-emit-project -o /tmp/build/requirements.txt \
    && pip install --no-cache-dir --require-hashes -r /tmp/build/requirements.txt \
    && pip uninstall -y uv && rm -rf /tmp/build
```

This installs exactly the versions in `uv.lock`, the same ones you ran locally, and nothing else:

1. Installs a pinned `uv`.
2. `uv export --frozen` turns the lockfile into a `requirements.txt` with a hash for every package; `--frozen` uses `uv.lock` exactly as committed, without trying to update it, and `--no-dev` leaves out pytest, moto, ruff and the other dev tools.
3. `pip install --require-hashes` refuses any package whose download doesn’t match its hash, which protects against a tampered or swapped package.
4. Removes `uv` and the temp folder, all in one `RUN`, so none of it stays in a layer.

Copying only `pyproject.toml` and `uv.lock` before this step matters for speed: Docker caches the layer, so a code change doesn’t reinstall dependencies; only a lockfile change does.

```dockerfile
COPY backend/ ${LAMBDA_TASK_ROOT}/backend/
CMD ["backend.api.handler.handler"]
```

- Copies the backend package into `LAMBDA_TASK_ROOT` (`/var/task`), the folder Lambda runs code from and the one on Python’s path, so `import backend...` works.
- **`CMD`** names the handler as `module.function`: `backend/api/handler.py`, function `handler` (the Mangum wrapper around FastAPI). The cleanup function uses this same image and overrides the command with `backend.cleanup.handler.handler` in `infra/backend.yaml`.

## 2. `docker/agents.Dockerfile`

The one image the **planner**, **researcher** and **trader** Lambdas share, 39 lines. The agents start MCP servers as child processes, some in Python and some in Node, so this image carries Node, two Node servers and Massive’s server as well as the app. It’s a multi-stage build: a throwaway Node stage installs the Node packages, and only the results are copied into the final image.

### Stage 1: the Node MCP servers

```dockerfile
ARG LAMBDA_BASE=public.ecr.aws/lambda/python:3.13
ARG NODE_IMAGE=node:22.24.0-bookworm-slim

FROM ${NODE_IMAGE} AS node
WORKDIR /opt/mcp
COPY backend/mcp_servers/node/package.json backend/mcp_servers/node/package-lock.json ./
RUN npm ci --omit=dev --no-audit --no-fund && npm cache clean --force
```

- Starts from a pinned slim Node 22 image and names the stage `node`.
- Copies only the `package.json` and `package-lock.json` from `backend/mcp_servers/node/` and runs `npm ci`, which installs exactly the lockfile’s versions of `tavily-mcp` (web search) and `mcp-memory-libsql` (the researcher’s memory), with the patched MCP SDK override. `--omit=dev` skips dev packages, and the npm cache is cleared.
- Nothing else from this stage ends up in the final image.

### Stage 2: the Lambda image

```dockerfile
FROM ${LAMBDA_BASE}
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    NODE_BIN=/usr/local/bin/node \
    MCP_NODE_MODULES=/opt/mcp/node_modules \
    MCP_MASSIVE_BIN=/opt/mcp-massive/bin/mcp_massive

COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /opt/mcp/node_modules /opt/mcp/node_modules
```

- The same Lambda Python base as the API image.
- Three extra environment variables tell `backend/agents/mcp_config.py` where things are: the Node binary, the Node servers’ `node_modules`, and Massive’s server. Locally those default to paths inside the repo, which is why the same code works on your Mac and in Lambda.
- Copies just the `node` binary and the installed `node_modules` out of stage 1, instead of a whole Node installation.

```dockerfile
ARG MCP_MASSIVE_URL=https://github.com/massive-com/mcp_massive/archive/c58ec7e4df7482c53fc4adeb2de0e979f77f3a23.tar.gz
RUN python -m venv /opt/mcp-massive \
    && /opt/mcp-massive/bin/pip install --no-cache-dir "mcp_massive @ ${MCP_MASSIVE_URL}" "mcp==1.30.0" \
    && test -x /opt/mcp-massive/bin/mcp_massive
```

- Installs Massive’s MCP server, pinned to the exact commit of its v0.10.0 tag, into its own virtual environment at `/opt/mcp-massive`. It needs MCP SDK 1.x while the app uses 2.x, so the two can’t share one environment; the separate venv keeps them apart.
- `test -x` fails the build if the `mcp_massive` command wasn’t installed, instead of failing later inside a trade run.
- It’s installed even if you never set `MASSIVE_API_KEY`; the trader only starts it when the key exists.

```dockerfile
COPY pyproject.toml uv.lock /tmp/build/
RUN pip install --no-cache-dir uv==0.11.32 \
    && uv export ... && pip install --no-cache-dir --require-hashes ... \
    && pip uninstall -y uv && rm -rf /tmp/build

COPY backend/ ${LAMBDA_TASK_ROOT}/backend/
CMD ["backend.agents.planner.handler"]
```

- The app’s dependencies, installed exactly as in the API image (section 1).
- Copies the backend into `/var/task`. The Python MCP servers (accounts, market, push, fetch) are part of `backend/`, so they come along here and run with the image’s own Python.
- **`CMD`** defaults to the planner. In `infra/backend.yaml`, the researcher and trader functions set their own command (`backend.agents.researcher.handler`, `backend.agents.trader.handler`), so one image serves three functions.

## 3. `.dockerignore`

Both images are built with the repository root as the build context (`context: .` in the workflow), and this file at the root decides what Docker may see. Anything listed here can’t be copied into an image, even by mistake, and it also makes the upload to the builder smaller.

| Excluded | Why |
| --- | --- |
| `.env`, `.env.*` | Your local keys must never end up in an image |
| `**/node_modules` | Installed fresh inside the build; a local copy may be for macOS, not Linux |
| `.venv`, `**/__pycache__`, `**/*.pyc`, `*.db` | Local Python environments, caches and SQLite files |
| `frontend`, `infra`, `docs`, `scripts`, `.github`, `.git` | Not needed by any Lambda |
| `backend/tests` | Tests run in CI, not in Lambda |
| `reference` | An old reference copy, if present locally |

The line `!backend/mcp_servers/node/package.json` re-includes a file, but it isn’t excluded by any rule above it, so it has no effect today; the Node lockfile next to it is included the same way.

## 4. How the deploy builds and uses the images

You don’t build or push these yourself. On every deploy, `.github/workflows/_deploy.yml` does this:

1. **Reads the architecture** from the `LambdaArchitecture` default in `infra/backend.yaml` (`x86_64`, or `arm64`). The images and the Lambdas must match.
2. **Checks ECR first**: if an image tagged with this commit’s SHA already exists (a re-run or a rollback), it reuses it and skips the build.
3. **Builds** each Dockerfile with Docker Buildx for `linux/amd64` (or `linux/arm64`, using QEMU emulation on GitHub’s x86 runner, which is much slower), without provenance or SBOM attachments, which Lambda doesn’t accept well.
4. **Pushes** to the two ECR repositories from the foundation stack, tagged with the full commit SHA. The repositories have immutable tags, so a tag can never point at a different image later, scan each image on push, and keep only the newest 5.
5. **Passes the digests** (`repository@sha256:...`), not the tags, to the backend stack as `ApiImageUri` and `AgentsImageUri`. CloudFormation then updates the Lambdas only when an image’s content actually changed.

In `infra/backend.yaml`, five functions use the two images (`PackageType: Image`):

| Function | Image | Command | Memory | `/tmp` space |
| --- | --- | --- | --- | --- |
| api | api | `backend.api.handler.handler` (the default) | 1 GB | 512 MB |
| cleanup | api | `backend.cleanup.handler.handler` | 512 MB | 512 MB |
| planner | agents | `backend.agents.planner.handler` (the default) | 1 GB | 512 MB |
| researcher | agents | `backend.agents.researcher.handler` | 2 GB | 1 GB |
| trader | agents | `backend.agents.trader.handler` | 2 GB | 1 GB |

The researcher and trader get more memory and `/tmp` space because they run several MCP server processes and the researcher downloads the user’s memory file to `/tmp`.

Neither image holds a model API key. The agents image calls Amazon Bedrock with `boto3`, which is already in the locked dependencies, and in Lambda it signs those calls with the function’s IAM role. That’s why moving the models to Bedrock needed no Dockerfile change.

## 5. Building and trying an image on your Mac

For everyday work you don't need Docker: `uv run python -m backend.local_server` runs the same code directly. Building an image locally is useful when you change a Dockerfile, a dependency or the Node servers and want to catch a failed build before pushing to `main`. You need Docker Desktop running.

Build from the repository root (the context must be `.` so `.dockerignore` applies), for the same platform as the Lambdas:

```bash
docker build --platform linux/amd64 -f docker/api.Dockerfile -t pm-api .
docker build --platform linux/amd64 -f docker/agents.Dockerfile -t pm-agents .
```

On an Apple Silicon Mac, `--platform linux/amd64` builds under emulation, so it's slower, but it matches the default `x86_64` Lambdas; without it you'd get an arm64 image that won't run there.

The Lambda base image includes AWS's runtime interface emulator, so you can run the API image and send it one request the way API Gateway would:

```bash
docker run --rm -p 9000:8080 pm-api

# in a second terminal
curl -s http://localhost:9000/2015-03-31/functions/function/invocations -d '{"version":"2.0","routeKey":"GET /api/health","rawPath":"/api/health","rawQueryString":"","headers":{},"requestContext":{"http":{"method":"GET","path":"/api/health","sourceIp":"127.0.0.1"},"stage":"$default"},"isBase64Encoded":false}'
```

The answer should have `"statusCode": 200` and a body of `{"status":"ok"}`. Other routes need a real Clerk token and AWS tables, so for anything beyond a health check, the local server is the better tool. To try another handler from the same image, pass it after the image name, for example `docker run --rm -p 9000:8080 pm-agents backend.agents.trader.handler`. An agent handler started this way can’t do a real run: it would need AWS credentials for Bedrock and the tables, which the container doesn’t have. Use the local server for that.

## 6. Things to know before you change a Dockerfile

- **Adding a Python package**: add it to `pyproject.toml` and run `uv lock`. Both images install from `uv.lock`, so they pick it up on the next deploy with no Dockerfile change.
- **Updating the Node MCP servers**: change the versions in `backend/mcp_servers/node/package.json`, run `npm install` there to update `package-lock.json`, and commit both. CI runs `npm audit` on them.
- **Updating Massive’s server**: change the commit in `MCP_MASSIVE_URL`, and check whether it still needs MCP SDK 1.x.
- **The Python base image isn’t pinned**: `public.ecr.aws/lambda/python:3.13` moves as AWS ships patches, so each build gets the newest 3.13 base. That brings security fixes, but two builds of the same commit can differ. Pin it by digest (`...python:3.13@sha256:...`) if you want builds to be exactly repeatable. The Node image is pinned to an exact version.
- **Architecture must match**: the deploy builds for whatever `LambdaArchitecture` says. Switching to `arm64` makes Lambda cheaper per second, but the GitHub build runs under emulation and takes noticeably longer.
- **Only `/tmp` is writable at run time**: everything copied into the image is read-only in Lambda. That’s why the memory store and the MCP servers write only under `/tmp`, sized per function in `infra/backend.yaml`.
- **Rollbacks and old images**: ECR keeps only the newest 5 images per repository, to keep storage costs down. Rolling back to an older commit still works; the deploy just rebuilds that commit’s images because its tag no longer exists.
- **A stray file in the build context**: a 2 MB `shellcheck_py-...whl` is committed at the repository root (it arrived with PR #1). Nothing references it, so it never ends up in an image, but it’s sent to the builder on every build; you could delete it or add it to `.dockerignore`.
