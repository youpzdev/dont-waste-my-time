import subprocess
import sys
import time

from box import HERE


def test_torn_blocked_line_is_skipped_with_a_warning(box):
    box.run("draft", "w", "ATests")
    (box.state() / "blocked.jsonl").write_text('["lock", 1.0', encoding="utf-8")
    code, out = box.run("draft", "w", "BTests")
    assert code == 0 and "line 1 is broken" in out, f"got {code}:\n{out}"


def test_torn_journal_line_does_not_eat_the_next_one(box):
    box.run("draft", "w", "ATests")
    with (box.state() / "journal.jsonl").open("a", encoding="utf-8") as stream:
        stream.write('{"who": ')
    box.run("draft", "w", "BTests")
    code, out = box.run("stats")
    assert code == 0 and "2 request(s)" in out and "broken" in out, out


def test_broken_cache_is_set_aside(box):
    box.run("draft", "w", "ATests")
    (box.state() / "cache.json").write_text("", encoding="utf-8")
    code, out = box.run("draft", "w", "BTests")
    assert code == 0 and "moved to" in out and (box.state() / "cache.json.broken").exists(), f"got {code}:\n{out}"


WRITERS = 3
LINES = 400


def together(box, code, path):
    go = str(time.time() + 1.5)
    writers = [subprocess.Popen([sys.executable, "-c", code, str(path), str(number), go], env=box.environment())
               for number in range(WRITERS)]
    assert [writer.wait(60) for writer in writers] == [0] * WRITERS


def test_processes_appending_together_lose_no_lines(box):
    path = box.path / "journal.jsonl"
    together(box, "import sys, time, pathlib\nfrom dwmt.files import append_lines\n"
                  "while time.time() < float(sys.argv[3]): pass\n"
                  f"for step in range({LINES}): append_lines(pathlib.Path(sys.argv[1]), [f'{{sys.argv[2]}} {{step}}'])", path)
    lines = path.read_text(encoding="utf-8").splitlines()
    assert (len(lines), len(set(lines))) == (WRITERS * LINES, WRITERS * LINES)


def test_fake_editors_logging_together_lose_no_lines(box):
    together(box, f"import runpy, sys, time\nbox, who, go = sys.argv[1:]\nsys.argv = ['fake', box, 'status', '--project-path', box]\n"
                  f"sys.path.insert(0, {str(HERE)!r})\nimport contextlib, io\nwhile time.time() < float(go): pass\n"
                  f"for step in range({LINES // 4}):\n"
                  "    with contextlib.suppress(SystemExit), contextlib.redirect_stdout(io.StringIO()):\n"
                  f"        runpy.run_path({str(HERE / 'fake_unity.py')!r})", box.path)
    assert len(box.log("status")) == WRITERS * (LINES // 4), len(box.log())
