import json
import os
import sys

from dwmt import system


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
    code, out = box.finish(box.start("final", "lead", root=root))
    assert code == 0 and "tests/test_alpha.py: total 1," in out and "test_beta" not in out, out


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
