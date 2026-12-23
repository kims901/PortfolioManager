# syntax=docker/dockerfile:1
# Image for the planner, researcher and trader Lambdas (the handler is chosen by
# each function's ImageConfig.Command in infra/backend.yaml).
# Every MCP server is installed here at a pinned version; nothing is downloaded at runtime.
ARG LAMBDA_BASE=public.ecr.aws/lambda/python:3.13
ARG NODE_IMAGE=node:22.24.0-bookworm-slim

FROM ${NODE_IMAGE} AS node
WORKDIR /opt/mcp
COPY backend/mcp_servers/node/package.json backend/mcp_servers/node/package-lock.json ./
RUN npm ci --omit=dev --no-audit --no-fund && npm cache clean --force

FROM ${LAMBDA_BASE}
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    NODE_BIN=/usr/local/bin/node \
    MCP_NODE_MODULES=/opt/mcp/node_modules \
    MCP_MASSIVE_BIN=/opt/mcp-massive/bin/mcp_massive

COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /opt/mcp/node_modules /opt/mcp/node_modules

# Massive's MCP server, pinned to the commit of tag v0.10.0, in its own virtual
# environment so its dependencies never clash with the app's. It is written for
# MCP SDK 1.x (the reference ran it with "mcp<2"), so that version is pinned too.
ARG MCP_MASSIVE_URL=https://github.com/massive-com/mcp_massive/archive/c58ec7e4df7482c53fc4adeb2de0e979f77f3a23.tar.gz
RUN python -m venv /opt/mcp-massive \
    && /opt/mcp-massive/bin/pip install --no-cache-dir "mcp_massive @ ${MCP_MASSIVE_URL}" "mcp==1.30.0" \
    && test -x /opt/mcp-massive/bin/mcp_massive

# App dependencies from the lockfile, with hashes checked by pip.
COPY pyproject.toml uv.lock /tmp/build/
RUN pip install --no-cache-dir uv==0.11.32 \
    && uv export --project /tmp/build --frozen --no-dev --no-emit-project -o /tmp/build/requirements.txt \
    && pip install --no-cache-dir --require-hashes -r /tmp/build/requirements.txt \
    && pip uninstall -y uv && rm -rf /tmp/build

COPY backend/ ${LAMBDA_TASK_ROOT}/backend/
CMD ["backend.agents.planner.handler"]
