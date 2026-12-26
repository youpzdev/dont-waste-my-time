import ast
import importlib.util
import os
import shutil
import sys
import tempfile
import warnings
import xml.etree.ElementTree as ElementTree
from pathlib import Path

from dwmt import system
from dwmt.errors import BuildFailed, Infra
from dwmt.files import digest, walk
from dwmt.messages import t
from dwmt.output import screen
from dwmt.stacks.base import Stack, case


class Pytest(Stack):
    name = "pytest"
    tool = "python"

    def suites(self):
        return sorted(path.relative_to(self.path).as_posix() for path in walk(self.path)
                      if path.suffix == ".py" and (path.name.startswith("test_") or path.stem.endswith("_test")))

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
                if called in ("import_module", "__import__", "spec_from_file_location", "run_path", "run_module"):
                    return None
        found = set()
        for name in wanted:
            pieces = name.split(".")
            for length in range(1, len(pieces) + 1):
                found |= names.get(".".join(pieces[:length]), set())

        return found

    def hashes(self, suites):
        inputs = [path for path in walk(self.path) if path.suffix not in (".pyc", ".md", ".log")
                  and path.name != "editor.lock"]
        sources = [path for path in inputs if path.suffix == ".py"]
        common = [path for path in inputs if path.suffix != ".py" or path.name == "conftest.py"]
        names = self.modules(sources)
        known = {}
        result = {}
        for suite in suites:
            found, queue = set(), [self.path / suite, *(path for path in common if path.name == "conftest.py")]
            while queue:
                current = queue.pop()
                if current in found:
                    continue
                found.add(current)
                if current not in known:
                    known[current] = self.imports(current, names)
                if known[current] is None:
                    found = set(sources)
                    break
                queue += known[current]
            result[suite] = digest(self.path, found | set(common))

        return result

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

    def run(self, jobs, waiter):
        whole = {suite for suite, part in jobs if not part}
        targets = [suite if not part else f"{suite}::{part.replace('.', '::')}" for suite, part in jobs
                   if not part or suite not in whole]
        interpreter = self.python()
        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder) / "report.xml"
            command = [interpreter, "-m", "pytest", *targets, "-q", "-p", "no:cacheprovider", f"--rootdir={self.path}",
                       f"--junitxml={report}", "-o", "junit_family=xunit2"]
            environment = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
            try:
                code, out, err = system.spawn(command, self.path, self.limit, screen.tick, env=environment)
                if not report.is_file():
                    raise Infra(t("no_report", code=code, output=out[-800:] + err[-800:]))
                tree = ElementTree.parse(report).getroot()
            except Infra as error:
                return {job: {"infra": str(error)} for job in jobs}
        if code == 2:
            raise BuildFailed([f"{item.get('classname') or item.get('name')}: {(found.text or '').strip()[-900:]}"
                               for item in tree.iter("testcase") for found in item.findall("error")] or [out[-900:]])
        if code not in (0, 1):
            return {job: {"infra": t("pytest_code", code=code, output=out[-800:] + err[-800:])} for job in jobs}
        results = {}
        for suite, part in jobs:
            module = suite[:-3].replace("/", ".")
            cases = []
            for item in tree.iter("testcase"):
                owner = item.get("classname", "")
                if owner != module and not owner.startswith(module + "."):
                    continue
                name = f"{owner[len(module) + 1:]}.{item.get('name')}".lstrip(".")
                wrong = item.findall("failure") + item.findall("error")
                status = "Failed" if wrong else "Skipped" if item.findall("skipped") else "Passed"
                message = "\n".join(f"{found.get('message', '')}" for found in wrong)
                cases.append(case(name, status, message, float(item.get("time", 0))))
            results[(suite, part)] = {"cases": cases, "seconds": sum(found["seconds"] for found in cases)}

        return results
