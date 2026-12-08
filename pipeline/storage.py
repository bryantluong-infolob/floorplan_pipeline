"""Bucket storage.

LocalStorage uses folders on disk so you can develop without OCI.
OCIStorage talks to OCI Object Storage. Both have the same methods,
so the rest of the pipeline doesn't care which one it's using.
"""
import json
import os
import re
import shutil
from pathlib import Path

from . import settings


class StorageError(Exception):
    pass


BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,62}$")


def check_key(bucket, key):
    """Object keys are relative paths made of plain segments ("pages/<hash>/0001/x.json").
    Anything that could leave the bucket is refused: absolute paths, "..", ".", empty
    segments, backslashes and control characters. Callers resolve user input to keys they
    issued themselves; this is the second line of defense."""
    if not isinstance(bucket, str) or not BUCKET_RE.match(bucket):
        raise StorageError(f"bad bucket name: {bucket!r}")
    if not isinstance(key, str) or not key or len(key) > 512:
        raise StorageError("bad object key")
    if key.startswith("/") or "\\" in key or any(ord(c) < 32 for c in key):
        raise StorageError(f"bad object key: {key!r}")
    if any(seg in ("", ".", "..") for seg in key.split("/")):
        raise StorageError(f"bad object key: {key!r}")


class LocalStorage:
    def __init__(self, root=settings.LOCAL_STORAGE_ROOT, locked_buckets=(settings.RAW_BUCKET,)):
        self.root = Path(root)
        # Mimics the OCI retention rule: objects in these buckets can't be
        # overwritten or deleted.
        self.locked = set(locked_buckets)

    def _path(self, bucket, key):
        check_key(bucket, key)
        base = (self.root / bucket).resolve()
        path = (base / key).resolve()
        if not path.is_relative_to(base):                    # e.g. a symlink pointing out
            raise StorageError(f"bad object key: {key!r}")
        return path

    def get_metadata(self, bucket, key):
        meta = Path(str(self._path(bucket, key)) + ".meta.json")
        return json.loads(meta.read_text()) if meta.exists() else {}

    def exists(self, bucket, key):
        return self._path(bucket, key).exists()

    def put_file(self, bucket, key, local_path, metadata=None):
        dest = self._path(bucket, key)
        if bucket in self.locked and dest.exists():
            raise StorageError(f"{bucket}/{key} is locked by the retention rule")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(local_path, dest)
        if metadata:
            Path(str(dest) + ".meta.json").write_text(json.dumps(metadata))

    def put_bytes(self, bucket, key, data: bytes):
        dest = self._path(bucket, key)
        if bucket in self.locked and dest.exists():
            raise StorageError(f"{bucket}/{key} is locked by the retention rule")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)

    def get_file(self, bucket, key, local_path):
        Path(local_path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self._path(bucket, key), local_path)
        return local_path

    def get_bytes(self, bucket, key):
        return self._path(bucket, key).read_bytes()

    def delete(self, bucket, key):
        if bucket in self.locked:
            raise StorageError(f"{bucket} has a retention rule; objects can't be deleted")
        p = self._path(bucket, key)
        if p.exists():
            p.unlink()
        meta = Path(str(p) + ".meta.json")
        if meta.exists():
            meta.unlink()

    def list(self, bucket, prefix=""):
        check_key(bucket, "x")
        base = self.root / bucket
        if not base.exists():
            return []
        keys = []
        for p in base.rglob("*"):
            if p.is_file() and not p.name.endswith(".meta.json"):
                key = p.relative_to(base).as_posix()
                if key.startswith(prefix):
                    keys.append(key)
        return sorted(keys)


class OCIStorage:
    """OCI Object Storage. Reads credentials from ~/.oci/config, or uses
    instance principals when OCI_AUTH=instance_principal (on an OCI VM)."""

    def __init__(self):
        import oci
        from oci.object_storage import UploadManager

        if os.getenv("OCI_AUTH") == "instance_principal":
            signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
            self.client = oci.object_storage.ObjectStorageClient(config={}, signer=signer)
        else:
            self.client = oci.object_storage.ObjectStorageClient(oci.config.from_file())
        self.ns = self.client.get_namespace().data
        self.uploader = UploadManager(self.client)
        self._oci = oci

    def exists(self, bucket, key):
        check_key(bucket, key)
        try:
            self.client.head_object(self.ns, bucket, key)
            return True
        except self._oci.exceptions.ServiceError as e:
            if e.status == 404:
                return False
            raise

    def get_metadata(self, bucket, key):
        check_key(bucket, key)
        head = self.client.head_object(self.ns, bucket, key)
        return {k[len("opc-meta-"):]: v for k, v in head.headers.items() if k.lower().startswith("opc-meta-")}

    def put_file(self, bucket, key, local_path, metadata=None):
        # Overwrites in the raw bucket are refused by OCI's retention rule.
        check_key(bucket, key)
        self.uploader.upload_file(self.ns, bucket, key, local_path, metadata=metadata or {})

    def put_bytes(self, bucket, key, data: bytes):
        check_key(bucket, key)
        self.client.put_object(self.ns, bucket, key, data)

    def get_file(self, bucket, key, local_path):
        check_key(bucket, key)
        Path(local_path).parent.mkdir(parents=True, exist_ok=True)
        obj = self.client.get_object(self.ns, bucket, key)
        with open(local_path, "wb") as f:
            for chunk in obj.data.raw.stream(1 << 20, decode_content=False):
                f.write(chunk)
        return local_path

    def get_bytes(self, bucket, key):
        check_key(bucket, key)
        return self.client.get_object(self.ns, bucket, key).data.content

    def delete(self, bucket, key):
        check_key(bucket, key)
        self.client.delete_object(self.ns, bucket, key)

    def list(self, bucket, prefix=""):
        keys, start = [], None
        while True:
            resp = self.client.list_objects(self.ns, bucket, prefix=prefix, start=start)
            keys += [o.name for o in resp.data.objects]
            start = resp.data.next_start_with
            if not start:
                return keys


def get_storage():
    return OCIStorage() if settings.STORAGE == "oci" else LocalStorage()
