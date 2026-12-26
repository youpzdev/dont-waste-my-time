import codecs
import re

from dwmt.errors import Infra
from dwmt.messages import t
from dwmt.output import screen
from dwmt.stacks.unity import Unity

BEGIN = "<!-- dwmt:begin -->"
END = "<!-- dwmt:end -->"
FENCE = re.compile(rb"^ {0,3}(`{3,}|~{3,})[^\n]*\n.*?^ {0,3}\1[`~]*[ \t]*\r?$", re.MULTILINE | re.DOTALL)
TEXT = """## Tests

Run tests only through `dwmt`. Do not start the test runner{unity} yourself.

- Worker: `dwmt draft <your name> <suite>`, up to three suites or `suite.test`. Only your own suites.
- Lead: `dwmt final lead`, once, after every worker is done and the changes are merged.
- Any other heavy command (build, screenshot): `dwmt script <your name> -- <command>`.
- `dwmt status` shows who holds the lock and who is waiting. It never waits itself.
- A call may wait a long time. Run it in the background or with a long timeout, do not kill it and do not start a second one.
- Do not repeat a red run without changing the code. For a flaky test add `--again "reason"`.
- Exit codes: 0 green, 1 a test failed, 2 the build failed, 3 there is no result to trust, read the message. 3 is never a pass."""


def block(project):
    unity = any(isinstance(stack, Unity) for stack in project.stacks)
    text = TEXT.replace("{unity}", " or Play Mode" if unity else "")
    if unity:
        text += "\n- Do not open a second Unity on this project."

    return f"{BEGIN}\n{text}\n{END}"


def markers(body, marker):
    fences = [found.span() for found in FENCE.finditer(body)]
    found = re.finditer(rb"^" + re.escape(marker.encode()) + rb"[ \t]*(?=\r?$)", body, re.MULTILINE)

    return [item for item in found if not any(start < item.start() < end for start, end in fences)]


def newline_after(body, start):
    found = body.find(b"\n", start)

    return b"\r\n" if found > 0 and body[found - 1:found] == b"\r" else b"\n"


def merge(path, data, text):
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        raise Infra(f"{path}: UTF-16 file, save it as UTF-8")
    bom = codecs.BOM_UTF8 if data.startswith(codecs.BOM_UTF8) else b""
    body = data[len(bom):]
    begins, ends = markers(body, BEGIN), markers(body, END)
    if not begins and not ends:
        newline = newline_after(body, 0)
        if not body or body.endswith((b"\n\n", b"\n\r\n")):
            gap = b""
        else:
            gap = newline if body.endswith(b"\n") else newline * 2

        return data + gap + text.encode().replace(b"\n", newline) + newline
    if len(begins) != 1 or len(ends) != 1 or begins[0].start() > ends[0].start():
        raise Infra(t("rules_broken", path=path, begin=BEGIN, end=END, begins=len(begins), ends=len(ends)))
    newline = newline_after(body, begins[0].start())

    return bom + body[:begins[0].start()] + text.encode().replace(b"\n", newline) + body[ends[0].end():]


def report(project, write):
    text = block(project)
    if not write:
        screen.say(text)
        return 0
    path = project.root / "AGENTS.md"
    exists = path.exists()
    data = path.read_bytes() if exists else b""
    merged = merge(path, data, text)
    if exists and merged == data:
        screen.say(t("rules_same", path=path))
        return 0
    path.write_bytes(merged)
    screen.say(t("rules_written", path=path))

    return 0
