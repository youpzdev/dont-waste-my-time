import time

from dwmt import system
from dwmt.errors import Infra
from dwmt.files import read_json
from dwmt.locks import EMPTY_GRACE, SLOTS, alive, owner_of, read_lock
from dwmt.messages import t
from dwmt.output import screen


def inspect(path):
    try:
        holder = read_lock(path)
        since = path.stat().st_mtime
        if not holder:
            return (True, t("lock_neighbour"), since) if time.time() - since < EMPTY_GRACE else None
        if alive(path, holder):
            return True, owner_of(path), since
        if read_lock(path) != holder:
            return inspect(path)

        return False, owner_of(path), since
    except FileNotFoundError:
        return None


def load(path):
    try:
        data = read_json(path)
    except ValueError as error:
        raise Infra(f"{path}: {error}")
    if data is not None and not isinstance(data, dict):
        raise Infra(f"{path}: expected an object, got {type(data).__name__}")

    return data


def minutes(since):
    return int(max(0, time.time() - since) // 60)


def progress(path, locked_at):
    try:
        if path.stat().st_mtime < locked_at:
            return []
    except FileNotFoundError:
        return []
    status = load(path) or {}
    if "stage" in status:
        screen.say(t("status_stage", stage=status["stage"], merged=status["merged"]))
    if "reason" in status:
        screen.say(t("status_reason", reason=status["reason"]))

    return status.get("ids", [])


def waiting(project):
    found = []
    for path in project.queue.glob("*.json"):
        request = load(path)
        if request is None or system.process_started(request["pid"]) != request["born"]:
            continue
        if not (project.results / path.name).exists():
            found.append(request)

    return sorted(found, key=lambda request: request["time"])


def what(request):
    if request["kind"] != "draft":
        return request["kind"]

    return ", ".join(f"{suite}.{part}" if part else suite for index, suite, part in request["jobs"])


def report(project):
    lock, running = inspect(project.lock), []
    if not lock:
        screen.say(t("status_free"))
    else:
        held, holder, since = lock
        if held:
            screen.say(t("status_held", holder=holder, minutes=minutes(since)))
            running = progress(project.status, since)
        else:
            screen.say(t("status_stale", holder=holder))
    requests = waiting(project)
    screen.say(t("status_queue", count=len(requests)))
    for request in requests:
        screen.say("  " + t("status_request", who=request["who"], what=what(request), minutes=minutes(request["time"]),
                              state=t("status_running" if request["id"] in running else "status_waiting")))
    slots = [inspect(system.home() / "slots" / f"{number}") for number in range(SLOTS)]
    screen.say(t("status_slots", busy=sum(bool(found) and found[0] for found in slots), slots=SLOTS))

    return 0
