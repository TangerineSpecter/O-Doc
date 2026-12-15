"""Device-only, content-addressed results. No prompts or credentials in file names."""
import hashlib
import json
import os
import tempfile
from pathlib import Path


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def save(path: Path, value) -> None:
    with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False) as stream:
        try:
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        except Exception:
            Path(stream.name).unlink(missing_ok=True)
            raise
    os.replace(stream.name, path)


class Checkpoints:
    def __init__(self, root: Path, source: str, files: list):
        self.root = root
        fingerprints = []
        for path in dict.fromkeys(files):
            if path:
                with path.open('rb') as stream:
                    fingerprints.append(hashlib.file_digest(stream, 'sha256').hexdigest())
        self.scope = digest(['video-v2', source, fingerprints])

    def run(self, kind, key, operation):
        path = self.root / (kind + '-' + digest([self.scope, key]) + '.json')
        if path.is_file() and not path.is_symlink():
            try:
                value, checksum = json.loads(path.read_text())
                if checksum == digest(value):
                    return value
            except (ValueError, TypeError):
                pass
        value = operation()
        save(path, [value, digest(value)])
        return value
