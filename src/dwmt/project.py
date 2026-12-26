import hashlib
import json
from pathlib import Path

from dwmt import system
from dwmt.errors import Infra
from dwmt.files import JUNK
from dwmt.messages import t
from dwmt.stacks.flutter import Flutter
from dwmt.stacks.pytest import Pytest
from dwmt.stacks.unity import Unity

STACKS = {"unity": Unity, "flutter": Flutter, "pytest": Pytest}
CONFIGS = ("dwmt.json", "tools/check.json")
FIELDS = {"stack", "path", "limit", "min_free_mb", "concurrency", "content", "tests"}


def folders(root, depth):
    yield root
    if depth:
        for item in sorted(root.iterdir()):
            if item.is_dir() and item.name not in JUNK and item.name not in ("Assets", "Packages") and not item.name.startswith("."):
                yield from folders(item, depth - 1)


def is_unity(path):
    return (path / "ProjectSettings" / "ProjectVersion.txt").is_file()


def is_pytest(path):
    return (path / "pytest.ini").is_file() or (path / "pyproject.toml").is_file() or any((path / "tests").glob("test_*.py"))


def has_marker(path):
    return is_unity(path) or (path / "pubspec.yaml").is_file() or is_pytest(path)


def find_root(start):
    chain = [start, *start.parents]
    home = Path.home()
    chain = [path for path in chain if path != home and path != path.parent and path not in home.parents]
    for test in (lambda path: any((path / name).is_file() for name in CONFIGS), lambda path: (path / "AGENTS.md").is_file(),
                 has_marker, lambda path: (path / ".git").exists()):
        for path in (path for path in chain if "Assets" not in path.parts):
            if test(path):
                return path
    raise Infra(t("root_missing", start=start))


def read_config(root):
    for name in CONFIGS:
        path = root / name
        if path.is_file():
            return path, json.loads(path.read_text(encoding="utf-8-sig"))

    return None, {}


def find_stacks(root, path, config):
    entries = config
    if isinstance(config, dict):
        entries = config.get("stacks", [config] if "stack" in config else [])
    if entries:
        stacks = []
        for entry in entries:
            unknown = set(entry) - FIELDS
            if unknown or entry.get("stack") not in STACKS:
                raise Infra(t("config_bad", path=path, stacks=sorted(STACKS), unknown=sorted(unknown), entry=entry))
            stacks.append(STACKS[entry["stack"]]((root / entry.get("path", ".")).resolve(), entry))
        return stacks
    stacks = [Unity(found, {}) for found in folders(root, 3) if is_unity(found)]
    stacks += [Flutter(found, {}) for found in folders(root, 3) if (found / "pubspec.yaml").is_file()]
    for found in folders(root, 2):
        if is_pytest(found) and not any(found == known.path or known.path in found.parents for known in stacks):
            stacks.append(Pytest(found, {}))
    if not stacks:
        raise Infra(t("no_stack", root=root))

    return stacks


class Project:
    def __init__(self, root):
        self.root = root
        path, config = read_config(root)
        self.stacks = find_stacks(root, path, config)
        key = hashlib.sha256(str(root).lower().encode()).hexdigest()[:10]
        self.state = system.home() / "projects" / f"{root.name}-{key}"
        self.queue = self.state / "queue"
        self.results = self.state / "results"
        self.cache = self.state / "cache.json"
        self.journal = self.state / "journal.jsonl"
        self.status = self.state / "status.json"
        self.blocked = self.state / "blocked.jsonl"
        self.lock = self.lock_path(config)
        for stack in self.stacks:
            if isinstance(stack, Unity):
                stack.state = self.state
                stack.marker = self.state / "ours.json"

    def lock_path(self, config):
        if isinstance(config, dict) and "lock" in config:
            return self.root / config["lock"]
        if any(isinstance(stack, Unity) for stack in self.stacks) and (self.root / "other").is_dir():
            return self.root / "other" / "editor.lock"

        return self.state / "lock"

    def key(self, index, suite, part):
        return f"{index}:{self.stacks[index].name}:{suite}" + (f"#{part}" if part else "")

    def resolve(self, text):
        for index, stack in enumerate(self.stacks):
            found = stack.resolve(text)
            if found:
                return index, found[0], found[1]
        known = [suite for stack in self.stacks for suite in stack.suites()]
        raise Infra(t("no_suite", text=text, known=", ".join(known) or t("nothing")))

    def every(self):
        return [(index, suite, "") for index, stack in enumerate(self.stacks) for suite in stack.suites()]

    def tree(self):
        return "".join(stack.stamp() for stack in self.stacks)

    def hashes(self, jobs):
        result = {}
        for index, stack in enumerate(self.stacks):
            suites = {suite for found, suite, part in jobs if found == index}
            if suites:
                hashes = stack.hashes(suites)
                result.update({job: hashes[job[1]] for job in jobs if job[0] == index})

        return result
