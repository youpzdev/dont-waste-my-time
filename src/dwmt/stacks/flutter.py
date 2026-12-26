import json
import os
import re
from pathlib import Path

from dwmt import system
from dwmt.errors import BuildFailed, Infra
from dwmt.files import inputs, manifest
from dwmt.messages import t
from dwmt.output import screen
from dwmt.stacks.base import Stack, case


class Flutter(Stack):
    name = "flutter"
    tool = "flutter"
    min_free_mb = 8192

    def suites(self):
        return sorted(path.relative_to(self.path).as_posix() for path in (self.path / "test").rglob("*_test.dart"))

    def manifests(self, suites):
        pubspec = (self.path / "pubspec.yaml").read_text(encoding="utf-8-sig")
        package = re.search(r"^name:\s*(\w+)", pubspec, re.M)
        common = [path for path in (self.path / "pubspec.yaml", self.path / "pubspec.lock") if path.is_file()]
        common += [path for path in inputs(self.path / "test", self.exclude) if path.suffix != ".dart" or path.name == "flutter_test_config.dart"]
        common += list(inputs(self.path / "assets", self.exclude))
        for local in re.findall(r"^\s+path:\s*['\"]?([^'\"\r\n#]+)", pubspec, re.M):
            common += list(inputs(self.path / local.strip(), self.exclude, {".dart_tool"}))
        result = {}
        for suite in suites:
            found, queue = set(), [self.path / suite]
            while queue:
                current = queue.pop()
                if current in found or not current.is_file():
                    continue
                found.add(current)
                text = current.read_text(encoding="utf-8-sig")
                for statement in re.findall(r"^\s*(?:import|export|part)\s[^;]*;", text, re.M):
                    for target in re.findall(r"['\"]([^'\"]+)['\"]", statement):
                        if package and target.startswith(f"package:{package[1]}/"):
                            queue.append(self.path / "lib" / target.split("/", 1)[1])
                        elif ":" not in target and target.endswith(".dart"):
                            queue.append(Path(os.path.normpath(current.parent / target)))
            result[suite] = dict(manifest(self.path, found | set(common)), **self.watched())

        return result

    def concurrency(self):
        if "concurrency" in self.options:
            return self.options["concurrency"]

        return max(1, min((os.cpu_count() or 2) // 2, system.free_mb() // 2048))

    def run(self, jobs, waiter):
        pubspec = (self.path / "pubspec.yaml").read_text(encoding="utf-8-sig")
        tool = "flutter" if re.search(r"sdk:\s*flutter", pubspec) else "dart"
        groups = {}
        for suite, part in jobs:
            groups.setdefault(part, []).append(suite)
        results = {}
        for part, suites in groups.items():
            command = [tool, "test", "--reporter", "json", f"--concurrency={self.concurrency()}"]
            if part:
                command += ["--plain-name", part]
            try:
                results.update({(suite, part): outcome for suite, outcome in self.call(command + suites, suites).items()})
            except Infra as error:
                results.update({(suite, part): {"infra": str(error)} for suite in suites})

        return results

    def call(self, command, suites):
        code, out, err = system.spawn(command, self.path, self.limit, screen.tick)
        files, tests, errors, cases, done = {}, {}, {}, {suite: [] for suite in suites}, False
        broken = []
        for line in out.splitlines():
            if not line.startswith("{"):
                continue
            event = json.loads(line)
            kind = event.get("type")
            if kind == "suite":
                path = Path(event["suite"]["path"])
                files[event["suite"]["id"]] = Path(os.path.relpath(self.path / path, self.path)).as_posix()
            elif kind == "testStart":
                tests[event["test"]["id"]] = dict(event["test"], began=event.get("time", 0))
            elif kind == "error":
                errors.setdefault(event["testID"], []).append(event["error"])
            elif kind == "testDone":
                test = tests[event["testID"]]
                message = "\n".join(errors.get(event["testID"], []))
                if test["name"].startswith("loading ") and event["result"] != "success":
                    broken.append(f"{files[test['suiteID']]}: {message}")
                elif not event.get("hidden"):
                    status = "Skipped" if event.get("skipped") else "Passed" if event["result"] == "success" else "Failed"
                    spent = (event.get("time", 0) - test["began"]) / 1000
                    cases[files[test["suiteID"]]].append(case(test["name"], status, message, spent))
            elif kind == "done":
                done = True
        if broken:
            raise BuildFailed(broken)
        if not done:
            raise Infra(t("no_done", command=" ".join(command), code=code, output=out[-600:] + err[-600:]))

        return {suite: {"cases": found, "seconds": sum(item["seconds"] for item in found)} for suite, found in cases.items()}
