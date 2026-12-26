import json
import os
import subprocess
import sys
import time

from dwmt import cli, queue, status, system
from dwmt.project import Project


def snapshot(*roots):
    found = {}
    for root in roots:
        for path in [root, *sorted(root.rglob("*"))]:
            if path.exists() and (os.name == "nt" or "guards" not in path.parts):
                info = path.stat()
                found[str(path)] = (info.st_size if path.is_file() else -1, info.st_mtime_ns if path.is_file() else 0)

    return found


def held(path, name, age=0, born=None, pid=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    pid = pid or os.getpid()
    path.write_text(f"{pid} {name} @{born or system.process_started(pid)}", encoding="utf-8")
    then = time.time() - age
    os.utime(path, (then, then))

    return path


def state_of(box, monkeypatch):
    monkeypatch.setenv("DWMT_HOME", str(box.path / "home"))

    return Project(box.root).state


def request(state, name, who, age=0, born=None, kind="final"):
    path = state / "queue" / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"id": name, "who": who, "kind": kind, "jobs": [], "pid": os.getpid(), "time": time.time() - age,
                                "born": born or system.process_started(os.getpid())}), encoding="utf-8")

    return path


def test_free_lock_creates_nothing(box):
    before = snapshot(box.path / "home", box.root)
    code, out = box.run("status")
    assert code == 0, out
    assert out.splitlines() == ["lock is free", "requests: 0",
                                "heavy run slots on this machine: 0 of 2 busy"], out
    assert not (box.path / "home").exists(), out
    assert snapshot(box.path / "home", box.root) == before, out


def test_busy_queue_is_listed_without_joining(box):
    lock = held(box.root / "other" / "editor.lock", "neighbour", age=605)
    box.start("draft", "first", "ATests", "BTests.One")
    box.until(lambda: len(box.queued()) == 1, "first request")
    box.start("final", "second")
    box.until(lambda: len(box.queued()) == 2, "second request")
    before = snapshot(box.path / "home", lock)
    code, out = box.run("status", "--wait", "0")
    assert code == 0, out
    assert out.splitlines() == ["lock is held by neighbour for 10 min", "requests: 2",
                                "  first: PlayMode/ATests, PlayMode/BTests.One, waiting, 0 min", "  second: final, waiting, 0 min",
                                "heavy run slots on this machine: 0 of 2 busy"], out
    assert snapshot(box.path / "home", lock) == before, out


def test_stale_and_dead_entries_stay_untouched(box, monkeypatch):
    state = state_of(box, monkeypatch)
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    lock = held(box.root / "other" / "editor.lock", "ghost", born=1, pid=gone.pid)
    held(box.path / "home" / "slots" / "0", "ghost", born=1, pid=gone.pid)
    held(box.path / "home" / "slots" / "1", "worker")
    request(state, "1", "dead", born=1)
    answered = request(state, "2", "answered")
    request(state, "3", "later", age=60)
    request(state, "4", "earlier", age=190)
    (state / "results").mkdir()
    (state / "results" / answered.name).write_text("{}", encoding="utf-8")
    old = time.time() - 200000
    os.utime(state / "results" / answered.name, (old, old))
    (state / "status.json").write_text("{broken", encoding="utf-8")
    before = snapshot(box.path / "home", lock)
    code, out = box.run("status")
    assert code == 0, out
    assert out.splitlines() == ["lock file of a dead process (ghost), the next request removes it", "requests: 2",
                                "  earlier: final, waiting, 3 min", "  later: final, waiting, 1 min",
                                "heavy run slots on this machine: 1 of 2 busy"], out
    assert snapshot(box.path / "home", lock) == before, out


def test_running_stage_is_shown(box):
    box.set(hold=True)
    worker = box.start("draft", "worker", "ATests")
    box.until(lambda: box.log("run"), "run started")
    code, out = box.run("status")
    box.set(hold=False)
    box.release()
    assert code == 0, out
    assert out.splitlines() == ["lock is held by dwmt-worker for 0 min", "now: tests unity, 1 request(s) in this run",
                                "requests: 1", "  worker: PlayMode/ATests, running, 0 min",
                                "heavy run slots on this machine: 1 of 2 busy"], out
    code, out = box.finish(worker)
    assert code == 0, out


def test_waiting_reason_is_shown(box):
    slots = [held(box.path / "home" / "slots" / str(number), "other") for number in range(2)]
    worker = box.start("draft", "worker", "ATests")
    box.until(lambda: list((box.path / "home" / "projects").glob("*/status.json")), "leader reports a reason")
    before = snapshot(box.path / "home")
    code, out = box.run("status")
    assert code == 0, out
    assert "now waiting: both heavy run slots are busy (2 per machine)\n" in out, out
    assert "slots on this machine: 2 of 2 busy" in out, out
    assert snapshot(box.path / "home") == before, out
    for path in slots:
        path.unlink()
    code, out = box.finish(worker)
    assert code == 0, out


def test_status_of_an_earlier_holder_is_not_shown(box, monkeypatch):
    state = state_of(box, monkeypatch)
    state.mkdir(parents=True)
    path = state / "status.json"
    path.write_text(json.dumps({"leader": "gone", "merged": 3, "stage": "tests unity"}), encoding="utf-8")
    old = time.time() - 600
    os.utime(path, (old, old))
    box.lock()
    code, out = box.run("status")
    assert code == 0, out
    assert "lock is held by neighbour" in out and "now:" not in out, out


def test_empty_lock(box):
    lock = box.root / "other" / "editor.lock"
    lock.write_bytes(b"")
    code, out = box.run("status")
    assert code == 0 and "lock is held by a neighbour for 0 min" in out, out
    old = time.time() - 60
    os.utime(lock, (old, old))
    code, out = box.run("status")
    assert code == 0 and "lock is free" in out, out
    assert lock.read_bytes() == b"" and lock.stat().st_mtime < time.time() - 50, out


def test_broken_json_is_an_error_naming_the_file(box, monkeypatch):
    state = state_of(box, monkeypatch)
    path = request(state, "1", "w")
    for text in ("{broken", "[1]"):
        path.write_text(text, encoding="utf-8")
        before = snapshot(box.path / "home")
        code, out = box.run("status")
        assert code == 3 and str(path) in out, f"{text}: {code} {out}"
        assert snapshot(box.path / "home") == before, out
    path.unlink()
    box.lock()
    broken = state / "status.json"
    broken.write_text("{broken", encoding="utf-8")
    code, out = box.run("status")
    assert code == 3 and str(broken) in out, out
    assert broken.read_text(encoding="utf-8") == "{broken", out


def test_vanished_request_is_skipped(box, monkeypatch, capsys):
    state = state_of(box, monkeypatch)
    request(state, "1", "w")
    original = status.read_json

    def vanish(path):
        path.unlink()
        return original(path)

    monkeypatch.setattr(status, "read_json", vanish)
    monkeypatch.setenv("DWMT_LANG", "en")
    assert status.report(Project(box.root)) == 0
    out = capsys.readouterr().out
    assert "requests: 0" in out, out


def test_interrupt_leaves_no_request(box, monkeypatch, capsys):
    monkeypatch.setenv("DWMT_HOME", str(box.path / "home"))
    monkeypatch.setenv("DWMT_LANG", "en")
    lock = box.lock()
    seen = []

    def interrupt(project, waiter):
        seen.extend(box.queued())
        raise KeyboardInterrupt

    monkeypatch.setattr(queue, "watch", interrupt)
    code = cli.main(["draft", "w", "ATests", "--root", str(box.root)])
    out = capsys.readouterr().out
    assert code == 130, f"{code}: {out}"
    assert out == "dwmt: interrupted\n", out
    assert len(seen) == 1 and box.queued() == [], f"seen {seen}, left {box.queued()}"
    assert lock.is_file()


def test_waiting_script_is_listed_and_running_request_is_marked(box):
    box.set(hold=True)
    worker = box.start("draft", "worker", "ATests")
    box.until(lambda: box.log("run"), "run started")
    script = box.start("script", "builder", "--", sys.executable, "-c", "pass")
    box.until(lambda: len(box.queued()) == 2, "script is queued")
    code, out = box.run("status")
    box.set(hold=False)
    box.release()
    assert code == 0 and "requests: 2" in out, out
    assert "  worker: PlayMode/ATests, running, 0 min\n" in out and "  builder: script, waiting, 0 min\n" in out, out
    for process in (worker, script):
        code, out = box.finish(process)
        assert code == 0, out
    assert box.queued() == [], box.queued()


def test_waiting_script_is_not_taken_into_a_batch(box, monkeypatch):
    ticket = request(state_of(box, monkeypatch), "1", "builder", kind="script")
    code, out = box.run("draft", "worker", "ATests")
    assert code == 0 and ticket.exists(), f"got {code}, ticket kept: {ticket.exists()}\n{out}"
    assert not (ticket.parent.parent / "results" / "1.json").exists(), out


def test_dead_script_leaves_the_queue(box, monkeypatch):
    ticket = request(state_of(box, monkeypatch), "1", "builder", kind="script", born="1")
    code, out = box.run("draft", "worker", "ATests")
    assert code == 0 and not ticket.exists(), f"got {code}, ticket kept: {ticket.exists()}\n{out}"
