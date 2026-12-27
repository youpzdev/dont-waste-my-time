import json
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from apps import put
from dwmt.stacks import unity


def abandoned(box):
    box.run("draft", "w", "ATests")
    (box.state() / "ours.json").write_text(json.dumps({"run": "killed"}), encoding="utf-8")
    (box.root / "unity" / "Temp" / "pipeline_test_request.json").write_text(json.dumps({"id": "killed"}), encoding="utf-8")
    (box.root / "unity" / "Assets" / "InitTestScene1.unity").write_text("", encoding="utf-8")
    box.set(playMode="playing")


def test_play_mode_after_a_killed_run_is_never_stopped(box):
    put(box.root, "dwmt.json", json.dumps({"stack": "unity", "path": "unity", "limit": 4}))
    abandoned(box)
    code, out = box.run("draft", "w", "BTests", "--wait", "9")
    assert code == 3 and "stop Play Mode yourself" in out, out
    assert [line for line in box.log() if "playmode stop" in line or "cancel" in line] == [], out


def bloated(box):
    put(box.root, "dwmt.json", json.dumps({"stack": "unity", "path": "unity", "restart": 12}))
    (box.path / "unity.log").write_text("Domain Reload Profiling: 44000ms\n", encoding="utf-8")


def test_play_pressed_before_restart_is_respected(box):
    bloated(box)
    box.set(delays={"cli": 1})
    process = box.start("draft", "w", "ATests")
    box.until(lambda: box.log("unsaved"), "unsaved check")
    box.set(playMode="playing")
    box.until(lambda: "it is in Play Mode, not restarting" in box.output() or box.log("window"), "restart decision")
    process.kill()
    assert box.log("window") == [], f"editor was closed during Play Mode: {box.log()}"


def test_unreadable_unsaved_state_is_not_restarted(box):
    bloated(box)
    box.set(unsaved="boom")
    code, out = box.run("draft", "w", "ATests")
    assert box.log("window") == [] and "unsaved objects: boom" in out, out


def test_unsaved_check_looks_at_every_dirty_asset():
    from dwmt.stacks.unity import UNSAVED

    assert "FindObjectsOfTypeAll<UnityEngine.Object>" in UNSAVED and "PipelineTestRunner" not in UNSAVED


def test_edit_during_recompile_is_not_cached_as_tested(box):
    box.set(delays={"recompile": 3})
    process = box.start("draft", "w", "ATests")
    box.until(lambda: box.log("recompile"), "recompile")
    (box.root / "unity" / "Assets" / "Scripts" / "A.cs").write_text("class ThingA { int changed; }\n", encoding="utf-8")
    code, out = box.finish(process)
    assert code == 0 and "rebuilding before the tests" in out and "Assets/Scripts/A.cs" in out, out
    assert (len(box.runs()), len(box.log("recompile"))) == (1, 2), box.log()


def test_editor_that_answers_garbage_for_a_while_does_not_lose_the_run(box):
    box.set(glitch={"status": 6})
    code, out = box.run("draft", "w", "ATests")
    assert (code, box.runs(), len(box.log("glitch"))) == (0, ["ATests"], 6), out


def test_missing_pipeline_is_waited_for_while_the_editor_is_open(box):
    put(box.root / "unity", "Temp/UnityLockfile", "")
    box.set(glitch={"status": 6}, glitch_text="Не найден экземпляр Pipeline")
    code, out = box.run("draft", "w", "ATests")
    assert (code, box.runs()) == (0, ["ATests"]), out


def test_missing_pipeline_is_reported_at_once_when_the_editor_is_closed(box):
    box.set(glitch={"status": 1}, glitch_text="Не найден экземпляр Pipeline")
    code, out = box.run("draft", "w", "ATests")
    assert (code, box.runs()) == (3, []) and "Не найден экземпляр Pipeline" in out, out


def test_other_editor_errors_are_not_repeated(box):
    box.set(glitch={"status": 1}, glitch_text="Unknown command")
    code, out = box.run("draft", "w", "ATests")
    assert (code, box.runs()) == (3, []) and "Unknown command" in out, out


def test_garbage_instead_of_a_start_is_repeated(box):
    box.set(glitch={"start": 2})
    code, out = box.run("draft", "w", "ATests")
    assert (code, box.runs()) == (0, ["ATests"]), out


def test_run_that_started_behind_a_garbage_reply_is_not_started_twice(box):
    box.set(glitch={"reply": 1})
    code, out = box.run("draft", "w", "ATests")
    assert (code, box.runs()) == (0, ["ATests"]), out


def test_bare_bad_request_is_waited_out(box):
    box.set(glitch={"status": 6}, glitch_text="Pipeline server returned 400 Bad Request: HTTP 400: Bad Request")
    code, out = box.run("draft", "w", "ATests")
    assert (code, box.runs(), len(box.log("glitch"))) == (0, ["ATests"], 6), out


def test_explained_bad_request_is_not_repeated(box):
    box.set(glitch={"status": 1}, glitch_text="Pipeline server returned 400 Bad Request: Command Not Found.")
    code, out = box.run("draft", "w", "ATests")
    assert (code, box.runs()) == (3, []) and "Command Not Found" in out, out


def test_start_that_the_editor_runs_late_is_not_doubled(box):
    box.set(glitch={"late": 1})
    code, out = box.run("draft", "w", "ATests")
    time.sleep(4)
    assert (code, box.runs()) == (0, ["ATests"]), out


def test_call_that_hung_until_the_timeout_is_repeated(monkeypatch, tmp_path):
    clock, calls = [1000.0], []

    def run(command, **options):
        calls.append(command)
        if len(calls) == 1:
            clock[0] += options["timeout"]
            raise subprocess.TimeoutExpired(command, options["timeout"])
        return SimpleNamespace(stdout=json.dumps({"success": True, "data": {"result": "fine"}, "errors": []}))

    monkeypatch.setattr(unity.subprocess, "run", run)
    monkeypatch.setattr(unity, "time", SimpleNamespace(time=lambda: clock[0], sleep=lambda seconds: None))
    stack = object.__new__(unity.Unity)
    stack.path = tmp_path
    stack.cli = lambda: ["unity"]
    assert (stack.command("editor.status"), len(calls)) == ("fine", 2)


@pytest.mark.parametrize("console, expected", [
    (["Assets\\A.cs(1,2): error CS0103: The name 'Missing' does not exist", "NullReferenceException: old noise"],
     ["Assets\\A.cs(1,2): error CS0103"]),
    (["NullReferenceException: old noise"], ["Scripts still have compile errors"])], ids=["listed", "not listed"])
def test_errors_left_from_an_earlier_build_are_a_build_failure(box, console, expected):
    box.set(console=console)
    code, out = box.run("draft", "w", "ATests")
    assert (code, box.runs(), len(box.log("recompile"))) == (2, [], 1), f"got {code}, {box.log()}:\n{out}"
    assert all(text in out for text in expected) and "old noise" not in out, out


def test_script_that_closes_the_editor_keeps_its_own_code(box):
    close = ("import json, pathlib, sys; path = pathlib.Path(sys.argv[1]); data = json.loads(path.read_text()); "
             "data.update(glitch={'status': 99}, glitch_text='Pipeline instance not found'); path.write_text(json.dumps(data))")
    code, out = box.run("script", "w", "--", sys.executable, "-c", close, str(box.path / "editor.json"))
    assert code == 0 and "Pipeline instance not found" in out, f"expected 0, got {code}:\n{out}"
    assert box.journal()[-1]["code"] == 0
