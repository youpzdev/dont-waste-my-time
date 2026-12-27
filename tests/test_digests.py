import os
import shutil
import time
from pathlib import Path

import pytest

from dwmt import system
from dwmt.project import Project


@pytest.fixture
def reads(monkeypatch):
    seen, original = [], Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda path: seen.append(path.name) or original(path))

    return seen


def age(root, seconds=60):
    for path in root.rglob("*"):
        if path.is_file():
            stamp = path.stat().st_mtime_ns - seconds * 10 ** 9
            os.utime(path, ns=(stamp, stamp))
    time.sleep(2.1)


def hashes(box):
    project = Project(box.root)

    return project.hashes(project.every()[:1])


def test_next_process_reads_only_what_changed(box, monkeypatch, reads):
    monkeypatch.setenv("DWMT_HOME", str(box.path / "home"))
    age(box.root)
    first = hashes(box)
    assert len(reads) > 10, f"expected every input to be read once, got {reads}"
    reads.clear()
    assert (hashes(box), reads) == (first, []), f"expected 0 repeated reads, got {len(reads)}: {reads}"
    changed = box.root / "unity" / "Assets" / "Scripts" / "A.cs"
    changed.write_text(changed.read_text(encoding="utf-8").replace("ThingA", "ThingZ"), encoding="utf-8")
    age(changed.parent, 5)
    second = hashes(box)
    assert second != first and "A.cs" in reads, f"same-size edit was missed, read {reads}"


def test_copy_over_that_keeps_size_and_time_is_not_a_cached_green(box):
    age(box.root)
    source = box.root / "unity" / "Assets" / "Scripts" / "A.cs"
    code, out = box.run("draft", "w", "ATests")
    assert code == 0, out
    other = box.path / "A.cs"
    other.write_text(source.read_text(encoding="utf-8").replace("ThingA", "ThingZ"), encoding="utf-8")
    os.utime(other, ns=(source.stat().st_mtime_ns,) * 2)
    shutil.copy2(other, source)
    box.set(fail=["ATests.One"])
    code, out = box.run("draft", "w", "ATests")
    assert (code, len(box.runs())) == (1, 2), f"expected 1 after 2 runs, got {code} after {len(box.runs())}:\n{out}"


def test_file_system_without_change_time_is_always_read(box, monkeypatch, reads):
    monkeypatch.setenv("DWMT_HOME", str(box.path / "home"))
    monkeypatch.setattr(system, "change_time", lambda path, info: 0)
    age(box.root)
    hashes(box)
    count = len(reads)
    hashes(box)
    assert len(reads) == 2 * count, f"expected {2 * count} reads, got {len(reads)}"


def test_fresh_edit_is_read_again_until_it_settles(box, monkeypatch, reads):
    monkeypatch.setenv("DWMT_HOME", str(box.path / "home"))
    age(box.root)
    (box.root / "unity" / "Assets" / "Scripts" / "A.cs").write_text("class ThingQ { }\n", encoding="utf-8")
    hashes(box)
    reads.clear()
    hashes(box)
    assert reads == ["A.cs"], f"expected only the unsettled file, got {reads}"


def test_file_just_written_with_an_old_time_is_read_again(box, monkeypatch, reads):
    monkeypatch.setenv("DWMT_HOME", str(box.path / "home"))
    age(box.root)
    source = box.root / "unity" / "Assets" / "Scripts" / "A.cs"
    source.write_text("class ThingQ { }\n", encoding="utf-8")
    old = time.time_ns() - 60 * 10 ** 9
    os.utime(source, ns=(old, old))
    hashes(box)
    reads.clear()
    hashes(box)
    assert reads == ["A.cs"], f"expected only the file written a moment ago, got {reads}"


def test_deleted_file_leaves_the_store(box, monkeypatch):
    monkeypatch.setenv("DWMT_HOME", str(box.path / "home"))
    age(box.root)
    first = hashes(box)
    (box.root / "unity" / "Assets" / "Scripts" / "A.cs").unlink()
    assert hashes(box) != first
    kept = "".join(path.read_text(encoding="utf-8") for path in box.state().glob("digests*.json"))
    assert "B.cs" in kept and "Scripts/A.cs" not in kept.replace("\\\\", "/"), kept[:600]


def test_broken_store_is_rebuilt(box, monkeypatch, capsys):
    monkeypatch.setenv("DWMT_HOME", str(box.path / "home"))
    age(box.root)
    first = hashes(box)
    for path in box.state().glob("digests*.json"):
        path.write_text("{", encoding="utf-8")
    assert hashes(box) == first and "digests" in capsys.readouterr().out


@pytest.mark.skipif(os.name != "nt", reason="AppData is redirected only for packaged Windows apps")
def test_state_is_outside_appdata(monkeypatch):
    monkeypatch.delenv("DWMT_HOME", raising=False)
    assert "AppData" not in system.home().parts, f"a packaged app gets its own copy of {system.home()}"
