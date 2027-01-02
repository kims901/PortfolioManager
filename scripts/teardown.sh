#!/usr/bin/env bash
# Manual teardown. Never run by a workflow. Deletes the frontend, backend and
# foundation stacks, the data stack and the API keys in Parameter Store
# (/<prefix>/secrets/*, written by the deploy). Tables and the memory bucket are RETAINED
# (they keep your users' data) unless you also pass --delete-data.
#
#   ./scripts/teardown.sh                # keep data
#   ./scripts/teardown.sh --delete-data  # also delete tables and memory (irreversible)
set -euo pipefail

PREFIX="${STACK_PREFIX:-portfolio-manager}"
SETTINGS="$(dirname "$0")/../config/settings.json"
REGION="${AWS_REGION:-$(sed -n 's/.*"AWS_REGION": *"\([^"]*\)".*/\1/p' "$SETTINGS" 2>/dev/null)}"
REGION="${REGION:-us-east-1}"
DELETE_DATA="false"
[[ "${1:-}" == "--delete-data" ]] && DELETE_DATA="true"

echo "This deletes the ${PREFIX} stacks in ${REGION} (account $(aws sts get-caller-identity --query Account --output text))."
[[ "$DELETE_DATA" == "true" ]] && echo "It ALSO deletes all user data and research memory. This cannot be undone."
read -r -p "Type the stack prefix (${PREFIX}) to continue: " answer
[[ "$answer" == "$PREFIX" ]] || { echo "Cancelled."; exit 1; }

output() { aws cloudformation describe-stacks --region "$REGION" --stack-name "$1" \
  --query "Stacks[0].Outputs[?OutputKey=='$2'].OutputValue" --output text 2>/dev/null || true; }
resource() { aws cloudformation describe-stack-resource --region "$REGION" --stack-name "$1" \
  --logical-resource-id "$2" --query StackResourceDetail.PhysicalResourceId --output text 2>/dev/null || true; }

delete_stack() {
  local name="$1"
  if aws cloudformation describe-stacks --region "$REGION" --stack-name "$name" >/dev/null 2>&1; then
    aws cloudformation update-termination-protection --region "$REGION" --stack-name "$name" --no-enable-termination-protection >/dev/null
    echo "Deleting ${name}..."
    aws cloudformation delete-stack --region "$REGION" --stack-name "$name"
    aws cloudformation wait stack-delete-complete --region "$REGION" --stack-name "$name"
  fi
}

empty_bucket() {
  local bucket="$1"
  [[ -z "$bucket" || "$bucket" == "None" ]] && return 0
  echo "Emptying s3://${bucket} (all versions)..."
  python3 - "$bucket" "$REGION" <<'PY'
import sys, boto3
b = boto3.resource("s3", region_name=sys.argv[2]).Bucket(sys.argv[1])
b.object_versions.delete()
PY
}

SITE_BUCKET="$(output "${PREFIX}-frontend" SiteBucketName)"
empty_bucket "$SITE_BUCKET"
delete_stack "${PREFIX}-frontend"

# Per-user schedules are created by the app, not CloudFormation: remove them first.
GROUP="$(output "${PREFIX}-backend" ScheduleGroupName)"
if [[ -n "$GROUP" && "$GROUP" != "None" ]]; then
  for s in $(aws scheduler list-schedules --region "$REGION" --group-name "$GROUP" --query 'Schedules[].Name' --output text); do
    aws scheduler delete-schedule --region "$REGION" --group-name "$GROUP" --name "$s"
  done
fi
delete_stack "${PREFIX}-backend"

# The API keys are written by the deploy, not CloudFormation: remove them too.
for p in $(aws ssm get-parameters-by-path --region "$REGION" --path "/${PREFIX}/secrets" --query 'Parameters[].Name' --output text); do
  aws ssm delete-parameter --region "$REGION" --name "$p" && echo "Deleted parameter $p"
done

if [[ "$DELETE_DATA" == "true" ]]; then
  MEMORY="$(output "${PREFIX}-data" MemoryBucketName)"
  TABLES=()
  for t in Accounts Trades History Strategies Runs Logs Traces Limits; do TABLES+=("$(output "${PREFIX}-data" "${t}TableName")"); done
fi
delete_stack "${PREFIX}-data"
if [[ "$DELETE_DATA" == "true" ]]; then
  for t in "${TABLES[@]}"; do
    [[ -z "$t" || "$t" == "None" ]] && continue
    aws dynamodb update-table --region "$REGION" --table-name "$t" --no-deletion-protection-enabled >/dev/null
    aws dynamodb delete-table --region "$REGION" --table-name "$t" >/dev/null && echo "Deleted table $t"
  done
  empty_bucket "$MEMORY"
  [[ -n "${MEMORY:-}" && "$MEMORY" != "None" ]] && aws s3api delete-bucket --region "$REGION" --bucket "$MEMORY"
else
  echo "Kept the DynamoDB tables and the memory bucket (retained resources)."
fi

ARTIFACTS="$(output "${PREFIX}-foundation" ArtifactBucketName)"
empty_bucket "$ARTIFACTS"
delete_stack "${PREFIX}-foundation"
echo "Done."
