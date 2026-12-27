import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from dwmt import system

box = Path(sys.argv[1])
args = sys.argv[2:]


def note(text):
    path = box / "editor.log"
    with system.mutex(path), path.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(text + "\n")


def state():
    for attempt in range(50):
        try:
            return json.loads((box / "editor.json").read_text(encoding="utf-8"))
        except (PermissionError, FileNotFoundError):
            time.sleep(0.05)
    raise RuntimeError("editor.json is busy")


def answer(data):
    print(json.dumps({"success": True, "data": data, "errors": []}))
    sys.exit(0)


def glitch(kind):
    log = box / "editor.log"
    seen = log.read_text(encoding="utf-8").splitlines().count(f"glitch {kind}") if log.exists() else 0
    if seen >= state().get("glitch", {}).get(kind, 0):
        return False
    note(f"glitch {kind}")

    return True


def fail(text=None):
    text = text or state().get("glitch_text", "Failed to execute command: Invalid response format from Pipeline server")
    print(json.dumps({"success": False, "data": None, "errors": [{"code": "COMMAND_FAILED", "message": text}]}, ensure_ascii=False))
    sys.exit(1)


time.sleep(state().get("delays", {}).get("cli", 0))
editor = state()
delays = editor.get("delays", {})
if args[0] in ("close", "open"):
    note(f"window {args[0]}")
    time.sleep(delays.get(args[0], 0))
    sys.exit(0)
project = Path(args[args.index("--project-path") + 1])
args = args[:args.index("--project-path")]
if args == ["command", "editor.status"]:
    if glitch("status"):
        fail()
    note("play_mode")
    answer({"result": {"playMode": editor["playMode"]}})
if args[0] == "status":
    note("status")
    time.sleep(delays.get("status", 0))
    answer({})
if args == ["command", "console.get", "--level", "error"]:
    note("console")
    answer({"result": {"entries": [{"level": "error", "message": text} for text in editor["console"]]}})
if args[0] == "recompile":
    note("recompile")
    if "console" in editor:
        fail("Pipeline server returned 400 Bad Request: Command Execution Failed. Scripts still have compile errors; "
             "nothing was recompiled. Read them with the console get command.")
    sources = sorted((project / "Assets").rglob("*.cs"))
    if editor.get("metas"):
        for source in sources:
            meta = source.with_name(source.name + ".meta")
            if not meta.exists():
                meta.write_text("guid\n", encoding="utf-8")
    code = "".join(source.read_text(encoding="utf-8") for source in sources)
    time.sleep(delays.get("recompile", 0))
    library = project / "Library" / "ScriptAssemblies" / "Game.dll"
    if editor.get("library", True) and not (library.exists() and library.read_text(encoding="utf-8") == code):
        library.parent.mkdir(parents=True, exist_ok=True)
        library.write_text(code, encoding="utf-8")
    if editor.get("churn"):
        (project / "Assets" / "Scripts" / "B.cs").write_text(f"class ThingB {{ int at{time.time_ns()}; }}\n", encoding="utf-8")
    answer({"status": "up_to_date", "errors": editor["errors"]})
if args[:2] != ["command", "eval"]:
    note(" ".join(args))
    answer({"result": {}})
code = args[2]
if "PipelineTestRunner" not in code:
    note("unsaved")
    answer({"result": editor.get("unsaved", 0)})
if os.environ.get("FAKE_LATE"):
    time.sleep(3)
elif glitch("late"):
    subprocess.Popen([sys.executable, *sys.argv], env=dict(os.environ, FAKE_LATE="1"),
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    fail()
session = box / "session"
run = re.search(r'\\"id\\":\\"([0-9a-f]+)', code)[1]
if "SessionState.GetString" in code and session.exists() and session.read_text(encoding="utf-8") == run:
    answer({"result": "started"})
if editor["playMode"] != "stopped":
    answer({"result": "playing"})
if glitch("start"):
    fail()
if "SessionState.SetString" in code:
    session.write_text(run, encoding="utf-8")
mode = re.search(r"TestMode\.(\w+), root", code)[1]
pattern = re.search(r'IsMatch\(test\.FullName, @"(.*?)"\)', code)[1]
tests = project / "Assets" / "Tests" / mode
names = [f"{path.stem}.{test}" for path in sorted(tests.glob("*.cs")) for test in ("One", "Two")]
chosen = [name for name in names if re.search(pattern, name)]
label = ",".join(sorted({name.split(".")[0] for name in chosen})) if pattern else "*"
note(f"run {project.parent.name} {mode} {label}")
if editor.get("hold"):
    give_up = time.time() + 120
    while not (box / "release").exists():
        if time.time() > give_up:
            sys.exit("held run was never released")
        time.sleep(0.05)
time.sleep(delays.get("enter", 0) + editor["delay"] + delays.get("test", 0) * len({name.split('.')[0] for name in chosen}))
note(f"end {project.parent.name}")
results = [{"fullName": name, "status": "Failed" if name in editor["fail"] else "Passed",
            "message": "expected 12, got 11" if name in editor["fail"] else None, "duration": 0.5} for name in chosen]
(project / "Temp").mkdir(exist_ok=True)
temp = project / "Temp" / f"status.{os.getpid()}.tmp"
temp.write_text(json.dumps({"id": run, "status": "completed", "duration": 0.5 * len(results), "results": results}),
                encoding="utf-8")
os.replace(temp, project / "Temp" / "pipeline_test_status.json")
if glitch("reply"):
    fail()
answer({"result": "started"})
