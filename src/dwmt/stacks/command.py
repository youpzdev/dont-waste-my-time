import json
import os
import tempfile
import time
import xml.etree.ElementTree as ElementTree
from pathlib import Path

from dwmt import system
from dwmt.errors import Infra
from dwmt.files import inputs, manifest, stamp
from dwmt.messages import t
from dwmt.output import screen
from dwmt.stacks.base import Stack, case

REPORT = "{report}"
TAIL_ROOM = 850


def tail(out, err):
    errors = err.strip()[-TAIL_ROOM // 2:]

    return "\n".join(filter(None, [out.strip()[len(errors) - TAIL_ROOM:], errors]))


def problems(element):
    return element.findall("failure") + element.findall("error")


def describe(found):
    return "\n".join(item.get("message") or (item.text or "").strip() for item in found)


def junit_cases(report):
    tree = ElementTree.parse(report).getroot()
    if tree.tag not in ("testsuites", "testsuite"):
        raise ValueError(f"root element is <{tree.tag}>, expected <testsuites> or <testsuite>")
    cases = []
    for item in tree.iter("testcase"):
        wrong = problems(item)
        idle = item.findall("skipped") or item.get("status") == "notrun" or item.get("result") in ("skipped", "suppressed")
        status = "Failed" if wrong else "Skipped" if idle else "Passed"
        name = ".".join(filter(None, [item.get("classname"), item.get("name")]))
        cases.append(case(name, status, describe(wrong), float(item.get("time", "0").replace(",", ""))))
    for group in (*tree.iter("testsuites"), *tree.iter("testsuite")):
        if problems(group):
            cases.append(case(group.get("name", group.tag), "Failed", describe(problems(group))))

    return cases


class Command(Stack):
    name = "command"

    def __init__(self, path, options):
        super().__init__(path, options)
        self.title = options["name"]
        program = options["run"][0]
        self.tool = str(path / program) if os.path.dirname(program) else program

    def label(self):
        return self.title

    def suites(self):
        return [self.title]

    def resolve(self, text):
        return (self.title, "") if text == self.title else None

    def files(self):
        ignored = [self.path / item for item in self.options.get("ignore", [])]

        return inputs(self.path, (*self.exclude, *ignored), {"node_modules"})

    def manifests(self, suites):
        found = manifest(self.path, self.files())
        found["<run>"] = json.dumps(self.options["run"])
        found.update(self.watched())

        return {suite: found for suite in suites}

    def stamp(self):
        return stamp(self.path, self.files())

    def run(self, jobs, waiter):
        try:
            result = self.execute()
        except Infra as error:
            result = {"infra": str(error)}

        return {job: result for job in jobs}

    def execute(self):
        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder) / "report.xml"
            wanted = any(REPORT in item for item in self.options["run"])
            command = [self.tool, *(item.replace(REPORT, str(report)) for item in self.options["run"][1:])]
            began = time.time()
            code, out, err = system.spawn(command, self.path, self.limit, screen.tick)
            seconds = time.time() - began
            if not wanted:
                message = f"{t('script_code', code=code)}\n{tail(out, err)}" if code else ""
                cases = [case(self.title, "Failed" if code else "Passed", message, seconds)]
                return {"cases": cases, "seconds": seconds}
            output = out[-800:] + err[-800:]
            if not report.is_file():
                raise Infra(t("command_report", name=self.title, code=code, output=output))
            try:
                cases = junit_cases(report)
            except (ElementTree.ParseError, ValueError, LookupError) as error:
                raise Infra(t("command_parse", name=self.title, error=error))
        if code and not any(found["status"] == "Failed" for found in cases):
            raise Infra(t("command_code", name=self.title, code=code, output=output))

        return {"cases": cases, "seconds": sum(found["seconds"] for found in cases)}
