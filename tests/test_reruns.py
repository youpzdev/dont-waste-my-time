import json
import sys
import time
from pathlib import Path

import pytest

from apps import put

HERE = Path(__file__).resolve().parent


def unity(box, name):
    return box.root / "unity" / name


def edited(box, change, *argv):
    box.set(hold=True)
    process = box.start(*(argv or ("draft", "w", "ATests")))
    box.until(lambda: box.log("run"), "run started")
    change()
    box.release()

    return box.finish(process)


def write(box, name, text):
    return lambda: put(box.root / "unity", name, text)


def test_code_edited_during_the_run_does_not_repeat_it(box):
    source = unity(box, "Assets/Scripts/B.cs")
    before = source.read_text(encoding="utf-8")
    code, out = edited(box, write(box, "Assets/Scripts/B.cs", "class ThingB { int changed; }\n"))
    assert (code, box.runs(), len(box.log("recompile"))) == (0, ["ATests"], 1), out
    assert "not in this result" in out and "Assets/Scripts/B.cs" in out, out
    code, out = box.run("draft", "w", "ATests")
    assert (code, len(box.runs()), len(box.log("recompile"))) == (0, 2, 2) and "cached" not in out, out
    source.write_text(before, encoding="utf-8")
    code, out = box.run("draft", "w", "ATests")
    assert (code, len(box.runs())) == (0, 3), out


def test_kept_result_is_remembered_for_the_code_it_tested(box):
    source = unity(box, "Assets/Scripts/B.cs")
    before = source.read_text(encoding="utf-8")
    edited(box, write(box, "Assets/Scripts/B.cs", "class ThingB { int changed; }\n"))
    source.write_text(before, encoding="utf-8")
    code, out = box.run("draft", "w", "ATests")
    assert (code, len(box.runs())) == (0, 1) and "cached from" in out, out


def test_red_result_survives_a_code_edit(box):
    box.set(fail=["ATests.Two"])
    code, out = edited(box, write(box, "Assets/Scripts/New.cs", "class New { }\n"))
    assert (code, len(box.runs())) == (1, 1) and "not in this result" in out, out


@pytest.mark.parametrize("name", ["Assets/Data/items.json", "Assets/Scripts/A.cs.meta", "ProjectSettings/Physics.asset"])
def test_anything_but_code_edited_during_the_run_repeats_it(box, name):
    write(box, name, "1")()
    code, out = edited(box, write(box, name, "2"))
    assert (code, len(box.runs())) == (0, 2) and "running once more" in out and name in out, out


def test_code_compiled_during_the_run_repeats_it(box):
    def change():
        write(box, "Assets/Scripts/B.cs", "class ThingB { int changed; }\n")()
        write(box, "Library/ScriptAssemblies/Game.dll", "compiled in Play Mode")()

    code, out = edited(box, change)
    assert (code, len(box.runs())) == (0, 2) and "running once more" in out, out


def test_without_compiled_assemblies_nothing_is_proven(box):
    box.set(library=False)
    code, out = edited(box, write(box, "Assets/Scripts/B.cs", "class ThingB { int changed; }\n"))
    assert (code, len(box.runs())) == (0, 2), out


def test_only_the_suite_that_reads_sources_is_repeated(box):
    write(box, "Assets/Tests/PlayMode/BTests.cs",
          'class BTests { [Test] void One() { File.ReadAllText("Assets/Scripts/C.cs"); } }\n')()
    code, out = edited(box, write(box, "Assets/Scripts/C.cs", "class ThingC { int changed; }\n"),
                       "draft", "w", "ATests", "BTests")
    assert (code, box.runs()) == (0, ["ATests,BTests", "BTests"]), out


def test_final_answers_only_for_the_files_on_disk(box):
    code, out = edited(box, write(box, "Assets/Scripts/B.cs", "class ThingB { int changed; }\n"), "final", "w")
    assert (code, len(box.runs())) == (0, 2) and "running once more" in out, out


def test_meta_files_made_by_the_editor_do_not_repeat_anything(box):
    box.set(metas=True)
    code, out = box.run("draft", "w", "ATests")
    assert (code, len(box.runs()), len(box.log("recompile"))) == (0, 1, 1), out
    code, out = box.run("draft", "w", "BTests")
    assert (code, len(box.runs()), len(box.log("recompile"))) == (0, 2, 1), out


def test_stats_show_what_was_not_repeated(box):
    edited(box, write(box, "Assets/Scripts/B.cs", "class ThingB { int changed; }\n"))
    code, out = box.run("stats")
    assert "1 run(s) not repeated" in out and "0 run(s) repeated" in out, out


def test_editor_is_not_restarted_unless_asked(box):
    (box.path / "unity.log").write_text("Domain Reload Profiling: 44000ms\n", encoding="utf-8")
    code, out = box.run("draft", "w", "ATests")
    assert (code, box.log("window")) == (0, []), out


def test_editor_that_is_always_slow_is_restarted_once(box):
    put(box.root, "dwmt.json", json.dumps({"stack": "unity", "path": "unity", "restart": 12}))
    (box.path / "unity.log").write_text("Domain Reload Profiling: 15000ms\n", encoding="utf-8")
    for name in ("ATests", "BTests", "CTests"):
        code, out = box.run("draft", "w", name)
        assert code == 0, out
    assert box.log("window") == ["window close", "window open"], box.log()
    (box.path / "unity.log").write_text("Domain Reload Profiling: 44000ms\n", encoding="utf-8")
    box.run("draft", "w", "DTests")
    assert len(box.log("window")) == 4, box.log()


@pytest.mark.parametrize("before", [0, 10, 990, 1000, 5000])
def test_last_reload_is_found_at_any_place_of_a_long_log(tmp_path, monkeypatch, before):
    from dwmt.stacks import unity as module

    log = tmp_path / "Editor.log"
    log.write_bytes(b"Domain Reload Profiling: 7000ms\n" + b"x" * 3000 + b"\nDomain Reload Profiling: 15250ms\n" + b"y" * before)
    monkeypatch.setenv("DWMT_UNITY_LOG", str(log))
    monkeypatch.setattr(module, "LOG_CHUNK", 1000)
    assert module.Unity(tmp_path, {}).reload_seconds() == 15.25


def test_code_that_changes_in_every_rebuild_gives_no_result(box):
    box.set(churn=True)
    code, out = box.run("draft", "w", "ATests")
    assert (code, len(box.runs()), len(box.log("recompile"))) == (3, 2, 6), out
    assert "not trusted" in out and "Assets/Scripts/B.cs" in out, out


def mixed(box):
    put(box.root, "py/pytest.ini", "[pytest]\n")
    put(box.root, "py/test_x.py", "def test_a():\n    assert True\n")


def library(box):
    return (box.root / "unity/Library/ScriptAssemblies/Game.dll").read_text(encoding="utf-8")


def test_stale_build_is_not_confirmed_by_another_stack(box):
    mixed(box)
    source = box.root / "unity/Assets/Scripts/B.cs"
    before = source.read_text(encoding="utf-8")
    code, out = box.run("draft", "w", "ATests")
    assert code == 0, out
    source.write_text("class ThingB { int changed; }\n", encoding="utf-8")
    box.set(delays={"recompile": 4})
    process = box.start("draft", "w", "ATests", "test_x")
    box.until(lambda: len(box.log("recompile")) == 2, "second recompile")
    time.sleep(2)
    source.write_text(before, encoding="utf-8")
    code, out = box.finish(process)
    assert code == 0 and "int changed" in library(box), out
    box.set(delays={})
    code, out = box.run("draft", "w", "BTests")
    assert "int changed" not in library(box), (
        f"BTests ran on stale assembly: code {code}, recompiles {len(box.log('recompile'))}, want 3\n{out}")


def test_final_after_the_stale_confirm(box):
    mixed(box)
    source = box.root / "unity/Assets/Scripts/B.cs"
    before = source.read_text(encoding="utf-8")
    box.run("draft", "w", "ATests")
    source.write_text("class ThingB { int changed; }\n", encoding="utf-8")
    box.set(delays={"recompile": 4})
    process = box.start("draft", "w", "ATests", "test_x")
    box.until(lambda: len(box.log("recompile")) == 2, "second recompile")
    time.sleep(2)
    source.write_text(before, encoding="utf-8")
    box.finish(process)
    box.set(delays={})
    code, out = box.run("final", "w")
    assert "int changed" not in library(box), (
        f"final exit {code} on stale assembly, recompiles {len(box.log('recompile'))}, want 3\n{out}")


def test_code_compiled_then_reverted_during_the_run(box):
    source = box.root / "unity/Assets/Scripts/B.cs"
    before = source.read_text(encoding="utf-8")

    def change():
        source.write_text("class ThingB { int changed; }\n", encoding="utf-8")
        put(box.root / "unity", "Library/ScriptAssemblies/Game.dll", "compiled the edit")
        source.write_text(before, encoding="utf-8")

    code, out = edited(box, change)
    again, second = box.run("draft", "w", "ATests")
    assert len(box.runs()) == 2, f"codes {code},{again}; runs {len(box.runs())}, want 2\n{out}{second}"


def test_filter_merged_with_its_suite_selects_the_same_tests(box):
    alone, first = box.run("draft", "w", "ATests.Tests")
    assert alone == 3, first
    merged, second = box.run("draft", "w", "ATests", "ATests.Tests")
    later, third = box.run("draft", "w", "ATests.Tests")
    assert (merged, later) == (3, 3), f"alone {alone}, merged {merged}, later {later}\n{second}{third}"


def test_reader_outside_the_tests_folder(box):
    put(box.root / "unity", "Assets/Scripts/Editor/SourceLint.cs", 'class SourceLint { void Check() { Directory.GetFiles("Assets", "*.cs"); } }\n')
    put(box.root / "unity", "Assets/Tests/PlayMode/ATests.cs", "class ATests { [Test] void One() { SourceLint.Check(); } }\n")
    code, out = edited(box, lambda: put(box.root / "unity", "Assets/Scripts/B.cs", "class ThingB { int changed; }\n"))
    assert len(box.runs()) == 2, f"code {code}, runs {len(box.runs())}, want 2\n{out}"


def test_local_package_edit_rebuilds(box):
    put(box.root, "pkg/Code.cs", "class Pkg { }\n")
    put(box.root / "unity", "Packages/manifest.json", '{"dependencies": {"x": "file:../../pkg"}}')
    code, out = box.run("draft", "w", "ATests")
    put(box.root, "pkg/Code.cs", "class Pkg { int changed; }\n")
    code, out = box.run("draft", "w", "ATests")
    assert len(box.log("recompile")) == 2, f"code {code}, runs {len(box.runs())}, recompiles {len(box.log('recompile'))}\n{out}"


def test_build_failure_on_retry_keeps_the_settled_draft(box):
    put(box.root / "unity", "Assets/Tests/PlayMode/BTests.cs",
          'class BTests { [Test] void One() { File.ReadAllText("Assets/Scripts/C.cs"); } }\n')
    lock = box.lock()
    box.set(hold=True)
    first = box.start("draft", "one", "ATests")
    second = box.start("draft", "two", "BTests")
    box.until(lambda: len(box.queued()) == 2, "both queued")
    lock.unlink()
    box.until(lambda: box.log("run"), "run started")
    put(box.root / "unity", "Assets/Scripts/C.cs", "class ThingC {")
    box.set(errors=[{"file": "C.cs", "line": 1, "message": "broken"}])
    box.release()
    one, out_one = box.finish(first)
    two, out_two = box.finish(second)
    assert (one, two) == (0, 2), f"{out_one}\n{out_two}"
    assert "total 2, passed 2" in out_one and "build failed" in out_two, f"{out_one}\n{out_two}"


def test_missing_reload_line_costs_one_restart(box):
    put(box.root, "dwmt.json", json.dumps({"stack": "unity", "path": "unity", "restart": 12}))
    log = box.path / "unity.log"
    log.write_text("Domain Reload Profiling: 15000ms\n", encoding="utf-8")
    code, out = box.run("draft", "w", "ATests")
    assert code == 0, out
    fresh = next(box.state().glob("fresh-*.json"))
    fresh.write_text('{"seconds": null}', encoding="utf-8")
    for name in ("BTests", "CTests"):
        code, out = box.run("draft", "w", name)
        assert code == 0, out
    assert box.log("window") == ["window close", "window open"], box.log()


def test_restart_that_leaves_no_reload_line(box):
    put(box.root, "dwmt.json", json.dumps({"stack": "unity", "path": "unity", "restart": 12}))
    log = box.path / "unity.log"
    wrapper = box.path / "wrapper.py"
    wrapper.write_text(
        "import runpy, sys\nfrom pathlib import Path\n"
        "if sys.argv[2] == 'open':\n    Path(sys.argv[1], 'unity.log').write_text('', encoding='utf-8')\n"
        f"runpy.run_path({str(HERE / 'fake_unity.py')!r}, run_name='__main__')\n", encoding="utf-8")
    cli = f'"{Path(sys.executable).as_posix()}" "{wrapper.as_posix()}" "{box.path.as_posix()}"'
    log.write_text("Domain Reload Profiling: 15000ms\n", encoding="utf-8")
    code, out = box.run("draft", "w", "ATests", DWMT_UNITY_CLI=cli)
    assert code == 0, out
    log.write_text("Domain Reload Profiling: 9000ms\n", encoding="utf-8")
    code, out = box.run("draft", "w", "BTests", DWMT_UNITY_CLI=cli)
    fresh = [path.read_text(encoding="utf-8") for path in box.state().glob("fresh-*.json")]
    assert code == 0, f"code {code}, fresh {fresh}\n{out}"
