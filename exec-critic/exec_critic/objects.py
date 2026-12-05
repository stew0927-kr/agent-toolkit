"""Content-addressed object store under the state directory (§10.3)."""

import os

from . import canon
from .errors import ECError


class ObjectStore(object):
    def __init__(self, state_dir):
        self.root = os.path.join(state_dir, "objects")

    def _path(self, sha):
        digest = sha.split(":", 1)[-1]
        return os.path.join(self.root, digest[:2], digest)

    def put(self, data):
        digest = canon.sha256_hex(data)
        path = self._path(digest)
        if not os.path.exists(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            canon.atomic_write_bytes(path, data, mode=0o444)
        return digest

    def exists(self, sha):
        return os.path.exists(self._path(sha))

    def get(self, sha):
        path = self._path(sha)
        if not os.path.exists(path):
            raise ECError("E_BUNDLE_TAMPERED", "object missing: %s" % sha)
        with open(path, "rb") as handle:
            data = handle.read()
        if canon.sha256_hex(data) != sha.split(":", 1)[-1]:
            raise ECError("E_BUNDLE_TAMPERED", "object hash mismatch: %s" % sha)
        return data

    def restore(self, sha, target):
        data = self.get(sha)
        directory = os.path.dirname(target)
        if directory:
            os.makedirs(directory, exist_ok=True)
        canon.atomic_write_bytes(target, data)
        return data
