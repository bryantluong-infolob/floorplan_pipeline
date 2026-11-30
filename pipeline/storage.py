"""Bucket storage.

LocalStorage uses folders on disk so you can develop without OCI.
OCIStorage talks to OCI Object Storage. Both have the same methods,
so the rest of the pipeline doesn't care which one it's using.
"""
import json
import os
import shutil
from pathlib import Path

from . import settings


class StorageError(Exception):
    pass


class LocalStorage:
    def __init__(self, root=settings.LOCAL_STORAGE_ROOT, locked_buckets=(settings.RAW_BUCKET,)):
        self.root = Path(root)
        # Mimics the OCI retention rule: objects in these buckets can't be
        # overwritten or deleted.
        self.locked = set(locked_buckets)

    def _path(self, bucket, key):
        return self.root / bucket / key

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
        try:
            self.client.head_object(self.ns, bucket, key)
            return True
        except self._oci.exceptions.ServiceError as e:
            if e.status == 404:
                return False
            raise

    def put_file(self, bucket, key, local_path, metadata=None):
        # Overwrites in the raw bucket are refused by OCI's retention rule.
        self.uploader.upload_file(self.ns, bucket, key, local_path, metadata=metadata or {})

    def put_bytes(self, bucket, key, data: bytes):
        self.client.put_object(self.ns, bucket, key, data)

    def get_file(self, bucket, key, local_path):
        Path(local_path).parent.mkdir(parents=True, exist_ok=True)
        obj = self.client.get_object(self.ns, bucket, key)
        with open(local_path, "wb") as f:
            for chunk in obj.data.raw.stream(1 << 20, decode_content=False):
                f.write(chunk)
        return local_path

    def get_bytes(self, bucket, key):
        return self.client.get_object(self.ns, bucket, key).data.content

    def delete(self, bucket, key):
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
