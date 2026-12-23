"""Create or update the Clerk JWT template whose audience API Gateway checks, and print the issuer.

Reads CLERK_SECRET_KEY and CLERK_PUBLISHABLE_KEY from the environment. Prints nothing secret.

    uv run python scripts/configure_clerk.py --template portfolio-manager --audience portfolio-manager-api
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.shared.auth import issuer_from_publishable_key  # noqa: E402
from backend.shared.clerk import ClerkClient  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--template", required=True)
    parser.add_argument("--audience", required=True)
    parser.add_argument("--github-output", default=os.environ.get("GITHUB_OUTPUT", ""))
    args = parser.parse_args()

    issuer = issuer_from_publishable_key(os.environ["CLERK_PUBLISHABLE_KEY"])
    action = ClerkClient(secret_key=os.environ["CLERK_SECRET_KEY"]).upsert_jwt_template(args.template, args.audience)
    print(f"Clerk JWT template '{args.template}' {action}; issuer {issuer}")
    if args.github_output:
        with open(args.github_output, "a") as f:
            f.write(f"issuer={issuer}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
