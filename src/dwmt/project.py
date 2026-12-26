import hashlib
import json
import os
from pathlib import Path

from dwmt import system
from dwmt.errors import Infra
from dwmt.files import JUNK, fingerprint
from dwmt.messages import t
from dwmt.stacks.command import Command
from dwmt.stacks.flutter import Flutter
from dwmt.stacks.pytest import Pytest
from dwmt.stacks.unity import Unity

STACKS = {"unity": Unity, "flutter": Flutter, "pytest": Pytest, "command": Command}
CONFIGS = ("dwmt.json", "tools/check.json")
FIELDS = {"stack", "path", "limit", "min_free_mb", "concurrency", "content", "tests", "env", "lock", "restart"}
COMMAND_FIELDS = {"name", "run", "ignore"}
NUMBERS = ("limit", "min_free_mb", "concurrency", "restart")
TEXTS = ("stack", "path", "tests", "lock", "name")
LISTS = ("content", "env", "run", "ignore")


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
            try:
                config = json.loads(path.read_text(encoding="utf-8-sig"))
            except json.JSONDecodeError as error:
                raise Infra(t("config_json", path=path, line=error.lineno, column=error.colno, error=error.msg))
            check_config(path, config)
            return path, config

    return None, {}


def check_config(path, config):
    entries = config
    if isinstance(config, dict):
        entries = [config, *config["stacks"]] if isinstance(config.get("stacks"), list) else [config]
        if "stacks" in config and not isinstance(config["stacks"], list):
            raise Infra(t("config_field", path=path, field="stacks", wanted="list", got=config["stacks"]))
    if not isinstance(entries, list):
        raise Infra(t("config_field", path=path, field="(root)", wanted="object or list", got=config))
    for entry in entries:
        if not isinstance(entry, dict):
            raise Infra(t("config_field", path=path, field="stacks", wanted="object", got=entry))
        for names, wanted, good in ((NUMBERS, "number", lambda value: type(value) in (int, float)),
                                    (TEXTS, "string", lambda value: isinstance(value, str)),
                                    (LISTS, "list of strings", lambda value: isinstance(value, list)
                                     and all(isinstance(item, str) for item in value))):
            for name in names:
                if name in entry and not good(entry[name]):
                    raise Infra(t("config_field", path=path, field=name, wanted=wanted, got=entry[name]))


def find_stacks(root, path, config):
    entries = config
    if isinstance(config, dict):
        entries = config.get("stacks", [config] if "stack" in config else [])
    if entries:
        stacks, names = [], set()
        for entry in entries:
            command = entry.get("stack") == "command"
            unknown = set(entry) - FIELDS - (COMMAND_FIELDS if command else set())
            if unknown or entry.get("stack") not in STACKS:
                raise Infra(t("config_bad", path=path, stacks=sorted(STACKS), unknown=sorted(unknown), entry=entry))
            if command:
                if not entry.get("name") or not entry.get("run") or entry["name"] in names:
                    raise Infra(t("command_fields", path=path, entry=entry))
                names.add(entry["name"])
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
        shared = config.get("env", []) if isinstance(config, dict) else []
        for stack in self.stacks:
            stack.root = root
            stack.exclude = (system.home(), self.lock)
            stack.env = sorted({*shared, *stack.options.get("env", [])})
            if isinstance(stack, Unity):
                stack.state = self.state
                stack.marker = self.state / "ours.json"

    def lock_path(self, config):
        if isinstance(config, dict) and "lock" in config:
            return self.root / config["lock"]
        if any(isinstance(stack, Unity) for stack in self.stacks) and (self.root / "other").is_dir():
            return self.root / "other" / "editor.lock"

        return self.state / "lock"

    def preparing(self):
        return "stage_editor" if any(isinstance(stack, Unity) for stack in self.stacks) else "stage_project"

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

    def forget(self):
        for stack in self.stacks:
            stack.forget()

    def environment(self):
        watched = [stack for stack in self.stacks if stack.name == "pytest" or stack.variables()]
        if not watched:
            return ""
        names = {name for stack in watched for name in stack.variables()}

        return fingerprint({name: os.environ.get(name) for name in names | {"VIRTUAL_ENV"}})

    def manifests(self, jobs):
        result = {}
        for index, stack in enumerate(self.stacks):
            suites = {suite for found, suite, part in jobs if found == index}
            if suites:
                found = stack.manifests(suites)
                result.update({job: found[job[1]] for job in jobs if job[0] == index})

        return result

    def hashes(self, jobs):
        return {job: fingerprint(found) for job, found in self.manifests(jobs).items()}
