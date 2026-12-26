import hashlib
import json
import os
import time
import uuid
from pathlib import Path

JUNK = {".git", ".venv", "venv", "env", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
        ".dart_tool", "build", "dist", "output", "release", "shots", "Library", "Temp", "Logs", "obj", ".idea", ".vs"}


def write_atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    for attempt in range(50):
        try:
            os.replace(temp, path)
            return
        except PermissionError:
            if attempt == 49:
                raise
            time.sleep(0.05)


def read_json(path):
    for attempt in range(50):
        try:
            return json.loads(path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return None
        except PermissionError:
            if attempt == 49:
                raise
            time.sleep(0.05)


def remove(path):
    for attempt in range(50):
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            if attempt == 49:
                raise
            time.sleep(0.05)


def digest(root, paths):
    total = hashlib.sha256()
    for path in sorted(paths):
        total.update(os.path.relpath(path, root).replace(os.sep, "/").encode())
        total.update(path.read_bytes())

    return total.hexdigest()


def walk(root, skip=JUNK):
    for folder, folders, names in os.walk(root):
        folders[:] = [name for name in folders if name not in skip]
        for name in names:
            yield Path(folder) / name
