import os
import subprocess
import sys
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent / "src"
CHECK = "def test_a():\n    assert VALUE == 1\n"


def put(root, name, text):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def dwmt(tmp, *argv, **extra):
    env = dict(os.environ, PYTHONPATH=str(SOURCE), DWMT_HOME=str(tmp / "home"), DWMT_LANG="en", PYTHONUTF8="1")
    env.pop("VIRTUAL_ENV", None)
    env.update(extra)
    done = subprocess.run([sys.executable, "-m", "dwmt", *argv, "--root", str(tmp / "app")], env=env,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)

    return done.returncode, done.stdout + done.stderr


def stale(tmp, files, change, config=None, **extra):
    app = tmp / "app"
    put(app, "pytest.ini", "[pytest]\npythonpath = .\n")
    if config:
        put(app, "dwmt.json", config)
    for name, text in files.items():
        put(app, name, text)
    code, out = dwmt(tmp, "draft", "w", "test_x")
    assert code == 0, out
    if change:
        put(app, *change)
    code, out = dwmt(tmp, "draft", "w", "test_x", **extra)
    assert code == 1, f"expected exit 1 (test must fail now), got {code}:\n{out}"
