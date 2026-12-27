import errno
import io
import os
import shutil
import stat
import sys
import time

from dwmt.messages import t


class Pipe(io.RawIOBase):
    def __init__(self, target):
        self.target = target
        self.closed_by_reader = False

    def writable(self):
        return True

    def fileno(self):
        return self.target

    def write(self, data):
        if self.closed_by_reader:
            return len(data)
        try:
            return os.write(self.target, data)
        except OSError as error:
            if error.errno not in (errno.EPIPE, errno.EINVAL, errno.ECONNRESET):
                raise
            self.closed_by_reader = True
            return len(data)


def outlive_reader(stream):
    raw = getattr(stream.buffer, "raw", None)
    if not isinstance(raw, io.FileIO):
        return stream
    mode = os.fstat(raw.fileno()).st_mode
    if not stat.S_ISFIFO(mode) and not stat.S_ISSOCK(mode):
        return stream

    return io.TextIOWrapper(io.BufferedWriter(Pipe(raw.fileno())), encoding=stream.encoding, errors=stream.errors,
                            line_buffering=True)


class Screen:
    def __init__(self):
        self.shown = 0
        self.stage_text = ""
        self.plain_stage = ""
        self.leader = ""
        self.merged = 1
        self.began = time.time()
        self.drawn = 0

    def live(self):
        return sys.stdout.isatty()

    def clear(self):
        if self.shown:
            sys.stdout.write("\r" + " " * self.shown + "\r")
            self.shown = 0

    def say(self, text):
        self.clear()
        print(text, flush=True)

    def stage(self, text, leader, merged):
        self.stage_text, self.leader, self.merged = text, leader, merged
        line = f"{leader}|{merged}|{text}"
        if self.live():
            self.draw()
        elif line != self.plain_stage:
            self.plain_stage = line
            self.say(t("status", leader=leader, merged=merged, stage=text, elapsed=self.elapsed()))

    def elapsed(self):
        seconds = int(time.time() - self.began)

        return f"{seconds // 60:02d}:{seconds % 60:02d}"

    def tick(self):
        if self.live() and self.stage_text and time.time() - self.drawn > 0.5:
            self.draw()

    def draw(self):
        line = t("status", leader=self.leader, merged=self.merged, stage=self.stage_text, elapsed=self.elapsed())
        line = line[:shutil.get_terminal_size().columns - 1]
        sys.stdout.write("\r" + line + " " * max(0, self.shown - len(line)))
        sys.stdout.flush()
        self.shown = len(line)
        self.drawn = time.time()


screen = Screen()
