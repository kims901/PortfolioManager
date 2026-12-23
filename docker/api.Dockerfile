# syntax=docker/dockerfile:1
# Image for the api and cleanup Lambdas (no Node or MCP servers needed).
ARG LAMBDA_BASE=public.ecr.aws/lambda/python:3.13
FROM ${LAMBDA_BASE}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

COPY pyproject.toml uv.lock /tmp/build/
RUN pip install --no-cache-dir uv==0.11.32 \
    && uv export --project /tmp/build --frozen --no-dev --no-emit-project -o /tmp/build/requirements.txt \
    && pip install --no-cache-dir --require-hashes -r /tmp/build/requirements.txt \
    && pip uninstall -y uv && rm -rf /tmp/build

COPY backend/ ${LAMBDA_TASK_ROOT}/backend/
CMD ["backend.api.handler.handler"]
