#!/usr/bin/env bash
# Run every check CI runs (except the secret scan, which needs Docker).
set -euo pipefail
cd "$(dirname "$0")/.."
uv sync --frozen
uv run ruff check backend scripts
uv run ruff format --check backend scripts
uv run mypy
uv run pytest -q
uv run cfn-lint infra/*.yaml
uv run actionlint
(cd frontend && npm ci --no-audit --no-fund && npm run lint && npm run typecheck && npm test && VITE_CLERK_PUBLISHABLE_KEY=pk_test_x npm run build)
echo "All checks passed."
