import contextlib
import os
import time

from dwmt import system
from dwmt.errors import Expired, Infra
from dwmt.files import remove, write_atomic
from dwmt.messages import t
from dwmt.output import screen

POLL = 0.2
SAY_EVERY = 60
SLOTS = 2


def read_lock(path):
    try:
        return path.read_text(encoding="utf-8").strip()
    except (FileNotFoundError, PermissionError):
        return ""


def owner_of(path):
    holder = read_lock(path).split(" ", 1)

    return holder[-1] if holder[0] else t("lock_neighbour")


def try_lock(path, owner):
    path.parent.mkdir(parents=True, exist_ok=True)
    with system.mutex(path):
        holder = read_lock(path)
        if holder:
            pid = holder.split()[0]
            if not pid.isdigit():
                raise Infra(t("lock_format", path=path, holder=holder))
            if system.process_started(int(pid)) or read_lock(path) != holder:
                return False
            screen.say(t("lock_stale", holder=holder))
            remove(path)
        try:
            handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except (FileExistsError, PermissionError):
            return False
        os.write(handle, f"{os.getpid()} {owner}".encode())
        os.close(handle)

    return True


def unlock(path):
    if read_lock(path).split()[:1] == [str(os.getpid())]:
        remove(path)


class Waiter:
    def __init__(self, status, limit):
        self.status = status
        self.end = time.time() + limit
        self.limit = limit
        self.said = 0
        self.reason = ""
        self.since = 0
        self.leading = False
        self.spans = []
        self.last = 0

    def account(self, cause, start):
        end = time.time()
        if self.spans and self.spans[-1][0] == cause and start - self.spans[-1][2] < 10:
            self.spans[-1][2] = end
        else:
            self.spans.append([cause, start, end])

    def total(self):
        return sum(end - start for cause, start, end in self.spans)

    def flush(self):
        spans, self.spans = self.spans, []

        return spans

    def wait(self, reason, cause, quiet=0):
        now = time.time()
        if reason != self.reason:
            self.reason, self.since, self.said = reason, now, 0
        if now - self.since >= quiet and now - self.said >= SAY_EVERY:
            screen.say(t("waiting", reason=reason, left=f"{max(0, self.end - now):.0f}", limit=self.limit))
            self.said = now
            if self.leading:
                write_atomic(self.status, {"reason": reason})
        if now > self.end:
            raise Expired(t("expired", limit=self.limit, reason=reason))
        if screen.live():
            screen.stage(t(f"cause_{cause}"), screen.leader, screen.merged)
        screen.tick()
        time.sleep(POLL)
        self.account(cause, now)


@contextlib.contextmanager
def slot(owner, need_mb, waiter):
    while True:
        folder = system.home() / "slots"
        taken = next((path for path in (folder / f"{number}" for number in range(SLOTS)) if try_lock(path, owner)), None)
        if not taken:
            waiter.wait(t("slots_busy", slots=SLOTS), "slot")
            continue
        available = system.free_mb() if need_mb else 0
        if available >= need_mb:
            break
        unlock(taken)
        waiter.wait(t("low_memory", free=available, need=need_mb), "slot")
    try:
        yield
    finally:
        unlock(taken)
