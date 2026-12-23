"""The Researcher's knowledge graph: one SQLite/libSQL file per user in S3.

For each research call:
  1. take the user's memory lock (so follow-up research never overlaps),
  2. download memory/{user_id}/memory.db into a new, unique /tmp folder,
  3. run the memory MCP server against that file,
  4. after the server exits, checkpoint the database so every change is in the file,
  5. upload with a conditional write (If-Match the version we downloaded),
  6. always delete the local folder and release the lock.

A warm Lambda never reuses a folder, so one user's memory is never visible to another.
"""

from __future__ import annotations

import contextlib
import shutil
import sqlite3
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import boto3
from botocore.exceptions import ClientError

from backend.shared.config import Settings, get_settings
from backend.shared.db import Repository
from backend.shared.limits import MEMORY_LOCK_SECONDS, Locks


class MemoryBusy(RuntimeError):
    pass


class MemoryConflict(RuntimeError):
    pass


def memory_key(user_id: str) -> str:
    return f"memory/{user_id}/memory.db"


@dataclass
class MemoryHandle:
    path: Path
    etag: str | None


def checkpoint(path: Path) -> None:
    """Fold any write-ahead log into the main file and check the database is sound."""
    if not path.exists():
        return
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        result = conn.execute("PRAGMA integrity_check").fetchone()
        if not result or result[0] != "ok":
            raise MemoryConflict("memory database failed its integrity check; not uploading")
        conn.execute("PRAGMA journal_mode=DELETE")
    finally:
        conn.close()


class MemoryStore:
    def __init__(self, repo: Repository, settings: Settings | None = None, s3: Any = None):
        self.settings = settings or get_settings()
        self.s3 = s3 or boto3.client("s3", region_name=self.settings.region)
        self.locks = Locks(repo)

    def _download(self, user_id: str, folder: Path) -> MemoryHandle:
        path = folder / "memory.db"
        try:
            obj = self.s3.get_object(Bucket=self.settings.memory_bucket, Key=memory_key(user_id))
        except ClientError as e:
            if e.response["Error"]["Code"] in ("NoSuchKey", "404"):
                return MemoryHandle(path=path, etag=None)
            raise
        with open(path, "wb") as f:
            for chunk in obj["Body"].iter_chunks(1024 * 1024):
                f.write(chunk)
        return MemoryHandle(path=path, etag=obj["ETag"])

    def _upload(self, user_id: str, handle: MemoryHandle) -> None:
        if not handle.path.exists():
            return
        checkpoint(handle.path)
        extra: dict[str, Any] = {"IfMatch": handle.etag} if handle.etag else {"IfNoneMatch": "*"}
        try:
            with open(handle.path, "rb") as f:
                self.s3.put_object(
                    Bucket=self.settings.memory_bucket,
                    Key=memory_key(user_id),
                    Body=f,
                    ServerSideEncryption="AES256",
                    **extra,
                )
        except ClientError as e:
            if e.response["Error"]["Code"] in ("PreconditionFailed", "ConditionalRequestConflict", "412"):
                raise MemoryConflict("memory changed while this research ran; this run's notes were not saved") from e
            raise

    @contextlib.contextmanager
    def session(self, user_id: str, owner: str, wait_seconds: float = 20) -> Iterator[MemoryHandle]:
        """Lock, download, yield the local file, then upload and clean up."""
        deadline = time.monotonic() + wait_seconds
        while not self.locks.acquire(user_id, "memory", owner, MEMORY_LOCK_SECONDS):
            if time.monotonic() > deadline:
                raise MemoryBusy("another research step is using this user's memory")
            time.sleep(1)
        folder = Path(tempfile.mkdtemp(prefix="mem-", dir=tempfile.gettempdir()))
        try:
            folder.chmod(0o700)
            handle = self._download(user_id, folder)
            yield handle
            self._upload(user_id, handle)
        finally:
            shutil.rmtree(folder, ignore_errors=True)
            self.locks.release(user_id, "memory", owner)

    def delete_all(self, user_id: str) -> None:
        """Delete every version of the user's memory (the bucket is versioned)."""
        bucket = self.settings.memory_bucket
        prefix = f"memory/{user_id}/"
        paginator = self.s3.get_paginator("list_object_versions")
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            objects = [
                {"Key": v["Key"], "VersionId": v["VersionId"]}
                for v in page.get("Versions", []) + page.get("DeleteMarkers", [])
            ]
            for i in range(0, len(objects), 1000):
                self.s3.delete_objects(Bucket=bucket, Delete={"Objects": objects[i : i + 1000], "Quiet": True})
