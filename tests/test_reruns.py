import json

import pytest

from apps import put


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
