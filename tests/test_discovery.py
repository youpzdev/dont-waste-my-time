import json

import pytest

from apps import dwmt, put

RED = "def test_a():\n    assert False\n"


def test_final_runs_what_pytest_itself_collects(tmp_path):
    put(tmp_path / "app", "pytest.ini", "[pytest]\npython_files = check_*.py\n")
    put(tmp_path / "app", "check_x.py", RED)
    code, out = dwmt(tmp_path, "final", "w")
    assert code == 1 and "check_x.py: total 1" in out, f"got {code}:\n{out}"


def test_folder_named_build_follows_the_pytest_setting(tmp_path):
    app = tmp_path / "app"
    put(app, "pytest.ini", "[pytest]\nnorecursedirs = .git\n")
    put(app, "tests/test_ok.py", "def test_a():\n    pass\n")
    put(app, "tests/build/test_red.py", RED)
    code, out = dwmt(tmp_path, "final", "w")
    assert code == 1, f"expected 1, got {code}:\n{out}"


@pytest.mark.parametrize("kind", ["final", "--affected"])
def test_no_tests_is_not_a_pass(tmp_path, kind):
    put(tmp_path / "app", "pytest.ini", "[pytest]\n")
    argv = ["final", "w"] if kind == "final" else ["draft", "w", kind]
    code, out = dwmt(tmp_path, *argv)
    assert code == 3 and "no tests found" in out, f"got {code}:\n{out}"


def test_two_unity_files_with_one_name_both_invalidate(box):
    tests = box.root / "unity" / "Assets" / "Tests" / "PlayMode"
    for folder in ("x", "y"):
        put(tests, f"{folder}/ATests.cs", f"class ATests_{folder} {{ [Test] void One() {{ }} }}\n")
    box.run("draft", "w", "ATests")
    put(tests, "x/ATests.cs", "class ATests_x { [Test] void Two() { } }\n")
    code, out = box.run("draft", "w", "ATests")
    assert len(box.runs()) == 2, f"expected 2 runs, got {box.runs()}:\n{out}"


@pytest.mark.parametrize("attribute", ["[Theory]", "[NUnit.Framework.Test]", "[TestCase(1)]", "[UnityTest]",
                                       "[TestCaseSource(nameof(All))]", "[Category(\"a\"), Test]"])
def test_unity_test_attributes_are_suites(box, attribute):
    put(box.root / "unity" / "Assets" / "Tests" / "PlayMode", "ZTests.cs", f"class ZTests {{ {attribute} void One() {{ }} }}\n")
    code, out = box.run("draft", "w", "ZTests")
    assert code == 0 and "PlayMode/ZTests: total 2" in out, out


@pytest.mark.parametrize("before, after, test", [
    ("static class Ext { public static int Twice(this int x) { return x * 2; } }\n",
     "static class Ext { public static int Twice(this int x) { return x * 3; } }\n",
     "class ATests { [Test] void One() { 1.Twice(); } }\n"),
    ("record Price(int Value = 1);\n", "record Price(int Value = 2);\n",
     "class ATests { [Test] void One() { new Price(); } }\n"),
], ids=["extension method", "record"])
def test_any_source_change_reruns_unity(box, before, after, test):
    assets = box.root / "unity" / "Assets"
    put(assets, "Scripts/Changed.cs", before)
    put(assets, "Tests/PlayMode/ATests.cs", test)
    box.run("draft", "w", "ATests")
    put(assets, "Scripts/Changed.cs", after)
    code, out = box.run("draft", "w", "ATests")
    assert len(box.runs()) == 2, f"expected 2 runs, got {box.runs()}:\n{out}"


def test_env_field_of_a_wrong_type_is_named(tmp_path):
    put(tmp_path / "app", "dwmt.json", json.dumps({"stack": "pytest", "env": "HOME"}))
    code, out = dwmt(tmp_path, "final", "w")
    assert code == 3 and "field env" in out, out
