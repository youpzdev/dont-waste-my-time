import json
import os
import sys

import pytest

from apps import dwmt, put
from dwmt.project import Project

RUNNER = """import os
import sys
from pathlib import Path

with open(Path(__file__).resolve().parent.parent.parent / "runs.txt", "a") as stream:
    stream.write("run\\n")
value = Path("value.txt").read_text().strip()
status = "<failure message='got " + value + ", expected 1'/>" if value != "1" else ""
Path(sys.argv[1]).write_text("<testsuites><testsuite name='s'><testcase classname='c' name='a'>" + status
                             + "</testcase><testcase classname='c' name='b'><skipped/></testcase></testsuite></testsuites>")
sys.exit(1 if status else 0)
"""


def entry(name="web", run=None, **extra):
    return dict({"stack": "command", "name": name, "path": name, "run": run or [sys.executable, "run.py", "{report}"]},
                **extra)


def make(tmp, *entries, script=RUNNER):
    put(tmp / "app", "dwmt.json", json.dumps({"stacks": list(entries or [entry()])}))
    put(tmp / "app", "web/run.py", script)
    put(tmp / "app", "web/value.txt", "1")


def runs(tmp):
    log = tmp / "runs.txt"

    return len(log.read_text().splitlines()) if log.is_file() else 0


def reporting(body, code=0):
    return f"import sys\nfrom pathlib import Path\nPath(sys.argv[1]).write_text({body!r})\nsys.exit({code})\n"


def test_green_then_red_with_the_failure_message(tmp_path):
    make(tmp_path)
    code, out = dwmt(tmp_path, "draft", "w", "web")
    assert code == 0 and "web: total 2, passed 1, failed 0, skipped 1" in out, f"got {code}:\n{out}"
    put(tmp_path / "app", "web/value.txt", "2")
    code, out = dwmt(tmp_path, "draft", "w", "web")
    assert code == 1 and "web :: c.a: got 2, expected 1" in out, f"got {code}:\n{out}"


@pytest.mark.parametrize("body, exit_code, expected", [
    ("<testsuite><testcase name='a'><error message='boom'/></testcase></testsuite>", 0, "web :: a: boom"),
    ("<testsuite><testcase name='a'><failure>only text</failure></testcase></testsuite>", 0, "web :: a: only text"),
    ("<testsuites><testsuite name='load'><error message='cannot import'/></testsuite>"
     "<testsuite><testcase name='a'/></testsuite></testsuites>", 0, "web :: load: cannot import"),
], ids=["testsuite root", "text only", "suite level error"])
def test_failures_win_over_exit_code_zero(tmp_path, body, exit_code, expected):
    make(tmp_path, script=reporting(body, exit_code))
    code, out = dwmt(tmp_path, "draft", "w", "web")
    assert code == 1 and expected in out, f"got {code}:\n{out}"


@pytest.mark.parametrize("script, expected", [
    ("import sys\nprint('the end')\nsys.exit(3)\n", "exited with code 3 but wrote no JUnit report to {report}: the end"),
    ("print('quiet')\n", "exited with code 0 but wrote no JUnit report"),
    (reporting("<testsuites><testcase"), "web: the report is not JUnit XML: "),
    (reporting("<html/>"), "root element is <html>"),
    (reporting("<testsuite><testcase name='a' time='soon'/></testsuite>"), "not JUnit XML: could not convert"),
    (reporting("<testsuite><testcase name='a'/></testsuite>", 3),
     "no failed test in the report, but the command exited with code 3"),
    (reporting("<testsuite/>"), "the filter selected no tests"),
], ids=["no report", "no report exit 0", "broken xml", "not junit", "bad time", "nonzero with green report", "no cases"])
def test_broken_runs_are_never_green(tmp_path, script, expected):
    make(tmp_path, script=script)
    for number in range(2):
        code, out = dwmt(tmp_path, "draft", "w", "web")
        assert code == 3 and expected in out and "cached from" not in out, f"got {code}:\n{out}"


def test_without_report_the_exit_code_decides_and_the_end_of_output_is_shown(tmp_path):
    script = ("import sys\nfrom pathlib import Path\nprint('BEGIN' + 'x' * 3000 + 'THE-END')\n"
              "print('warn', file=sys.stderr)\nsys.exit(int(Path('value.txt').read_text()) - 1)\n")
    make(tmp_path, entry(run=[sys.executable, "run.py"]), script=script)
    code, out = dwmt(tmp_path, "draft", "w", "web")
    assert code == 0 and "web: total 1, passed 1" in out, f"got {code}:\n{out}"
    put(tmp_path / "app", "web/value.txt", "5")
    code, out = dwmt(tmp_path, "draft", "w", "web")
    assert code == 1 and "command exited with code 4" in out and "THE-END" in out and "warn" in out, f"got {code}:\n{out}"
    assert "BEGIN" not in out, out


@pytest.mark.parametrize("name, text", [("value.txt", "1 "), ("package-lock.json", "{}"), ("src/deep/new.ts", "x"),
                                        ("other/coverage/kept.txt", "x")])
def test_any_file_of_the_path_invalidates(tmp_path, name, text):
    make(tmp_path, entry(ignore=["coverage"]))
    dwmt(tmp_path, "draft", "w", "web")
    code, out = dwmt(tmp_path, "draft", "w", "web")
    assert code == 0 and "cached from" in out and runs(tmp_path) == 1, f"runs {runs(tmp_path)}, got {code}:\n{out}"
    put(tmp_path / "app", f"web/{name}", text)
    code, out = dwmt(tmp_path, "draft", "w", "web")
    assert code == 0 and "cached from" not in out and runs(tmp_path) == 2, f"runs {runs(tmp_path)}, got {code}:\n{out}"


@pytest.mark.parametrize("kind", ["draft", "final"])
def test_node_modules_and_ignored_folders_are_not_inputs(tmp_path, kind):
    make(tmp_path, entry(ignore=["coverage", "nested/out"]))
    argv = ["draft", "w", "web"] if kind == "draft" else ["final", "w"]
    dwmt(tmp_path, *argv)
    for name in ("node_modules/a/index.js", "src/node_modules/b.js", "coverage/c.txt", "nested/out/d.txt"):
        put(tmp_path / "app", f"web/{name}", "changed")
    code, out = dwmt(tmp_path, *argv)
    assert code == 0 and "cached from" in out and runs(tmp_path) == 1, f"runs {runs(tmp_path)}, got {code}:\n{out}"


def test_run_command_invalidates(tmp_path):
    make(tmp_path)
    dwmt(tmp_path, "draft", "w", "web")
    changed = entry(run=[sys.executable, "run.py", "{report}", "--more"])
    put(tmp_path / "app", "dwmt.json", json.dumps({"stacks": [changed]}))
    code, out = dwmt(tmp_path, "draft", "w", "web")
    assert code == 0 and "cached from" not in out and runs(tmp_path) == 2, f"runs {runs(tmp_path)}, got {code}:\n{out}"


def test_listed_variable_invalidates_and_an_unlisted_one_does_not(tmp_path):
    make(tmp_path, entry(env=["API_URL"]))
    dwmt(tmp_path, "draft", "w", "web", API_URL="one")
    code, out = dwmt(tmp_path, "draft", "w", "web", API_URL="one", OTHER="two")
    assert code == 0 and "cached from" in out and runs(tmp_path) == 1, f"runs {runs(tmp_path)}, got {code}:\n{out}"
    code, out = dwmt(tmp_path, "draft", "w", "web", API_URL="two")
    assert code == 0 and "cached from" not in out and runs(tmp_path) == 2, f"runs {runs(tmp_path)}, got {code}:\n{out}"


def test_listed_variable_separates_queued_requests(tmp_path, monkeypatch):
    monkeypatch.setenv("DWMT_HOME", str(tmp_path / "home"))
    make(tmp_path, entry(env=["API_URL"]))
    found = []
    for value in ("one", "two", "one"):
        monkeypatch.setenv("API_URL", value)
        found.append(Project(tmp_path / "app").environment())
    assert found[0] and found[0] == found[2] and found[0] != found[1], found


@pytest.mark.parametrize("entries", [
    [{"stack": "command", "run": ["x"]}], [{"stack": "command", "name": "", "run": ["x"]}],
    [{"stack": "command", "name": "web"}], [{"stack": "command", "name": "web", "run": []}],
    [entry(), entry()],
], ids=["no name", "empty name", "no run", "empty run", "same name"])
def test_command_entry_without_a_unique_name_or_run_is_named(tmp_path, entries):
    put(tmp_path / "app", "dwmt.json", json.dumps({"stacks": entries}))
    code, out = dwmt(tmp_path, "final", "w")
    assert code == 3 and 'needs a unique "name" and a non-empty "run"' in out, f"got {code}:\n{out}"


@pytest.mark.parametrize("config, expected", [
    (entry(run="npm test"), "field run must be list of strings"),
    (entry(ignore="coverage"), "field ignore must be list of strings"),
    (dict(entry(), name=5), "field name must be string"),
    ({"stack": "pytest", "run": ["x"]}, "unknown fields ['run']"),
    ({"stack": "pytest", "name": "x"}, "unknown fields ['name']"),
    ({"stack": "flutter", "ignore": []}, "unknown fields ['ignore']"),
])
def test_wrong_fields_are_named(tmp_path, config, expected):
    put(tmp_path / "app", "dwmt.json", json.dumps(config))
    code, out = dwmt(tmp_path, "final", "w")
    assert code == 3 and expected in out, f"got {code}:\n{out}"


def test_only_the_exact_name_selects_the_suite(tmp_path):
    make(tmp_path)
    code, out = dwmt(tmp_path, "draft", "w", "web.a")
    assert code == 3 and "no suite matches 'web.a'. Known: web" in out, f"got {code}:\n{out}"


def test_one_broken_command_does_not_hide_the_other(tmp_path):
    make(tmp_path, entry("gone", run=["no-such-tool-dwmt"]), entry())
    put(tmp_path / "app", "gone/x.txt", "1")
    code, out = dwmt(tmp_path, "final", "w")
    assert code == 3 and "gone: run did not happen: cannot start" in out and "web: total 2" in out, f"got {code}:\n{out}"
    code, out = dwmt(tmp_path, "doctor")
    assert "no-such-tool-dwmt is not on PATH, gone runs will fail" in out, out


def test_timeout_is_reported_for_its_suite(tmp_path):
    make(tmp_path, entry(limit=1), script="import time\ntime.sleep(30)\n")
    code, out = dwmt(tmp_path, "draft", "w", "web")
    assert code == 3 and "web: run did not happen" in out and "did not finish in 1 s" in out, f"got {code}:\n{out}"


def test_program_given_as_a_path_is_taken_from_the_stack_folder(tmp_path):
    name = "go.cmd" if sys.platform == "win32" else "go.sh"
    make(tmp_path, entry(run=[f"./{name}"]))
    script = tmp_path / "app" / "web" / name
    script.write_text("@exit /b 0\n" if sys.platform == "win32" else "#!/bin/sh\nexit 0\n", encoding="utf-8")
    script.chmod(0o755)
    code, out = dwmt(tmp_path, "draft", "w", "web")
    assert code == 0 and "web: total 1, passed 1" in out, f"got {code}:\n{out}"


def test_output_names_the_command_and_no_editor(tmp_path):
    make(tmp_path)
    code, out = dwmt(tmp_path, "draft", "w", "web")
    assert code == 0 and "| tests web |" in out and "| preparing the project |" in out and "editor" not in out, out
    code, out = dwmt(tmp_path, "doctor")
    assert code == 0 and "stacks: web\n" in out, out


@pytest.mark.parametrize("name", ["editor.lock.ts", "editor.lock.test.js", "InitTestSceneHelper.cs", "InitTestScene"])
def test_names_close_to_service_files_are_inputs(tmp_path, name):
    make(tmp_path)
    put(tmp_path / "app", f"web/{name}", "1")
    dwmt(tmp_path, "draft", "w", "web")
    put(tmp_path / "app", f"web/{name}", "2")
    code, out = dwmt(tmp_path, "draft", "w", "web")
    assert code == 0 and runs(tmp_path) == 2, f"runs {runs(tmp_path)}: {out}"


def test_unset_and_empty_variables_differ(tmp_path):
    make(tmp_path, entry(run=[sys.executable, "-c", "import os, sys; sys.exit('MODE' in os.environ)"], env=["MODE"]))
    code, out = dwmt(tmp_path, "draft", "w", "web")
    assert code == 0, out
    code, out = dwmt(tmp_path, "draft", "w", "web", MODE="")
    assert code == 1 and "cached" not in out, out


@pytest.mark.parametrize("mark", ["status='notrun'", "result='suppressed'", "result='skipped'"])
def test_disabled_googletest_case_is_not_passed(tmp_path, mark):
    body = f"<testsuites><testsuite name='s'><testcase name='DISABLED_Pays' {mark}/></testsuite></testsuites>"
    make(tmp_path, script=reporting(body))
    code, out = dwmt(tmp_path, "draft", "w", "web")
    assert "passed 0, failed 0, skipped 1" in out, out


def test_thousands_separator_in_time(tmp_path):
    make(tmp_path, script=reporting("<testsuite name='s'><testcase name='slow' time='1,234.5'/></testsuite>"))
    code, out = dwmt(tmp_path, "draft", "w", "web")
    assert code == 0 and "1234.5 s" in out, out


@pytest.mark.skipif(os.name == "nt", reason="symlinks need a privilege on Windows")
def test_dangling_link_does_not_break_final(tmp_path):
    make(tmp_path)
    os.symlink(tmp_path / "nope", tmp_path / "app" / "web" / "dangling")
    code, out = dwmt(tmp_path, "final", "w")
    assert code == 0, out
