# 2. AWS profile and Bedrock models

Locally, the app signs every Bedrock call with a named AWS profile from `~/.aws`
(`backend/shared/bedrock.py:67`). It never uses `AWS_ACCESS_KEY_ID` from your shell, because the
local server sets fake keys for its in-memory DynamoDB and S3. A profile costs nothing; you
only pay for the Bedrock calls a run makes.

## Create the profile

1. **Make an IAM user for local runs.** In the AWS console, open IAM, then Users, then Create
   user, for example `pm-local`, with no console access.
2. **Give it only Bedrock calls.** Add an inline policy with this JSON, putting your 12-digit
   account ID in place of `ACCOUNT_ID`. It is the same list of models the agent Lambdas may call
   (the `BedrockModels` statement in `infra/backend.yaml`).

   ```json
   {
     "Version": "2012-10-17",
     "Statement": [
       {
         "Sid": "BedrockModels",
         "Effect": "Allow",
         "Action": "bedrock:InvokeModel",
         "Resource": [
           "arn:aws:bedrock:us-east-1:ACCOUNT_ID:inference-profile/us.amazon.nova-*",
           "arn:aws:bedrock:us-east-1:ACCOUNT_ID:inference-profile/us.openai.gpt-*",
           "arn:aws:bedrock:*::foundation-model/amazon.nova-*",
           "arn:aws:bedrock:*::foundation-model/openai.gpt-*",
           "arn:aws:bedrock:us-east-1::foundation-model/deepseek.*"
         ]
       }
     ]
   }
   ```

3. **Create an access key** for the user (Security credentials, Create access key, "Command
   Line Interface").
4. **Save it as a profile on your Mac.** The key goes into `~/.aws/credentials`, never into
   `.env` or git.

   ```bash
   aws configure --profile pm-local     # access key, secret key, region us-east-1, output json
   ```

   If you sign in to AWS with IAM Identity Center instead, use `aws configure sso` and then
   `aws sso login --profile <name>` before each session.
5. **Point the app at it** in `.env`:

   ```bash
   BEDROCK_AWS_PROFILE=pm-local
   BEDROCK_REGION=us-east-1
   ```

   With `BEDROCK_AWS_PROFILE` empty, the app uses the profile named `default`.

## Turn the models on

Bedrock turns a model on for the account the first time someone with admin rights uses it.

1. In the AWS console, open Amazon Bedrock in **us-east-1**, then the model catalog.
2. Open a model's card and test it in the playground (Workbench). Send a short prompt like `hi`.
3. For the OpenAI GPT models (GPT-6 Luna, GPT-5.6 Luna, GPT-5.5), the first prompt may show
   the model's terms. Accepting them is an AWS Marketplace subscription. Wait a minute or two,
   then send a prompt again; a normal reply means the model is on.
4. Search for `gpt-oss` and send one prompt each to **gpt-oss-120b** and **gpt-oss-20b**.

**On an AWS free-plan account the GPT models don't work.** The free plan doesn't allow AWS
Marketplace subscriptions, which the GPT models need. Either upgrade to the paid plan in
Billing and Cost Management (free credits carry over), or use gpt-oss-120b or gpt-oss-20b,
which need no subscription and answered on this account.

## Check the profile from the terminal

This makes the same kind of call the app makes, with the same profile:

```bash
aws bedrock-runtime converse --profile pm-local --region us-east-1 \
  --model-id openai.gpt-oss-120b-1:0 \
  --messages '[{"role":"user","content":[{"text":"hi"}]}]'
```

A JSON answer with `"stopReason"` means local runs can call that model. `AccessDeniedException`
means the policy above is missing or names the wrong account.

## Pick the models for a local run

The Planner, Researcher and Trader use the models picked on the app's **Settings** page, one
for each agent. Until you pick, they use the app's default model (`DEFAULT_MODEL` and
`PLANNER_MODEL` in `backend/shared/config.py`). That default is GPT-6 Luna on `main` today; a
separate pull request switches it to gpt-oss-120b. On a free-plan account, pick
**OpenAI gpt-oss-120b** for all three in Settings before you press Run now.

The local server keeps its data in memory, so after each restart sign in again and pick the
models again.

| Model in Settings | Bedrock ID | Works on a free-plan account |
| --- | --- | --- |
| OpenAI gpt-oss-120b | `openai.gpt-oss-120b-1:0` | Yes |
| OpenAI gpt-oss-20b | `openai.gpt-oss-20b-1:0` | Yes |
| OpenAI GPT-6 Luna | `us.openai.gpt-6-luna` | No: needs the Marketplace subscription |
| OpenAI GPT-5.6 Luna | `us.openai.gpt-5.6-luna` | No: needs the Marketplace subscription |

A run that fails with `error_type` `model_auth` means the profile or the subscription is the
problem; the terminal shows the Bedrock error.

Next: [3. Run and debug](3_RUN_AND_DEBUG.md)
