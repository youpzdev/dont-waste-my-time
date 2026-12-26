import json
import os
import sys
from pathlib import Path

import pytest

from dwmt import system
from dwmt.files import fingerprint, read_json
from dwmt.stacks.flutter import Flutter
from dwmt.stacks.unity import Unity


def test_pytest_reruns_only_files_that_import_the_change(box):
    root = box.path / "py"
    (root / "pkg").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "pyproject.toml").write_text("[tool.pytest.ini_options]\npythonpath = ['.']\n", encoding="utf-8")
    (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    for name in ("alpha", "beta"):
        (root / "pkg" / f"{name}.py").write_text("VALUE = 1\n", encoding="utf-8")
        (root / "tests" / f"test_{name}.py").write_text(
            f"from pkg import {name}\n\n\ndef test_value():\n    assert {name}.VALUE == 1\n", encoding="utf-8")
    code, out = box.finish(box.start("final", "lead", root=root))
    assert code == 0 and "tests/test_beta.py: total 1," in out, out
    (root / "pkg" / "alpha.py").write_text("VALUE = 1\nOTHER = 2\n", encoding="utf-8")
    code, out = box.finish(box.start("draft", "lead", "--affected", root=root))
    assert code == 0 and "tests/test_alpha.py: total 1," in out and "test_beta.py: total" not in out, out
    assert "since their last green run (1): tests/test_beta.py" in out, out
    code, out = box.finish(box.start("final", "lead", root=root))
    assert "tests/test_beta.py: total 1," in out and "test_beta.py: total 1, passed 1, failed 0, skipped 0, " in out, out
    assert "cached" not in out.split("test_beta.py:")[1].splitlines()[0], out


def test_flutter_gets_one_process_with_concurrency(box):
    root = box.path / "app"
    (root / "test").mkdir(parents=True)
    (root / "pubspec.yaml").write_text("name: app\ndependencies:\n  flutter:\n    sdk: flutter\n", encoding="utf-8")
    for name in ("one", "two"):
        (root / "test" / f"{name}_test.dart").write_text("void main() {}\n", encoding="utf-8")
    (root / "dwmt.json").write_text(json.dumps({"stack": "flutter", "min_free_mb": 0, "concurrency": 3}), encoding="utf-8")
    events = []
    for number, name in enumerate(("one", "two")):
        events += [{"type": "suite", "suite": {"id": number, "path": f"test/{name}_test.dart"}},
                   {"type": "testStart", "test": {"id": number, "name": "works", "suiteID": number}, "time": 0},
                   {"type": "testDone", "testID": number, "result": "success", "time": 1500}]
    events.append({"type": "done", "time": 2000})
    tools = box.path / "bin"
    tools.mkdir()
    script = tools / "fake.py"
    script.write_text("import sys\nfrom pathlib import Path\n"
                      f"Path({str(box.path / 'calls.txt')!r}).open('a').write(' '.join(sys.argv[1:]) + '\\n')\n"
                      f"print({chr(10).join(json.dumps(event) for event in events)!r})\n", encoding="utf-8")
    if os.name == "nt":
        (tools / "flutter.cmd").write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="utf-8")
    else:
        (tools / "flutter").write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
        (tools / "flutter").chmod(0o755)
    path = str(tools) + os.pathsep + os.environ["PATH"]
    code, out = box.finish(box.start("final", "lead", root=root, PATH=path))
    assert code == 0 and "test/two_test.dart: total 1, passed 1" in out and "1.5 s" in out, out
    calls = (box.path / "calls.txt").read_text().splitlines()
    assert calls == ["test --reporter json --concurrency=3 test/one_test.dart test/two_test.dart"]


def test_process_and_memory_probes():
    assert system.process_started(os.getpid()) == system.process_started(os.getpid()) != 0
    assert system.process_started(2 ** 22 - 3) == 0
    assert system.free_mb() > 0


def test_pytest_runs_failed_first_then_fastest(box):
    root = box.path / "py"
    (root / "tests").mkdir(parents=True)
    (root / "pyproject.toml").write_text("[project]\nname = 'x'\nversion = '1'\n", encoding="utf-8")
    log = (box.path / "order.txt").as_posix()
    body = "import time\n\n\ndef test_value():\n    open(r'{log}', 'a').write('{name} ')\n    time.sleep({wait})\n    assert {ok}\n"
    for name, wait, ok in (("a_slow", 0.6, True), ("b_fast", 0, True), ("c_red", 0.3, False)):
        (root / "tests" / f"test_{name}.py").write_text(body.format(log=log, name=name, wait=wait, ok=ok), encoding="utf-8")
    box.finish(box.start("final", "lead", root=root))
    (root / "tests" / "extra.txt").write_text("changed", encoding="utf-8")
    box.finish(box.start("final", "lead", root=root))
    assert (box.path / "order.txt").read_text().split()[3:] == ["c_red", "b_fast", "a_slow"]


def test_a_briefly_busy_file_is_read_not_taken_for_missing(tmp_path, monkeypatch):
    target = tmp_path / "answer.json"
    target.write_text('{"code": 0}', encoding="utf-8")
    real, calls = Path.read_text, []

    def busy_once(path, *args, **kwargs):
        calls.append(path)
        if len(calls) == 1:
            raise PermissionError(32, "busy", str(path))

        return real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", busy_once)
    assert read_json(target) == {"code": 0}


@pytest.mark.parametrize("marker, stack", [("pubspec.yaml", Flutter), ("ProjectSettings/ProjectVersion.txt", Unity)])
def test_listed_variable_is_part_of_the_key(tmp_path, monkeypatch, marker, stack):
    path = tmp_path / marker
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("name: app\n", encoding="utf-8")
    made = stack(tmp_path, {})
    made.env = ["API_URL"]
    seen = []
    for value in (None, "", "good", "broken"):
        monkeypatch.delenv("API_URL", raising=False)
        if value is not None:
            monkeypatch.setenv("API_URL", value)
        seen.append(fingerprint(made.manifests({"suite"})["suite"]))
    assert len(set(seen)) == 4, seen


@pytest.mark.parametrize("name", ["test/output/golden.json", "assets/build/data.json", "local/env/value.dart"])
def test_flutter_folders_with_common_names_are_inputs(tmp_path, name):
    for path, text in (("pubspec.yaml", "name: app\ndependencies:\n  local:\n    path: local\n"), ("test/a_test.dart", ""), (name, "1")):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text, encoding="utf-8")
    found = Flutter(tmp_path, {}).manifests({"test/a_test.dart"})["test/a_test.dart"]
    assert name in found, sorted(found)
