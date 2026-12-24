"""Deployment helper used by the GitHub Actions workflows. All AWS changes go through CloudFormation,
except the API keys, which `put-secrets` writes to Parameter Store (CloudFormation cannot create
SecureString parameters).

Subcommands:
  config                      print settings from config/settings.json as KEY=VALUE lines (for $GITHUB_ENV)
  architecture                print the Lambda architecture set in infra/backend.yaml
  oidc-provider               print the ARN of an existing GitHub OIDC provider, or nothing
  stack NAME TEMPLATE [...]   create or update one stack through a change set
  outputs NAME                print a stack's outputs as JSON
  put-secrets --path P NAME.. write each NAME from the environment to P/NAME as a SecureString
                              parameter, or delete P/NAME when the value is empty

Secret parameter values are read from environment variables (never from the command
line) and are never printed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import boto3
from botocore.exceptions import ClientError

ROOT = Path(__file__).resolve().parents[1]
PROTECTED_TYPES = {"AWS::DynamoDB::Table", "AWS::S3::Bucket"}
# Buckets that may be replaced without harm (they hold re-uploadable build output).
REPLACEABLE_LOGICAL_IDS = {"SiteBucket", "ArtifactBucket"}
CONFIRMATION = "I understand data will be replaced"
FAILED_FIRST_CREATE = {"ROLLBACK_COMPLETE", "ROLLBACK_FAILED", "CREATE_FAILED", "DELETE_FAILED"}
IN_PROGRESS_SUFFIX = "_IN_PROGRESS"


def log(msg: str) -> None:
    print(msg, flush=True)


def cfn() -> Any:
    return boto3.client("cloudformation")


def stack_status(name: str) -> str | None:
    try:
        return cfn().describe_stacks(StackName=name)["Stacks"][0]["StackStatus"]
    except ClientError as e:
        if "does not exist" in str(e):
            return None
        raise


def wait_stable(name: str, timeout: int = 3600) -> str | None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        status = stack_status(name)
        if status is None or not status.endswith(IN_PROGRESS_SUFFIX):
            return status
        time.sleep(10)
    raise TimeoutError(f"{name} did not settle")


def stack_ever_succeeded(name: str) -> bool:
    paginator = cfn().get_paginator("describe_stack_events")
    for page in paginator.paginate(StackName=name):
        for ev in page["StackEvents"]:
            if ev["LogicalResourceId"] == name and ev["ResourceStatus"] in ("CREATE_COMPLETE", "UPDATE_COMPLETE"):
                return True
    return False


def print_failures(name: str, since: float) -> None:
    log(f"::group::Failed resources in {name}")
    paginator = cfn().get_paginator("describe_stack_events")
    for page in paginator.paginate(StackName=name):
        for ev in page["StackEvents"]:
            if ev["Timestamp"].timestamp() < since:
                log("::endgroup::")
                return
            if ev["ResourceStatus"].endswith("FAILED"):
                reason = ev.get("ResourceStatusReason", "")
                log(f"::error title={name}::{ev['LogicalResourceId']} ({ev['ResourceType']}): {reason}")
    log("::endgroup::")


def parse_params(pairs: list[str], secret_pairs: list[str]) -> list[dict[str, str]]:
    params = []
    for p in pairs:
        key, _, value = p.partition("=")
        params.append({"ParameterKey": key, "ParameterValue": value})
    for p in secret_pairs:
        key, _, env_name = p.partition("=")
        params.append({"ParameterKey": key, "ParameterValue": os.environ.get(env_name, "")})
    return params


def template_args(template: Path, bucket: str | None, key_prefix: str) -> dict[str, str]:
    body = template.read_text()
    if len(body.encode()) <= 51_200 or not bucket:
        return {"TemplateBody": body}
    key = f"{key_prefix}/{template.name}"
    boto3.client("s3").put_object(Bucket=bucket, Key=key, Body=body.encode())
    region = boto3.session.Session().region_name
    return {"TemplateURL": f"https://{bucket}.s3.{region}.amazonaws.com/{key}"}


def deploy_stack(args: argparse.Namespace) -> int:
    name: str = args.name
    started = time.time()
    status = wait_stable(name)

    if status in FAILED_FIRST_CREATE:
        if stack_ever_succeeded(name):
            log(f"::error::{name} is in {status} but has worked before. Not deleting it; fix it by hand.")
            return 1
        log(f"{name} failed on its very first creation ({status}); deleting it and creating it again.")
        cfn().delete_stack(StackName=name, **({"RoleARN": args.role_arn} if args.role_arn else {}))
        cfn().get_waiter("stack_delete_complete").wait(StackName=name, WaiterConfig={"Delay": 10, "MaxAttempts": 360})
        status = None
    elif status == "UPDATE_ROLLBACK_FAILED":
        log(f"::error::{name} is in UPDATE_ROLLBACK_FAILED. Continue the rollback in the console, then re-run.")
        return 1

    change_type = "CREATE" if status is None else "UPDATE"
    change_set = f"deploy-{os.environ.get('GITHUB_SHA', 'local')[:7]}-{int(time.time())}"
    kwargs: dict[str, Any] = {
        "StackName": name,
        "ChangeSetName": change_set,
        "ChangeSetType": change_type,
        "Parameters": parse_params(args.param or [], args.secret_param or []),
        "Capabilities": ["CAPABILITY_IAM", "CAPABILITY_AUTO_EXPAND"],
        "Tags": [{"Key": "app", "Value": "portfolio-manager"}],
        **template_args(Path(args.template), args.bucket, f"templates/{os.environ.get('GITHUB_SHA', 'local')}"),
    }
    if args.role_arn:
        kwargs["RoleARN"] = args.role_arn
    cfn().create_change_set(**kwargs)

    while True:
        cs = cfn().describe_change_set(StackName=name, ChangeSetName=change_set)
        if cs["Status"] in ("CREATE_COMPLETE", "FAILED"):
            break
        time.sleep(5)
    if cs["Status"] == "FAILED":
        reason = cs.get("StatusReason", "")
        cfn().delete_change_set(StackName=name, ChangeSetName=change_set)
        if "didn't contain changes" in reason or "No updates" in reason:
            log(f"{name}: no changes.")
            print_outputs_to_file(name, args.outputs_file)
            return 0
        log(f"::error title={name}::change set failed: {reason}")
        return 1

    changes = []
    paginator_token = None
    while True:
        page = cfn().describe_change_set(
            StackName=name, ChangeSetName=change_set, **({"NextToken": paginator_token} if paginator_token else {})
        )
        changes.extend(page["Changes"])
        paginator_token = page.get("NextToken")
        if not paginator_token:
            break

    risky = []
    for c in changes:
        rc = c.get("ResourceChange", {})
        log(
            f"  {rc.get('Action')} {rc.get('LogicalResourceId')} ({rc.get('ResourceType')})"
            f"{' replacement=' + rc['Replacement'] if rc.get('Replacement') else ''}"
        )
        if rc.get("ResourceType") in PROTECTED_TYPES and rc.get("LogicalResourceId") not in REPLACEABLE_LOGICAL_IDS:
            if rc.get("Action") == "Remove" or rc.get("Replacement") in ("True", "Conditional"):
                risky.append(f"{rc.get('Action')} {rc.get('LogicalResourceId')} ({rc.get('ResourceType')})")
    if risky and change_type == "UPDATE":
        if os.environ.get("ALLOW_DATA_REPLACEMENT", "") != CONFIRMATION:
            cfn().delete_change_set(StackName=name, ChangeSetName=change_set)
            for r in risky:
                log(f"::error title={name}::This change would replace or delete stored data: {r}")
            log(f"::error::Stopped. To allow it, run the deploy workflow by hand and type: {CONFIRMATION}")
            return 1
        log(f"::warning::Data replacement explicitly allowed: {', '.join(risky)}")

    cfn().execute_change_set(StackName=name, ChangeSetName=change_set)
    final = wait_stable(name)
    ok = final in ("CREATE_COMPLETE", "UPDATE_COMPLETE")
    if not ok:
        print_failures(name, started)
        log(f"::error title={name}::deployment ended in {final}")
        return 1
    if change_type == "CREATE":
        cfn().update_termination_protection(StackName=name, EnableTerminationProtection=True)
    log(f"{name}: {final}")
    print_outputs_to_file(name, args.outputs_file)
    return 0


def outputs(name: str) -> dict[str, str]:
    try:
        stack = cfn().describe_stacks(StackName=name)["Stacks"][0]
    except ClientError:
        return {}
    return {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}


def print_outputs_to_file(name: str, path: str | None) -> None:
    if path:
        Path(path).write_text(json.dumps(outputs(name)))


def read_config() -> dict[str, Any]:
    data: dict[str, Any] = json.loads((ROOT / "config/settings.json").read_text())
    return {k: v for k, v in data.items() if not k.startswith("_")}


def architecture() -> str:
    import yaml

    class Loader(yaml.SafeLoader):
        pass

    Loader.add_multi_constructor("!", lambda loader, suffix, node: None)
    doc = yaml.load((ROOT / "infra/backend.yaml").read_text(), Loader=Loader)  # noqa: S506 - SafeLoader subclass
    return str(doc["Parameters"]["LambdaArchitecture"]["Default"])


def oidc_provider() -> str:
    iam = boto3.client("iam")
    for p in iam.list_open_id_connect_providers()["OpenIDConnectProviderList"]:
        if p["Arn"].endswith("/token.actions.githubusercontent.com"):
            return p["Arn"]
    return ""


def put_secrets(path: str, names: list[str], create_only: bool = False) -> int:
    """Write API keys from the environment to Parameter Store. Never prints a value.

    With create_only, a parameter is created from its environment value only when it doesn't
    exist yet, and an existing one is never changed or removed (the premium email list, which is
    edited in Parameter Store directly)."""
    path = path.rstrip("/")
    if not path.startswith("/"):
        log("::error::--path must start with /")
        return 1
    ssm = boto3.client("ssm")
    if create_only:
        for name in names:
            value = os.environ.get(name, "").strip()
            param = f"{path}/{name}"
            if not value:
                log(f"{param}: left as it is (no GitHub secret to create it from)")
                continue
            try:
                ssm.put_parameter(Name=param, Value=value, Type="SecureString", Overwrite=False, Tier="Standard")
                log(f"{param}: created")
            except ClientError as e:
                if e.response.get("Error", {}).get("Code") != "ParameterAlreadyExists":
                    raise
                log(f"{param}: already exists, left as it is")
        return 0
    for name in names:
        value = os.environ.get(name, "").strip()
        param = f"{path}/{name}"
        if value:
            ssm.put_parameter(Name=param, Value=value, Type="SecureString", Overwrite=True, Tier="Standard")
            log(f"{param}: set")
        else:
            try:
                ssm.delete_parameter(Name=param)
                log(f"{param}: removed (no value)")
            except ClientError as e:
                if e.response.get("Error", {}).get("Code") != "ParameterNotFound":
                    raise
                log(f"{param}: not set")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("config")
    sub.add_parser("architecture")
    oidc = sub.add_parser("oidc-provider")
    oidc.add_argument("--foundation-stack", default="")
    st = sub.add_parser("stack")
    st.add_argument("name")
    st.add_argument("template")
    st.add_argument("--param", action="append", help="KEY=VALUE (not for secrets)")
    st.add_argument("--secret-param", action="append", help="KEY=ENV_VAR_NAME; the value is read from the environment")
    st.add_argument("--role-arn", default="")
    st.add_argument("--bucket", default="")
    st.add_argument("--outputs-file", default="")
    out = sub.add_parser("outputs")
    out.add_argument("name")
    ps = sub.add_parser("put-secrets")
    ps.add_argument("--path", required=True)
    ps.add_argument("names", nargs="+", help="environment variable names; values are never on the command line")
    ps.add_argument("--create-only", action="store_true", help="create missing parameters; never change existing ones")
    args = parser.parse_args()

    if args.cmd == "config":
        for k, v in read_config().items():
            print(f"{k}={str(v).lower() if isinstance(v, bool) else v}")
        return 0
    if args.cmd == "architecture":
        print(architecture())
        return 0
    if args.cmd == "oidc-provider":
        arn = oidc_provider()
        # The provider this project created itself is managed by the foundation stack: keep managing it.
        if arn and args.foundation_stack:
            try:
                res = cfn().describe_stack_resource(
                    StackName=args.foundation_stack, LogicalResourceId="GitHubOidcProvider"
                )
                if res["StackResourceDetail"]["PhysicalResourceId"] == arn:
                    arn = ""
            except ClientError:
                pass
        print(arn)
        return 0
    if args.cmd == "outputs":
        print(json.dumps(outputs(args.name)))
        return 0
    if args.cmd == "put-secrets":
        return put_secrets(args.path, args.names, create_only=args.create_only)
    return deploy_stack(args)


if __name__ == "__main__":
    sys.exit(main())
