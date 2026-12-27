import pytest

from apps import dwmt, put

BEGIN = b"<!-- dwmt:begin -->"
END = b"<!-- dwmt:end -->"
PLAIN = """<!-- dwmt:begin -->
## Tests

Run tests only through `dwmt`. Do not start the test runner yourself.

- Worker: `dwmt draft <your name> <suite>`, up to three suites or `suite.test`. Only your own suites.
- Lead: `dwmt final lead`, once, after every worker is done and the changes are merged.
- Any other heavy command (build, screenshot): `dwmt script <your name> -- <command>`.
- `dwmt status` shows who holds the lock and who is waiting. It never waits itself.
- A call may wait a long time. Run it in the background or with a long timeout, do not kill it and do not start a second one.
- Do not repeat a red run without changing the code. For a flaky test add `--again "reason"`.
- Exit codes: 0 green, 1 a test failed, 2 the build failed, 3 there is no result to trust, read the message. 3 is never a pass.
<!-- dwmt:end -->"""
CRLF = PLAIN.encode().replace(b"\n", b"\r\n")
BOM = b"\xef\xbb\xbf"


@pytest.fixture
def app(tmp_path):
    put(tmp_path / "app", "pytest.ini", "[pytest]\n")

    return tmp_path


def write(tmp, before):
    path = tmp / "app" / "AGENTS.md"
    if before is not None:
        path.write_bytes(before)
    code, out = dwmt(tmp, "rules", "--write")

    return code, out, path


def test_print_is_english_and_writes_nothing(app):
    code, out = dwmt(app, "rules", DWMT_LANG="ru")
    assert code == 0 and out == PLAIN + "\n", out
    assert not (app / "app" / "AGENTS.md").exists()
    assert not (app / "home").exists()


def test_unity_project(box):
    code, out = box.run("rules")
    expected = PLAIN.replace("the test runner yourself", "the test runner or Play Mode yourself")
    expected = expected.replace("\n<!-- dwmt:end -->", "\n- Do not open a second Unity on this project.\n<!-- dwmt:end -->")
    assert code == 0 and out == expected + "\n", out


@pytest.mark.parametrize("before, after", [
    (None, PLAIN.encode() + b"\n"),
    (b"", PLAIN.encode() + b"\n"),
    (b"# A", b"# A\n\n" + PLAIN.encode() + b"\n"),
    (b"# A\n", b"# A\n\n" + PLAIN.encode() + b"\n"),
    (b"# A\n\n", b"# A\n\n" + PLAIN.encode() + b"\n"),
    (BOM + b"# A\r\nb\r\n", BOM + b"# A\r\nb\r\n\r\n" + CRLF + b"\r\n"),
    (b"# A\r\n\r\n", b"# A\r\n\r\n" + CRLF + b"\r\n"),
    (BOM + BEGIN + b"\r\nold\r\n" + END, BOM + CRLF),
    (b"top \r\n\n" + BEGIN + b"\nold\n" + END + b"\r\ntail\r\n\xff", b"top \r\n\n" + PLAIN.encode() + b"\r\ntail\r\n\xff"),
    (b"use `" + BEGIN + b"` here\n", b"use `" + BEGIN + b"` here\n\n" + PLAIN.encode() + b"\n"),
])
def test_write(app, before, after):
    code, out, path = write(app, before)
    assert code == 0 and "dwmt rules written to" in out, out
    assert path.read_bytes() == after, path.read_bytes()
    stamp = path.stat().st_mtime_ns
    code, out = dwmt(app, "rules", "--write")
    assert code == 0 and "are already up to date" in out, out
    assert path.read_bytes() == after and path.stat().st_mtime_ns == stamp, path.read_bytes()


@pytest.mark.parametrize("before", [
    BEGIN + b"\nx\n",
    b"x\n" + END + b"\n",
    END + b"\nx\n" + BEGIN + b"\n",
    BEGIN + b"\n" + END + b"\n" + BEGIN + b"\n" + END + b"\n",
    BEGIN + b"\n" + BEGIN + b"\n" + END + b"\n",
    BEGIN + b"\n" + END + b"\n" + END + b"\n",
])
def test_broken_markers_leave_the_file(app, before):
    code, out, path = write(app, before)
    assert code == 3 and "expected one pair of markers" in out and str(path) in out, out
    assert path.read_bytes() == before, path.read_bytes()


def test_utf16_is_refused(app):
    before = "# A\n".encode("utf-16")
    code, out, path = write(app, before)
    assert code == 3 and "UTF-16" in out, out
    assert path.read_bytes() == before


def test_version(app):
    code, out = dwmt(app, "--version")
    assert code == 0 and out == "dwmt 0.3.0\n", out


@pytest.mark.parametrize("fence", [b"```", b"~~~~"])
def test_example_inside_a_fence_is_left_alone(app, fence):
    before = b"# A\n\n" + fence + b"md\n" + BEGIN + b"\nkept by hand\n" + END + b"\n" + fence + b"\n"
    code, out, path = write(app, before)
    assert code == 0 and path.read_bytes() == before + b"\n" + PLAIN.encode() + b"\n", path.read_bytes()
    code, out = dwmt(app, "rules", "--write")
    assert code == 0 and "already up to date" in out, out
