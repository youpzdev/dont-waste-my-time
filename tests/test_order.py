import json
import os
import sys
import time
from types import SimpleNamespace

from dwmt import system
from dwmt.files import remove
from dwmt.queue import Turn


def script(box, name):
    code = f"open({str(box.path / 'editor.log')!r}, 'a').write('script {name}' + chr(10))"

    return box.start("script", name, "--", sys.executable, "-c", code)


def order(box):
    return ["run" if line.startswith("run") else line for line in box.log() if line.startswith(("run", "script"))]


def ticket(box, born):
    assert box.run("draft", "w", "BTests")[0] == 0
    moment = time.time()
    name = f"{moment:.6f}-aaaaaa"
    path = box.state() / "queue" / f"{name}.json"
    path.write_text(json.dumps({"id": name, "who": "early", "kind": "script", "pid": os.getpid(), "born": born,
                                "time": moment}), encoding="utf-8")


def test_requests_run_in_the_order_they_came(box):
    lock = box.lock()
    started = []
    for number, suite in enumerate(("ATests", "BTests", "CTests", "DTests", "ETests"), 1):
        started.append(script(box, f"s{number}"))
        box.until(lambda: len(box.queued()) == len(started), f"{len(started)} queued")
        started.append(box.start("draft", f"d{number}", suite))
        box.until(lambda: len(box.queued()) == len(started), f"{len(started)} queued")
    remove(lock)
    answers = [box.finish(process, timeout=120) for process in started]
    assert [code for code, out in answers] == [0] * 10, answers
    assert order(box) == ["script s1", "run", "script s2", "script s3", "script s4", "script s5"], order(box)


def test_scripts_are_not_starved_by_a_stream_of_drafts(box):
    lock = box.lock()
    scripts = []
    for number in range(1, 6):
        scripts.append(script(box, f"s{number}"))
        box.until(lambda: len(box.queued()) == number, f"{number} queued")
    remove(lock)
    drafts = []
    while any(process.poll() is None for process in scripts) and len(drafts) < 12:
        source = box.root / "unity" / "Assets" / "Scripts" / "B.cs"
        source.write_text(f"class ThingB {{ int at{len(drafts)}; }}\n", encoding="utf-8")
        drafts.append(box.start("draft", f"d{len(drafts)}", "ABCDE"[len(drafts) % 5] + "Tests"))
        time.sleep(0.3)
    answers = [box.finish(process, timeout=120) for process in scripts + drafts]
    assert {code for code, out in answers} == {0}, answers
    assert order(box)[:5] == [f"script s{number}" for number in range(1, 6)], order(box)


def test_dead_request_does_not_hold_the_queue(box):
    ticket(box, "1")
    code, out = box.run("draft", "w", "ATests")
    assert code == 0 and "came earlier" not in out, out


def test_frozen_request_loses_its_turn(box):
    ticket(box, system.process_started(os.getpid()))
    began = time.time()
    code, out = box.run("draft", "w", "ATests")
    assert code == 0 and "early came earlier" in out and time.time() - began > 9, (time.time() - began, out)


def test_broken_file_in_the_queue_does_not_stop_everyone(box):
    assert box.run("draft", "w", "BTests")[0] == 0
    (box.state() / "queue" / "0.json").write_text("", encoding="utf-8")
    code, out = box.run("draft", "w", "ATests")
    assert code == 0 and "0.json.broken" in out, out


def test_frozen_draft_does_not_let_a_later_draft_pass_a_script(tmp_path):
    project = SimpleNamespace(queue=tmp_path / "queue", results=tmp_path / "results", lock=tmp_path / "lock")
    project.queue.mkdir()
    requests = [{"id": f"{number}", "who": who, "kind": kind, "environment": "one", "pid": os.getpid(),
                 "born": system.process_started(os.getpid())}
                for number, (who, kind) in enumerate((("frozen", "draft"), ("shot", "script"), ("late", "draft")))]
    for request in requests:
        (project.queue / f"{request['id']}.json").write_text(json.dumps(request), encoding="utf-8")
    waiter = SimpleNamespace(wait=lambda *args, **options: None)
    turns = [(request["who"], Turn(project, request)) for request in reversed(requests[1:])]
    first = next((who, step) for step in range(200) for who, turn in turns if turn.come(waiter))
    assert first[0] == "shot", first
