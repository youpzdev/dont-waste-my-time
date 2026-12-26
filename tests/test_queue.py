import json
import os
import signal
import sys
import time

from dwmt.files import remove


def test_five_requests_merge_into_one_run(box):
    lock = box.lock()
    filters = ["ATests", "BTests", "CTests", "ATests", "BTests.One"]
    started = [box.start("draft", f"worker{number}", name) for number, name in enumerate(filters)]
    box.until(lambda: len(box.queued()) == 5, "5 requests queued")
    remove(lock)
    for process, name in zip(started, filters):
        code, out = box.finish(process)
        assert code == 0, out
        assert f"PlayMode/{name}: total {1 if '.' in name else 2}," in out
    assert len(box.log("recompile")) == 1
    assert box.runs() == ["ATests,BTests,CTests"]
    entries = box.journal()
    assert (len(entries), len({entry["batch"] for entry in entries})) == (5, 1)
    code, out = box.run("stats")
    assert "5 request(s), 1 run(s), merged 4" in out


def test_leader_death_hands_the_queue_over(box):
    lock = box.lock()
    box.set(hold=True)
    started = [box.start("draft", f"worker{number}", name) for number, name in enumerate(["ATests", "BTests", "CTests"])]
    box.until(lambda: len(box.queued()) == 3, "3 requests")
    remove(lock)
    box.until(lambda: box.log("run"), "run started")
    holder = int(lock.read_text(encoding="utf-8").split()[0])
    os.kill(holder, signal.SIGTERM if os.name == "nt" else signal.SIGKILL)
    box.set(hold=False)
    box.release()
    outcomes = [box.finish(process) for process in started]
    alive = [(code, out) for code, out in outcomes if "total 2," in out]
    assert [code for code, out in alive] == [0, 0], outcomes
    assert "removed the lock of a dead process" in "".join(out for code, out in alive)
    assert box.queued() == []


def test_dead_requester_is_dropped(box):
    lock = box.lock()
    dead = box.start("draft", "dead", "ATests")
    box.until(lambda: len(box.queued()) == 1, "first request")
    dead.kill()
    dead.wait()
    live = box.start("draft", "live", "BTests")
    box.until(lambda: len(box.queued()) == 2, "second request")
    remove(lock)
    code, out = box.finish(live)
    assert code == 0, out
    assert "request from dead dropped" in out
    assert box.runs() == ["BTests"]
    assert box.queued() == []


def test_bloated_editor_is_restarted_only_when_nothing_is_unsaved(box):
    (box.root / "dwmt.json").write_text(json.dumps({"stack": "unity", "path": "unity", "restart": 12}), encoding="utf-8")
    log = box.path / "unity.log"
    log.write_text("Domain Reload Profiling: 1800ms\n", encoding="utf-8")
    box.run("draft", "worker", "ATests")
    assert box.log("window") == []
    log.write_text("Domain Reload Profiling: 1800ms\nDomain Reload Profiling: 44000ms\n", encoding="utf-8")
    box.set(unsaved=2)
    code, out = box.run("draft", "worker", "BTests")
    assert (code, box.log("window")) == (0, []), out
    assert "unsaved objects: 2" in out
    box.set(unsaved=0)
    code, out = box.run("draft", "worker", "CTests")
    assert (code, box.log("window")) == (0, ["window close", "window open"]), out


def test_foreign_play_mode_is_left_alone(box):
    box.set(playMode="playing")
    process = box.start("draft", "worker", "ATests")
    box.until(lambda: len(box.log("play_mode")) >= 3 and "not started by dwmt" in box.output(), "dwmt polls and says it waits")
    assert process.poll() is None
    assert [line for line in box.log() if line != "play_mode"] == []
    box.set(playMode="stopped")
    code, out = box.finish(process)
    assert code == 0, out
    assert "not started by dwmt" in out


def test_stale_marker_counts_as_foreign(box):
    box.run("draft", "worker", "ATests")
    state = box.state()
    temp = box.root / "unity" / "Temp"
    (state / "ours.json").write_text(json.dumps({"run": "dead-run"}), encoding="utf-8")
    (temp / "pipeline_test_request.json").write_text(json.dumps({"id": "dead-run"}), encoding="utf-8")
    box.set(playMode="playing")
    code, out = box.run("draft", "worker", "BTests", "--wait", "8")
    assert code == 3 and "not started by dwmt" in out, out
    (box.root / "unity" / "Assets" / "InitTestScene1.unity").write_text("", encoding="utf-8")
    code, out = box.run("draft", "worker", "BTests", "--wait", "6")
    assert code == 3 and "our own run" in out, out
    assert [line for line in box.log() if "playmode" in line or "cancel" in line] == []


def test_red_result_is_cached_and_again_is_limited(box):
    box.set(fail=["ATests.Two"])
    code, out = box.run("draft", "worker", "ATests")
    assert code == 1 and "ATests.Two: expected 12, got 11" in out, out
    code, out = box.run("draft", "worker", "ATests")
    assert code == 1 and "cached from" in out and "ATests.Two: expected 12, got 11" in out, out
    assert (len(box.runs()), len(box.log("recompile"))) == (1, 1)
    for number in (2, 3):
        code, out = box.run("draft", "worker", "ATests", "--again", "flaky")
        assert (code, len(box.runs())) == (1, number), out
    code, out = box.run("draft", "worker", "ATests", "--again", "flaky")
    assert (code, len(box.runs())) == (1, 3), out
    assert "used 2 of 2 times" in out
    (box.root / "unity" / "Assets" / "Scripts" / "A.cs").write_text("class ThingA { int x; }\n", encoding="utf-8")
    box.set(fail=[])
    code, out = box.run("draft", "worker", "ATests")
    assert (code, len(box.runs())) == (0, 4), out


def test_build_error_reaches_every_requester(box):
    lock = box.lock()
    box.set(errors=[{"file": "Assets/Scripts/A.cs", "line": 7, "message": "CS1002: ; expected"}])
    started = [box.start("draft", f"worker{number}", name) for number, name in enumerate(["ATests", "BTests", "CTests"])]
    box.until(lambda: len(box.queued()) == 3, "3 requests")
    remove(lock)
    for process in started:
        code, out = box.finish(process)
        assert code == 2, out
        assert "Assets/Scripts/A.cs:7: CS1002" in out
    assert (len(box.log("recompile")), box.runs()) == (1, [])


def test_third_heavy_run_waits_for_a_slot(box):
    box.set(hold=True)
    roots = [box.root, box.project("second"), box.project("third")]
    started = [box.start("draft", "worker", "ATests", root=root) for root in roots]
    busy = "both heavy run slots are busy"
    box.until(lambda: len(box.runs()) > 2 or (len(box.runs()) == 2 and busy in box.output()),
              "two runs inside and the third one waiting")
    assert len(box.runs()) == 2 and busy in box.output(), box.log()
    box.set(hold=False)
    box.release()
    outcomes = [box.finish(process) for process in started]
    assert [code for code, out in outcomes] == [0, 0, 0], outcomes
    assert len(box.runs()) == 3


def test_low_memory_waits(box):
    (box.root / "dwmt.json").write_text(json.dumps({"stack": "unity", "path": "unity", "min_free_mb": 10 ** 9}),
                                        encoding="utf-8")
    code, out = box.run("draft", "worker", "ATests", "--wait", "3")
    assert code == 3 and "1000000000 MB required" in out, out
    assert box.runs() == []


def test_final_runs_everything_after_any_change_and_draft_refuses(box):
    code, out = box.run("final", "lead")
    assert (code, box.runs()) == (0, ["*"]), out
    assert "PlayMode/ETests: total 2," in out
    code, out = box.run("final", "lead")
    assert (code, len(box.runs()), len(box.log("recompile"))) == (0, 1, 1), out
    (box.root / "unity" / "Assets" / "Scripts" / "C.cs").write_text("class ThingC { int x; }\n", encoding="utf-8")
    code, out = box.run("final", "lead")
    assert (code, box.runs()) == (0, ["*", "*"]), out
    for argv, part in ((["draft", "a"], "needs a filter"),
                       (["draft", "a", "ATests", "BTests", "CTests", "DTests"], "at most 3"),
                       (["draft", "a", "Nope"], "no suite matches")):
        code, out = box.run(*argv)
        assert code == 3 and part in out, out


def test_script_runs_under_the_lock(box):
    code, out = box.run("script", "shots", "--", sys.executable, "-c", "print('frame taken')")
    assert (code, len(box.log("recompile"))) == (0, 1), out
    assert "frame taken" in out
    code, out = box.run("script", "shots", "--", sys.executable, "-c", "raise SystemExit(5)")
    assert code == 1 and "code 5" in out, out
    assert not (box.root / "other" / "editor.lock").exists()


def test_recompile_is_skipped_until_a_source_changes(box):
    box.run("draft", "worker", "ATests")
    code, out = box.run("draft", "worker", "BTests")
    assert (code, len(box.log("recompile"))) == (0, 1), out
    assert "not recompiling" in out
    (box.root / "unity" / "Assets" / "Scripts" / "B.cs").write_text("class ThingB { int x; }\n", encoding="utf-8")
    code, out = box.run("draft", "worker", "BTests")
    assert (code, len(box.log("recompile"))) == (0, 2), out


def test_unchanged_run_needs_no_status_calls(box):
    box.run("draft", "worker", "ATests")
    before = len(box.log())
    box.run("draft", "worker", "BTests")
    assert box.log()[before:] == ["run game PlayMode BTests", "end game"]


def test_redirected_output_has_no_control_codes(box):
    code, out = box.run("draft", "worker", "ATests")
    assert "\x1b" not in out and "\r" not in out.replace("\r\n", "\n")
    assert "worker leads | 1 merged | tests unity" in out


def test_russian_on_request(box):
    code, out = box.run("draft", "worker", "ATests", DWMT_LANG="ru")
    assert "PlayMode/ATests: всего 2, прошло 2" in out, out


def test_stats_count_only_what_did_not_run(box):
    box.run("draft", "worker", "ATests")
    box.run("draft", "worker", "ATests")
    entries = box.journal()
    assert [entry["saved_cache"] for entry in entries] == [0, 1.0]
    assert [entry["skipped_builds"] for entry in entries] == [0, 0]
    code, out = box.run("stats")
    assert code == 0 and "1 suite result(s) from cache" in out and "#" in out, out


def test_doctor_reports_reload_and_play_mode_setting(box):
    (box.path / "unity.log").write_text("Domain Reload Profiling: 44000ms\n", encoding="utf-8")
    code, out = box.run("doctor")
    assert code == 0 and "takes 44.0 s" in out and "every Play Mode entry reloads the domain" in out, out


def test_cached_answer_does_not_wait_for_the_lock(box):
    box.run("draft", "worker", "ATests")
    box.lock()
    code, out = box.run("draft", "worker", "ATests", "--wait", "3")
    assert code == 0 and "cached from" in out, out


def test_waiting_is_recorded_by_cause(box):
    box.set(playMode="playing")
    lock = box.lock()
    started = [box.start("draft", f"worker{number}", name) for number, name in enumerate(["ATests", "BTests"])]
    box.until(lambda: len(box.queued()) == 2, "both queued")
    remove(lock)
    box.until(lambda: "not started by dwmt" in box.output(), "leader sees someone playing")
    time.sleep(4)
    box.set(playMode="stopped")
    assert [box.finish(process)[0] for process in started] == [0, 0], box.output()
    spent = [sum(end - start for start, end in entry["waits"].get("play", [])) for entry in box.journal()]
    assert min(spent) >= 3 and len({entry["batch"] for entry in box.journal()}) == 1, (spent, box.journal())
    assert all(entry["build"] < min(spent) for entry in box.journal()), box.journal()
    code, out = box.run("stats")
    line = next(line for line in out.splitlines() if "someone is playing" in line)
    assert "0.0 min on the clock" not in line and "#" in line, out
