import contextlib
import os
import time

from dwmt import system
from dwmt.errors import Expired, Infra
from dwmt.files import patient, remove, write_atomic
from dwmt.messages import t
from dwmt.output import screen

POLL = 0.2
SAY_EVERY = 60
SLOTS = 2
EMPTY_GRACE = 5
REUSE_MARGIN = 2


def read_lock(path):
    try:
        return patient(lambda: path.read_text(encoding="utf-8", errors="replace")).strip()
    except FileNotFoundError:
        return ""


def owner_of(path):
    try:
        parts = read_lock(path).split()
    except PermissionError:
        parts = []
    if parts and parts[-1].startswith("@"):
        parts.pop()

    return " ".join(parts[1:]) or t("lock_neighbour")


def alive(path, holder):
    parts = holder.split()
    if not parts[0].isdigit():
        raise Infra(t("lock_format", path=path, holder=holder))
    born = system.process_started(int(parts[0]))
    if not born:
        return False
    if parts[-1].startswith("@"):
        return parts[-1] == f"@{born}"

    return system.started_at(int(parts[0])) <= path.stat().st_mtime + REUSE_MARGIN


def held(path):
    try:
        holder = read_lock(path)
        return bool(holder) and alive(path, holder)
    except (PermissionError, FileNotFoundError):
        return True


def create(path, text):
    temp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temp.write_text(text, encoding="utf-8")
    try:
        try:
            os.link(temp, path)
        except (FileExistsError, PermissionError):
            return False
        except OSError:
            try:
                with path.open("x", encoding="utf-8") as stream:
                    stream.write(text)
            except FileExistsError:
                return False
    finally:
        remove(temp)

    return True


def try_lock(path, owner):
    path.parent.mkdir(parents=True, exist_ok=True)
    with system.mutex(path):
        try:
            holder = read_lock(path)
            if holder:
                if alive(path, holder) or read_lock(path) != holder:
                    return False
                screen.say(t("lock_stale", holder=holder))
                remove(path)
            elif path.exists():
                if time.time() - path.stat().st_mtime < EMPTY_GRACE:
                    return False
                screen.say(t("lock_empty", path=path))
                remove(path)
        except (PermissionError, FileNotFoundError):
            return False

        return create(path, f"{os.getpid()} {owner} @{system.process_started(os.getpid())}")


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
