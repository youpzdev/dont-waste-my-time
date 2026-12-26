import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent / "src"


class Box:
    def __init__(self, path):
        self.path = path
        self.started = []
        self.editor = {"playMode": "stopped", "errors": [], "delay": 0, "fail": []}
        self.save()
        self.root = self.project("game")

    def project(self, name):
        root = self.path / name
        unity = root / "unity"
        for folder in ("ProjectSettings", "Packages", "Assets/Scripts", "Assets/Tests/EditMode", "Assets/Tests/PlayMode"):
            (unity / folder).mkdir(parents=True)
        (root / "other").mkdir()
        (root / "AGENTS.md").write_text("test\n", encoding="utf-8")
        (unity / "ProjectSettings" / "ProjectVersion.txt").write_text("6000\n", encoding="utf-8")
        for letter in "ABCDE":
            (unity / "Assets" / "Scripts" / f"{letter}.cs").write_text(f"class Thing{letter} {{ }}\n", encoding="utf-8")
            (unity / "Assets" / "Tests" / "PlayMode" / f"{letter}Tests.cs").write_text(
                f"class {letter}Tests {{ [Test] void One() {{ new Thing{letter}(); }} }}\n", encoding="utf-8")

        return root

    def save(self):
        temp = self.path / "editor.tmp"
        temp.write_text(json.dumps(self.editor), encoding="utf-8")
        for attempt in range(50):
            try:
                os.replace(temp, self.path / "editor.json")
                return
            except PermissionError:
                time.sleep(0.05)
        raise RuntimeError("editor.json is busy")

    def set(self, **values):
        self.editor.update(values)
        self.save()

    def release(self):
        (self.path / "release").write_text("", encoding="utf-8")

    def output(self):
        return "".join(process.out.read_text(encoding="utf-8", errors="replace") for process in self.started)

    def environment(self):
        fake = f'"{Path(sys.executable).as_posix()}" "{(HERE / "fake_unity.py").as_posix()}" "{self.path.as_posix()}"'

        return dict(os.environ, PYTHONUTF8="1", PYTHONPATH=str(SOURCE), DWMT_LANG="en", DWMT_HOME=str(self.path / "home"),
                    DWMT_UNITY_CLI=fake, DWMT_UNITY_LOG=str(self.path / "unity.log"))

    def start(self, *argv, root=None, **extra):
        out = self.path / f"out-{len(self.started)}.txt"
        stream = out.open("w", encoding="utf-8")
        cut = argv.index("--") if "--" in argv else len(argv)
        command = [sys.executable, "-m", "dwmt", *argv[:cut], "--root", str(root or self.root), *argv[cut:]]
        process = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT, env=dict(self.environment(), **extra))
        process.out, process.stream = out, stream
        self.started.append(process)

        return process

    def finish(self, process, timeout=90):
        code = process.wait(timeout)
        process.stream.close()

        return code, process.out.read_text(encoding="utf-8")

    def run(self, *argv, **extra):
        return self.finish(self.start(*argv, **extra))

    def log(self, prefix=""):
        path = self.path / "editor.log"
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []

        return [line for line in lines if line.startswith(prefix)]

    def runs(self):
        return [line.split()[-1] for line in self.log("run")]

    def lock(self):
        path = self.root / "other" / "editor.lock"
        path.write_text(f"{os.getpid()} neighbour", encoding="utf-8")

        return path

    def until(self, condition, what, timeout=45):
        end = time.time() + timeout
        while not condition():
            assert time.time() < end, f"not within {timeout} s: {what}; editor log {self.log()}"
            time.sleep(0.05)

    def queued(self):
        return list((self.path / "home" / "projects").glob("*/queue/*.json"))

    def journal(self):
        return [json.loads(line) for path in (self.path / "home" / "projects").glob("*/journal.jsonl")
                for line in path.read_text(encoding="utf-8").splitlines()]

    def state(self):
        return next((self.path / "home" / "projects").glob("game-*"))

    def close(self):
        for process in self.started:
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stream.close()
