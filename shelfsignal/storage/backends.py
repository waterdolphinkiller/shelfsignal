"""Pluggable SnapshotStore (Local Gzip / S3-compatible R2 & MinIO) and StorageBackend protocol."""

from __future__ import annotations

import gzip
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol


class SnapshotStore(ABC):
    """Abstract blob store for compressed HTML evidence snapshots."""

    @abstractmethod
    def put(self, snapshot_id: str, html: str) -> str:
        """Store compressed HTML and return its URI/path."""

    @abstractmethod
    def get(self, uri: str) -> str:
        """Retrieve and decompress HTML snapshot."""

    @abstractmethod
    def delete(self, uri: str) -> bool:
        """Delete a stored snapshot for data retention/privacy compliance."""


class LocalGzipSnapshotStore(SnapshotStore):
    """Default zero-dependency local filesystem gzip snapshot store."""

    def __init__(self, base_dir: str | Path = ".shelfsignal_snapshots") -> None:
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def put(self, snapshot_id: str, html: str) -> str:
        path = self.base_dir / f"{snapshot_id}.html.gz"
        path.write_bytes(gzip.compress(html.encode("utf-8", errors="ignore")))
        return str(path)

    def get(self, uri: str) -> str:
        return gzip.decompress(Path(uri).read_bytes()).decode("utf-8", errors="ignore")

    def delete(self, uri: str) -> bool:
        p = Path(uri)
        if p.exists():
            p.unlink()
            return True
        return False


class S3SnapshotStore(SnapshotStore):
    """S3 / Cloudflare R2 / MinIO object storage adapter (requires optional `boto3`)."""

    def __init__(
        self,
        bucket: str,
        prefix: str = "snapshots/",
        endpoint_url: Optional[str] = None,
        client: Any = None,
    ) -> None:
        self.bucket = bucket
        self.prefix = prefix.rstrip("/") + "/"
        self.endpoint_url = endpoint_url
        self._client = client

    def _get_client(self):
        if self._client is None:
            import boto3  # type: ignore

            self._client = boto3.client("s3", endpoint_url=self.endpoint_url)
        return self._client

    def put(self, snapshot_id: str, html: str) -> str:
        key = f"{self.prefix}{snapshot_id}.html.gz"
        body = gzip.compress(html.encode("utf-8", errors="ignore"))
        self._get_client().put_object(
            Bucket=self.bucket,
            Key=key,
            Body=body,
            ContentType="text/html; charset=utf-8",
            ContentEncoding="gzip",
        )
        return f"s3://{self.bucket}/{key}"

    def get(self, uri: str) -> str:
        key = uri.replace(f"s3://{self.bucket}/", "", 1)
        obj = self._get_client().get_object(Bucket=self.bucket, Key=key)
        return gzip.decompress(obj["Body"].read()).decode("utf-8", errors="ignore")

    def delete(self, uri: str) -> bool:
        key = uri.replace(f"s3://{self.bucket}/", "", 1)
        self._get_client().delete_object(Bucket=self.bucket, Key=key)
        return True


class StorageBackend(Protocol):
    """Protocol defining the repository contract for SQLite, PostgreSQL, or custom DB backends."""

    def list_workspaces(self, organization_id: Optional[str] = None) -> List[Dict[str, Any]]: ...
    def list_monitors(self, workspace_id: str) -> List[Dict[str, Any]]: ...
    def list_observations(self, workspace_id: str, monitor_id: Optional[str] = None, limit: int = 200) -> List[Dict[str, Any]]: ...
    def list_change_events(self, workspace_id: str, event_type: Optional[str] = None, since_iso: Optional[str] = None, limit: int = 200) -> List[Dict[str, Any]]: ...
    def get_data_quality_metrics(self, workspace_id: str) -> Dict[str, Any]: ...
