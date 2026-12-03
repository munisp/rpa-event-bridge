from __future__ import annotations

import hashlib
import os
import re
import uuid
from pathlib import Path

from ..config import DocumentsConfig


_REFERENCE = re.compile(r"^[a-f0-9]{64}$")


class DocumentRepository:
    """Confined, content-addressed document storage with atomic owner-only writes.

    Events carry only the returned SHA-256 reference. The local backend is suitable
    for a durable volume; the same reference contract can be backed by object storage.
    """

    def __init__(self, config: DocumentsConfig):
        self.config = config
        self.root = Path(config.repository_dir).resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(self.root, 0o700)
        except OSError:
            pass

    def path(self, reference: str) -> Path:
        if not _REFERENCE.fullmatch(reference):
            raise ValueError("Invalid document reference")
        path = (self.root / reference[:2] / reference).resolve()
        if not path.is_relative_to(self.root) or not path.is_file():
            raise ValueError("Document reference does not exist")
        return path

    def put(self, content: bytes) -> tuple[str, Path]:
        if not content:
            raise ValueError("Document is empty")
        if len(content) > self.config.max_file_bytes:
            raise ValueError(f"Document exceeds {self.config.max_file_bytes} bytes")
        reference = hashlib.sha256(content).hexdigest()
        destination = self.root / reference[:2] / reference
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if destination.is_file():
            return reference, destination
        temporary = destination.with_name(f".{reference}.{uuid.uuid4()}.tmp")
        try:
            temporary.write_bytes(content)
            os.chmod(temporary, 0o600)
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
        return reference, destination

    def put_file(self, path: Path) -> tuple[str, Path]:
        if path.stat().st_size > self.config.max_file_bytes:
            raise ValueError(f"Document exceeds {self.config.max_file_bytes} bytes")
        return self.put(path.read_bytes())
