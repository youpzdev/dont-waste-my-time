import ast
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
import warnings
import xml.etree.ElementTree as ElementTree
from pathlib import Path

from dwmt import system
from dwmt.errors import BuildFailed, Infra
from dwmt.files import changed, inputs, manifest
from dwmt.messages import t
from dwmt.output import screen
from dwmt.stacks.base import Stack, case


PLUGIN_NAME = "dwmt_collect"
COMMAND_ROOM = 30000
OUTSIDE_IMPORTS = ("subprocess", "runpy", "importlib")
PLUGIN = """import json
import os

found = set()


def pytest_collectreport(report):
    if report.failed and report.nodeid:
        found.add(report.nodeid.split("::")[0])


def pytest_collection_finish(session):
    found.update(item.nodeid.split("::")[0] for item in session.items)
    with open(os.environ["DWMT_LISTING"], "w", encoding="utf-8") as stream:
        json.dump(sorted(found), stream)
"""
PACKAGES = ("import sys, importlib.metadata as m; print(sys.version); "
            "print(sorted('%s==%s' % (d.metadata['Name'], d.version) for d in m.distributions()))")
DYNAMIC_CALLS = ("import_module", "__import__", "spec_from_file_location", "run_path", "run_module", "importorskip",
                 "exec", "eval")
PLUGIN_OPTION = re.compile(r"(?:^|[\s\"'\[,])-p(?:[\s\"',]|$)|pytest_plugins", re.M)


def broken_import(output):
    return any(mark in output for mark in ("while loading conftest", "SyntaxError", "ImportError", "ModuleNotFoundError"))


class Pytest(Stack):
    name = "pytest"
    tool = "python"
    collected = None
    installed = None

    def forget(self):
        self.collected = None
        self.installed = None

    def suites(self):
        if self.collected is None:
            self.collected = self.collect()

        return self.collected

    def environment(self):
        return dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")

    def collect(self):
        interpreter = self.python()
        with tempfile.TemporaryDirectory() as folder:
            listing = Path(folder) / "suites.json"
            (Path(folder) / f"{PLUGIN_NAME}.py").write_text(PLUGIN, encoding="utf-8")
            environment = self.environment()
            environment["PYTHONPATH"] = os.pathsep.join(filter(None, [environment.get("PYTHONPATH"), folder]))
            environment["DWMT_LISTING"] = str(listing)
            code, out, err = system.spawn([interpreter, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider",
                                           "-p", PLUGIN_NAME, f"--rootdir={self.path}"], self.path, self.limit,
                                          screen.tick, env=environment)
            found = json.loads(listing.read_text(encoding="utf-8")) if listing.is_file() else None
        output = out[-900:] + err[-900:]
        if found is None or code not in (0, 1, 2, 5):
            if broken_import(output):
                raise BuildFailed([output])
            raise Infra(t("pytest_code", code=code, output=output))

        return sorted(suite for suite in found if (self.path / suite).is_file())

    def variables(self):
        return sorted({*self.env, *(name for name in os.environ if name.upper().startswith(("PYTHON", "PYTEST")))})

    def packages(self):
        if self.installed is None:
            code, out, err = system.spawn([self.python(), "-c", PACKAGES], self.path, self.limit, screen.tick,
                                          env=self.environment())
            if code:
                raise Infra(t("pytest_code", code=code, output=out[-400:] + err[-800:]))
            self.installed = out

        return self.installed

    def modules(self, sources):
        names = {}
        for path in sources:
            parts = path.relative_to(self.path).with_suffix("").parts
            if parts[-1] == "__init__":
                parts = parts[:-1]
            for start in range(len(parts)):
                names.setdefault(".".join(parts[start:]), set()).add(path)

        return names

    def imports(self, path, names):
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", SyntaxWarning)
                tree = ast.parse(path.read_bytes())
        except SyntaxError:
            return None
        wanted = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                wanted += [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    parts = path.relative_to(self.path).parts[:-node.level]
                    base = ".".join([*parts, base] if base else parts)
                wanted.append(base)
                wanted += [f"{base}.{alias.name}" if base else alias.name for alias in node.names]
            elif isinstance(node, ast.Call):
                called = getattr(node.func, "attr", getattr(node.func, "id", ""))
                if called in DYNAMIC_CALLS:
                    return None
            elif isinstance(node, ast.Name) and node.id == "pytest_plugins":
                return None
            elif isinstance(node, ast.Attribute) and node.attr in ("modules", "path") and getattr(node.value, "id", "") == "sys":
                return None
        if any(name.split(".")[0] in OUTSIDE_IMPORTS for name in wanted):
            return None
        found = set()
        for name in wanted:
            pieces = name.split(".")
            for length in range(1, len(pieces) + 1):
                found |= names.get(".".join(pieces[:length]), set())

        return found

    def manifests(self, suites):
        found = manifest(self.root, inputs(self.root, self.exclude))
        found["<python>"] = self.python() + " " + self.packages()
        found.update(self.watched())

        return {suite: found for suite in suites}

    def closure(self, suite, names, known):
        found, queue = set(), [self.path / suite, *(path for paths in names.values() for path in paths
                                                    if path.name == "conftest.py")]
        while queue:
            current = queue.pop()
            if current in found or not current.is_file():
                continue
            found.add(current)
            if current not in known:
                known[current] = self.imports(current, names)
            if known[current] is None:
                return None
            queue += known[current]
            queue += [folder / "__init__.py" for folder in current.parents if folder == self.path or self.path in folder.parents]

        return found

    def affected(self, since):
        now = self.manifests(list(since))
        moved = {suite: changed(before, now[suite]) for suite, before in since.items()}
        everything = sorted({name for names in moved.values() for name in names})
        if not everything:
            return set(), ""
        for name in everything:
            if name.startswith("<"):
                return set(since), t("doubt_environment", name=name)
            if not name.endswith(".py") or name.split("/")[-1] == "conftest.py":
                return set(since), t("doubt_data", name=name)
            if not (self.root / name).is_file():
                return set(since), t("doubt_deleted", name=name)
        for config in ("pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg"):
            if (self.path / config).is_file() and PLUGIN_OPTION.search((self.path / config).read_text(encoding="utf-8-sig")):
                return set(since), t("doubt_dynamic", name=config)
        names = self.modules([path for path in inputs(self.path, self.exclude) if path.suffix == ".py"])
        known, reached, selected = {}, set(), set()
        for suite in self.suites():
            closure = self.closure(suite, names, known)
            if closure is None:
                return set(since), t("doubt_dynamic", name=suite)
            relative = {os.path.relpath(path, self.root).replace(os.sep, "/") for path in closure}
            reached |= relative
            if suite in since and relative & set(moved[suite]):
                selected.add(suite)
        for name in everything:
            if name not in reached:
                return set(since), t("doubt_unknown", name=name)

        return selected, ""

    def python(self):
        folders = [self.path / ".venv"]
        if os.environ.get("VIRTUAL_ENV"):
            folders.append(Path(os.environ["VIRTUAL_ENV"]))
        for folder in folders:
            for local in (folder / "Scripts" / "python.exe", folder / "bin" / "python"):
                if local.is_file():
                    return str(local)
        if importlib.util.find_spec("pytest"):
            return sys.executable
        for name in ("python3", "python"):
            found = shutil.which(name)
            if found and "WindowsApps" not in found:
                return found
        raise Infra(t("no_python", folder=self.path))

    def selects(self, suite, part, name):
        wanted = part.replace("::", ".")

        return name == wanted or name.startswith((wanted + ".", wanted + "["))

    def run(self, jobs, waiter):
        whole = {suite for suite, part in jobs if not part}
        targets = [suite if not part else f"{suite}::{part.replace('.', '::')}" for suite, part in jobs
                   if not part or suite not in whole]
        if sum(map(len, targets)) > COMMAND_ROOM and set(self.suites()) <= whole:
            targets = []
        interpreter = self.python()
        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder) / "report.xml"
            command = [interpreter, "-m", "pytest", *targets, "-q", "-p", "no:cacheprovider", f"--rootdir={self.path}",
                       f"--junitxml={report}", "-o", "junit_family=xunit2"]
            environment = self.environment()
            try:
                code, out, err = system.spawn(command, self.path, self.limit, screen.tick, env=environment)
                if not report.is_file():
                    if broken_import(out + err):
                        raise BuildFailed([out[-900:] + err[-900:]])
                    raise Infra(t("no_report", code=code, output=out[-800:] + err[-800:]))
                tree = ElementTree.parse(report).getroot()
            except Infra as error:
                return {job: {"infra": str(error)} for job in jobs}
        if code == 2:
            raise BuildFailed([f"{item.get('classname') or item.get('name')}: {(found.text or '').strip()[-900:]}"
                               for item in tree.iter("testcase") for found in item.findall("error")] or [out[-900:]])
        if code not in (0, 1):
            return {job: {"infra": t("pytest_code", code=code, output=out[-800:] + err[-800:])} for job in jobs}
        results, owned = {}, set()
        for suite, part in jobs:
            module = re.sub(r"\.py$", "", suite.replace("/", "."))
            cases = []
            for item in tree.iter("testcase"):
                owner = item.get("classname", "")
                if owner != module and not owner.startswith(module + "."):
                    continue
                owned.add(item)
                name = f"{owner[len(module) + 1:]}.{item.get('name')}".lstrip(".")
                wrong = item.findall("failure") + item.findall("error")
                status = "Failed" if wrong else "Skipped" if item.findall("skipped") else "Passed"
                message = "\n".join(f"{found.get('message', '')}" for found in wrong)
                cases.append(case(name, status, message, float(item.get("time", 0))))
            results[(suite, part)] = {"cases": cases, "seconds": sum(found["seconds"] for found in cases)}
        strays = []
        for item in tree.iter("testcase"):
            wrong = item.findall("failure") + item.findall("error")
            if item not in owned and wrong:
                name = f"{item.get('classname', '')}.{item.get('name')}".lstrip(".")
                strays.append(dict(case(name, "Failed", "\n".join(found.get("message", "") for found in wrong)), stray=True))
        for result in results.values():
            result["cases"] = result["cases"] + strays
        if code == 1 and not any(found["status"] == "Failed" for result in results.values() for found in result["cases"]):
            return {job: {"infra": t("pytest_code", code=code, output=out[-800:] + err[-800:])} for job in jobs}

        return results
