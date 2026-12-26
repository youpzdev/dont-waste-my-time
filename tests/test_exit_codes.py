import os
import sys

import pytest

from apps import dwmt, put


@pytest.mark.parametrize("broken", ["conftest.py", "test_x.py"])
@pytest.mark.parametrize("kind", [("draft", "w", "test_x"), ("final", "w")], ids=["draft", "final"])
def test_code_that_does_not_import_is_a_build_error(tmp_path, broken, kind):
    app = tmp_path / "app"
    put(app, "pytest.ini", "[pytest]\n")
    put(app, "test_x.py", "def test_a():\n    pass\n")
    put(app, broken, "def (:\n")
    code, out = dwmt(tmp_path, *kind)
    assert code == 2, f"expected 2, got {code}:\n{out}"


def test_bad_config_names_the_line(tmp_path):
    put(tmp_path / "app", "dwmt.json", "{")
    code, out = dwmt(tmp_path, "final", "w")
    assert code == 3 and "dwmt.json: line 1" in out, f"expected 3, got {code}:\n{out}"


@pytest.mark.parametrize("debug", ["", "1"])
def test_unusable_state_folder_is_a_tool_error(tmp_path, debug):
    put(tmp_path / "app", "tests/test_x.py", "def test_a():\n    pass\n")
    (tmp_path / "file").write_text("", encoding="utf-8")
    code, out = dwmt(tmp_path, "draft", "w", "test_x", DWMT_HOME=str(tmp_path / "file"), DWMT_DEBUG=debug)
    assert code == 3 and "file" in out and ("Traceback" in out) == bool(debug), f"got {code}:\n{out[-600:]}"


def test_wrong_arguments_are_a_tool_error(tmp_path):
    code, out = dwmt(tmp_path, "draft")
    assert code == 3, out


def test_dwmt_inside_script_does_not_wait_for_itself(box):
    code, out = box.run("script", "w", "--", sys.executable, "-m", "dwmt", "draft", "in", "ATests", "--wait", "8",
                        "--root", str(box.root))
    assert code == 0, f"expected 0, got {code}:\n{out}"
    assert not list((box.root / "other").glob("editor.lock*"))


def test_leftover_script_variables_do_not_open_the_lock(box):
    box.lock()
    lock = box.root / "other" / "editor.lock"
    code, out = box.run("draft", "w", "ATests", "--wait", "3", DWMT_LOCKED=str(lock),
                        DWMT_HOLDER=f"{os.getpid()} somebody else")
    assert code == 3 and box.runs() == [], out
