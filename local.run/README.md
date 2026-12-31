# Running and debugging Run now on your Mac

These steps run a whole Run now on your Mac, in one VS Code debugger. DynamoDB, S3 and the
scheduler run in an in-memory mock, so Amazon Bedrock is the only real AWS service a run uses.

Do them in this order:

1. [Set up the project](1_SETUP.md): tools, `.env`, `frontend/.env.local` and Clerk.
2. [AWS profile and Bedrock models](2_AWS_PROFILE_AND_BEDROCK.md): the profile that signs model
   calls, turning models on, and which models work on a free-plan account.
3. [Run and debug](3_RUN_AND_DEBUG.md): start the app, click Run now, breakpoints, logs and
   running one step alone.

Checked against `main` at 84e4b79 (Dec 31, 2026). The full guide, with the call flow and AWS
debugging, is [docs/RUN_NOW_DEBUG_GUIDE.md](../docs/RUN_NOW_DEBUG_GUIDE.md).
