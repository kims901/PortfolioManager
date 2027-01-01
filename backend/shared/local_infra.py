"""Create the DynamoDB tables and S3 bucket against a mock (moto) for tests and local mode.

Key schemas here must match infra/data.yaml.
"""

from __future__ import annotations

from typing import Any

from backend.shared.config import Settings

TABLE_KEYS: dict[str, tuple[str, str | None, str]] = {
    # attribute name -> (partition key, sort key, sort key type)
    "accounts_table": ("user_id", None, "S"),
    "trades_table": ("user_id", "sk", "S"),
    "history_table": ("user_id", "ts", "S"),
    "strategies_table": ("user_id", "version", "N"),
    "runs_table": ("user_id", "run_id", "S"),
    "logs_table": ("user_id", "sk", "S"),
    "traces_table": ("user_id", "sk", "S"),
    "limits_table": ("user_id", "key", "S"),
}


def create_tables(settings: Settings, ddb: Any) -> None:
    for attr, (pk, sk, sk_type) in TABLE_KEYS.items():
        keys = [{"AttributeName": pk, "KeyType": "HASH"}]
        attrs = [{"AttributeName": pk, "AttributeType": "S"}]
        if sk:
            keys.append({"AttributeName": sk, "KeyType": "RANGE"})
            attrs.append({"AttributeName": sk, "AttributeType": sk_type})
        ddb.create_table(
            TableName=getattr(settings, attr),
            KeySchema=keys,
            AttributeDefinitions=attrs,
            BillingMode="PAY_PER_REQUEST",
        )


def create_bucket(settings: Settings, s3: Any) -> None:
    s3.create_bucket(Bucket=settings.memory_bucket)
    s3.put_bucket_versioning(Bucket=settings.memory_bucket, VersioningConfiguration={"Status": "Enabled"})
