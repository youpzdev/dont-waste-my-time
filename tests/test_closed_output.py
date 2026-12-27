import os
import socket
import subprocess
import sys

import pytest


def deaf(box, *argv, joined=False):
    errors = box.path / "errors.txt"
    with errors.open("w", encoding="utf-8") as stream:
        process = subprocess.Popen([sys.executable, "-m", "dwmt", *argv], stdout=subprocess.PIPE, cwd=box.root,
                                   stderr=subprocess.STDOUT if joined else stream, env=box.environment())
        process.stdout.close()
        try:
            code = process.wait(90)
        finally:
            process.kill()

    return code, errors.read_text(encoding="utf-8")


@pytest.mark.parametrize("argv, expected", [(("status",), 0), (("stats",), 0), (("--help",), 0), (("rules",), 0),
                                            (("draft", "w", "ATests"), 0), (("draft", "w", "Nowhere"), 3),
                                            (("draft",), 3)], ids=lambda value: str(value))
@pytest.mark.parametrize("joined", [False, True])
def test_closed_output_keeps_the_exit_code_and_stays_silent(box, argv, expected, joined):
    code, errors = deaf(box, *argv, joined=joined)
    assert code == expected and "Traceback" not in errors and "Exception ignored" not in errors, \
        f"expected {expected}, got {code}:\n{errors}"


@pytest.mark.skipif(os.name == "nt", reason="child processes get socket pairs only outside Windows")
def test_closed_socket_is_a_closed_output_too(box):
    ours, theirs = socket.socketpair()
    process = subprocess.Popen([sys.executable, "-m", "dwmt", "status"], stdout=theirs, stderr=theirs, cwd=box.root,
                               env=box.environment())
    ours.close()
    theirs.close()
    code = process.wait(30)
    assert code == 0, f"expected 0, got {code}"


def test_red_run_stays_red_with_closed_output(box):
    box.set(fail=["ATests.One"])
    code, errors = deaf(box, "draft", "w", "ATests")
    assert code == 1 and errors == "", f"expected 1, got {code}:\n{errors}"
    assert box.runs() == ["ATests"], f"expected one finished run, got {box.runs()}"
