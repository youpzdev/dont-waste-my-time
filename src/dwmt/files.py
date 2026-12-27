import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path

from dwmt import system
from dwmt.messages import t
from dwmt.output import screen

RETRIES = 100
SETTLED_NS = 2_000_000_000
JUNK = {".git", ".venv", "venv", "env", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
        ".dart_tool", "build", "dist", "output", "release", "shots", "Library", "Temp", "Logs", "obj", ".idea", ".vs"}
CACHES = {".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
UNITY_CACHES = {"Library", "Temp", "Logs", "obj"}
SERVICE = re.compile(r"editor\.lock(\.nested)?(\.\d+\.tmp)?|InitTestScene.*\.unity(\.meta)?|.*\.py[co]")


def patient(action):
    for attempt in range(RETRIES):
        try:
            return action()
        except PermissionError:
            if attempt == RETRIES - 1:
                raise
            time.sleep(0.05)


def remove(path):
    patient(lambda: path.unlink(missing_ok=True))


def move(source, target):
    patient(lambda: os.replace(source, target))


def write_atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    try:
        move(temp, path)
    finally:
        remove(temp)


def read_json(path):
    try:
        return json.loads(patient(lambda: path.read_text(encoding="utf-8-sig")))
    except FileNotFoundError:
        return None


def load_state(path):
    try:
        data = read_json(path)
        if data is None or isinstance(data, dict):
            return data
        problem = f"expected an object, got {type(data).__name__}"
    except ValueError as error:
        problem = str(error)
    aside = path.with_name(path.name + ".broken")
    try:
        move(path, aside)
    except FileNotFoundError:
        return None
    screen.say(t("state_broken", path=path, aside=aside, error=problem))

    return None


def append_lines(path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    with system.mutex(path), path.open("a+b") as stream:
        torn = False
        if stream.seek(0, os.SEEK_END):
            stream.seek(-1, os.SEEK_END)
            torn = stream.read(1) != b"\n"
        stream.write((("\n" if torn else "") + "".join(line + "\n" for line in lines)).encode())


def read_lines(path):
    if not path.is_file():
        return []
    found = []
    for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        try:
            found.append(json.loads(line))
        except ValueError as error:
            screen.say(t("line_broken", path=path, number=number, error=error))

    return found


def walk(root, skip=JUNK):
    for folder, folders, names in os.walk(root):
        folders[:] = [name for name in folders if name not in skip]
        for name in names:
            yield Path(folder) / name


def inputs(root, exclude=(), skip=frozenset()):
    excluded = {os.path.normcase(os.path.abspath(path)) for path in exclude}
    seen = set()
    for folder, folders, names in os.walk(root, followlinks=True):
        real = os.path.realpath(folder)
        if real in seen:
            folders[:] = []
            continue
        seen.add(real)
        skipped = CACHES | skip
        if os.path.isfile(os.path.join(folder, "ProjectSettings", "ProjectVersion.txt")):
            skipped |= UNITY_CACHES
        folders[:] = [name for name in folders if name not in skipped
                      and not os.path.isfile(os.path.join(folder, name, "pyvenv.cfg"))
                      and os.path.normcase(os.path.abspath(os.path.join(folder, name))) not in excluded]
        for name in names:
            full = os.path.join(folder, name)
            if SERVICE.fullmatch(name) or os.path.normcase(os.path.abspath(full)) in excluded:
                continue
            yield Path(full)


def digest(path, known):
    info = path.stat()
    touched = system.change_time(path, info)
    name, mark = str(path), f"{info.st_size}:{info.st_mtime_ns}:{touched}:{info.st_ino}"
    if touched and known is not None and name in known and known[name][0] == mark:
        return known[name][1]
    result = hashlib.sha256(path.read_bytes()).hexdigest()
    if touched and known is not None and time.time_ns() - max(touched, info.st_mtime_ns) > SETTLED_NS:
        known[name] = [mark, result]

    return result


def place(path, base):
    if os.path.splitdrive(os.path.abspath(path))[0].lower() != os.path.splitdrive(os.path.abspath(base))[0].lower():
        return Path(path).as_posix()

    return os.path.relpath(path, base).replace(os.sep, "/")


def manifest(base, paths, known=None):
    found = {}
    for path in paths:
        try:
            found[place(path, base)] = digest(path, known)
        except FileNotFoundError:
            continue

    return found


def stamp(base, paths):
    total = hashlib.sha256()
    for path in sorted(paths):
        try:
            info = path.stat()
        except FileNotFoundError:
            continue
        total.update(f"{place(path, base)}|{info.st_size}|{info.st_mtime_ns}\n".encode())

    return total.hexdigest()


def fingerprint(entries):
    return hashlib.sha256(json.dumps(sorted(entries.items())).encode()).hexdigest()


def changed(before, after):
    return sorted(name for name in before.keys() | after.keys() if before.get(name) != after.get(name))
