import os
import subprocess
import sys
import threading
import time

import pytest

from dwmt import system
from dwmt.files import read_json, remove, write_atomic
from dwmt.locks import try_lock


@pytest.fixture
def stranger():
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    yield process
    process.kill()
    process.wait()


def age(path, seconds):
    then = time.time() - seconds
    os.utime(path, (then, then))


def test_old_empty_lock_is_recovered(box):
    lock = box.root / "other" / "editor.lock"
    lock.write_text("", encoding="utf-8")
    age(lock, 60)
    code, out = box.run("draft", "w", "ATests", "--wait", "8")
    assert code == 0, f"expected 0, got {code}:\n{out}"


def test_fresh_empty_lock_is_respected(tmp_path):
    (tmp_path / "lock").write_text("", encoding="utf-8")
    assert not try_lock(tmp_path / "lock", "w")


def test_lock_of_a_reused_pid_is_recovered(box, stranger):
    lock = box.root / "other" / "editor.lock"
    lock.write_text(f"{stranger.pid} dwmt-old @1", encoding="utf-8")
    code, out = box.run("draft", "w", "ATests", "--wait", "8")
    assert code == 0, f"expected 0, got {code}:\n{out}"


def test_old_tool_lock_older_than_its_pid_is_recovered(tmp_path, stranger):
    lock = tmp_path / "lock"
    lock.write_text(f"{stranger.pid} check-old", encoding="utf-8")
    age(lock, 60)
    assert try_lock(lock, "w")
    assert lock.read_text(encoding="utf-8").split() == [str(os.getpid()), "w", f"@{system.process_started(os.getpid())}"]


def test_live_locks_are_respected(tmp_path, stranger):
    for text in (f"{stranger.pid} check-old", f"{stranger.pid} dwmt-w @{system.process_started(stranger.pid)}"):
        (tmp_path / "lock").write_text(text, encoding="utf-8")
        assert not try_lock(tmp_path / "lock", "w"), text


def test_state_files_survive_a_reader_holding_them(tmp_path):
    target, done, reads, failures = tmp_path / "state.json", threading.Event(), [], []

    def reader():
        while not done.is_set():
            try:
                with target.open(encoding="utf-8"):
                    reads.append(1)
                    time.sleep(0.002)
            except (FileNotFoundError, PermissionError):
                pass
            time.sleep(0.002)

    thread = threading.Thread(target=reader)
    thread.start()
    try:
        number, give_up = 0, time.time() + 60
        while (number < 300 or len(reads) <= 100) and time.time() < give_up:
            number += 1
            write_atomic(target, {"number": number})
            assert read_json(target) == {"number": number}
            if number % 2:
                remove(target)
    except OSError as error:
        failures.append(error)
    finally:
        done.set()
        thread.join()
    assert not failures and len(reads) > 100 and list(tmp_path.glob("*.tmp")) == [], (failures, len(reads))


@pytest.mark.skipif(os.name != "nt", reason="windows sharing rules")
def test_status_file_held_by_a_reader_does_not_crash_the_leader(box):
    box.set(hold=True)
    process = box.start("draft", "w", "ATests")
    box.until(lambda: box.log("run"), "run")
    with (box.state() / "status.json").open(encoding="utf-8"):
        box.release()
        time.sleep(1.5)
    code, out = box.finish(process)
    assert code == 0 and "Traceback" not in out, f"expected 0, got {code}:\n{out}"


def test_lock_is_released_when_the_status_file_cannot_be_removed(box):
    box.set(hold=True)
    process = box.start("draft", "w", "ATests")
    box.until(lambda: box.log("run"), "run")
    status = box.state() / "status.json"
    status.unlink()
    status.mkdir()
    box.release()
    code, out = box.finish(process)
    assert code == 3 and "status.json" in out and not (box.root / "other" / "editor.lock").exists(), f"got {code}:\n{out}"
