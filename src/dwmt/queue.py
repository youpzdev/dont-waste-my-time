import contextlib
import json
import os
import time
import uuid

from dwmt import blocked, system
from dwmt.errors import BuildFailed, Expired, Infra, describe_crash
from dwmt.files import changed, fingerprint, load_state, read_json, remove, write_atomic
from dwmt.locks import POLL, Waiter, held, owner_of, read_lock, slot, try_lock, unlock
from dwmt.messages import t
from dwmt.output import screen
from dwmt.stacks.unity import Unity
from dwmt.stats import journal

AGAIN_LIMIT = 2
DRAFT_LIMIT = 3
SETTLE = 3
PATIENCE = 10


def summarize(outcome):
    cases = outcome["cases"]
    return {"total": len(cases), "passed": sum(item["status"] == "Passed" for item in cases),
            "failed": [item for item in cases if item["status"] == "Failed"],
            "skipped": sum(item["status"] not in ("Passed", "Failed") for item in cases),
            "seconds": outcome["seconds"], "cases": cases}


def narrow(entry, stack, suite, part):
    cases = [item for item in entry["cases"] if item.get("stray") or stack.selects(suite, part, item["name"])]

    return summarize({"cases": cases, "seconds": sum(item["seconds"] for item in cases)})


def urgency(cache, key):
    known = cache.get(key)
    if not known:
        return 2, 0

    return (0 if known["failed"] else 1), known["seconds"]


def select(project, request, cache):
    jobs = project.every()
    request["jobs"], request["skipped"], request["why"] = jobs, [], []
    if request["kind"] == "final":
        return
    manifests = cache.get("#files", {})
    skip = set()
    for index, stack in enumerate(project.stacks):
        if stack.name != "pytest" or request["again"]:
            continue
        since = {}
        for job in jobs:
            known = cache.get(project.key(*job))
            if job[0] == index and known and not known["failed"] and known["inputs"] in manifests:
                since[job[1]] = manifests[known["inputs"]]
        if not since:
            continue
        selected, reason = stack.affected(since)
        if reason:
            request["why"].append(t("affected_all", reason=reason))
        skip |= {(index, suite, "") for suite in since if suite not in selected}
    request["jobs"] = [job for job in jobs if job not in skip]
    request["skipped"] = [job[1] for job in jobs if job in skip]


class Batch:
    def __init__(self, project, requests, waiter, leader, nested=False):
        self.project = project
        self.nested = nested
        self.moved = {}
        self.later = {}
        self.settled = set()
        self.answers = {}
        self.seals = {}
        self.disturbed = []
        self.repeated = False
        self.empty = []
        self.leader = leader
        self.requests = requests
        self.waiter = waiter
        self.started = time.time()
        self.id = uuid.uuid4().hex[:8]
        self.build_seconds = 0
        self.run_seconds = 0
        self.test_seconds = 0
        self.builds_skipped = 0
        self.builds = 0
        self.grouped = 0
        self.done = {}
        self.cached = {}
        self.refused = {}
        self.tree = ""

    def stage(self, text):
        screen.stage(text, self.leader, len(self.requests))
        write_atomic(self.project.status, {"leader": self.leader, "merged": len(self.requests), "stage": text,
                                            "ids": [request["id"] for request in self.requests]})

    def split(self, jobs, cache, hashes):
        todo = set()
        self.refused = {pair: text for pair, text in self.refused.items() if pair[1] not in jobs}
        self.cached = {job: known for job, known in self.cached.items() if job not in jobs}
        for request in self.requests:
            for job in request["jobs"]:
                if job not in jobs:
                    continue
                key = self.project.key(*job)
                known = cache.get(key)
                moved = request["kind"] == "final" and known and known["tree"] != self.tree
                if not known or known["inputs"] != hashes[job] or moved:
                    todo.add(job)
                elif request["again"]:
                    if not known["failed"] or known["again"] < AGAIN_LIMIT:
                        todo.add(job)
                    else:
                        self.refused[(request["id"], job)] = t("again_spent", suite=job[1], used=known["again"],
                                                               limit=AGAIN_LIMIT)
        self.cached.update({job: cache[self.project.key(*job)] for job in jobs if job not in todo})

        return todo

    def slot(self, owner, need_mb):
        return contextlib.nullcontext() if self.nested else slot(owner, need_mb, self.waiter)

    def plan(self, cache):
        self.project.forget()
        for request in self.requests:
            if request["kind"] in ("final", "affected"):
                select(self.project, request, cache)
        if any(request["kind"] == "final" for request in self.requests):
            self.tree = self.project.tree()

        self.empty = []
        if any(request["kind"] != "draft" for request in self.requests):
            self.empty = [t("stack_empty", stack=stack.label(), path=stack.path)
                          for stack in self.project.stacks if not stack.suites()]

        return list(dict.fromkeys(job for request in self.requests for job in request["jobs"]))

    def execute(self):
        cache = load_state(self.project.cache) or {}
        for last in (False, True):
            planned = self.plan(cache)
            strict = {job for request in self.requests if request["kind"] != "draft" for job in request["jobs"]}
            jobs = [job for job in planned if job not in self.settled or job in strict]
            before, unsettled = self.settle(jobs, cache)
            hashes = {job: fingerprint(found) for job, found in before.items()}
            todo = self.split(jobs, cache, hashes)
            if not todo:
                return
            self.perform(jobs, todo, cache)
            self.project.forget()
            doubts = self.judge(jobs, strict, before, self.project.manifests(jobs), unsettled)
            self.remember(cache, before, hashes, todo, doubts)
            self.settled.update(job for job in jobs if job not in doubts)
            if not doubts:
                return
            self.answers = {request["id"]: self.answer(request) for request in self.requests
                            if request["kind"] == "draft" and self.settled.issuperset(request["jobs"])}
            names = sorted({name for found in doubts.values() for name in found})
            self.disturbed = names[:5]
            if last:
                self.moved = doubts
            else:
                self.repeated = True
                screen.say(t("inputs_retry", files=", ".join(names[:5])))

    def settle(self, jobs, cache):
        for left in reversed(range(SETTLE)):
            before = self.project.manifests(jobs)
            todo = self.split(jobs, cache, {job: fingerprint(found) for job, found in before.items()})
            if not todo:
                return before, {}
            built = {job[0] for job in todo}
            self.build(built)
            self.seals = {index: stack.seal() for index, stack in enumerate(self.project.stacks)}
            compiled = [job for job in jobs if self.project.stacks[job[0]].compiled]
            tree = self.project.tree() if self.tree else ""
            after = self.project.manifests(compiled)
            moved = {job: names for job in compiled
                     if (names := self.project.stacks[job[0]].disturbed(before[job], after[job]))}
            if not moved:
                self.tree = tree
                for index in built:
                    self.project.stacks[index].confirm()
                return {**before, **after}, {}
            if left:
                names = sorted({name for found in moved.values() for name in found})
                screen.say(t("inputs_rebuild", files=", ".join(names[:5])))

        return before, moved

    def judge(self, jobs, strict, before, after, unsettled):
        doubts = {}
        seals = {index: self.project.stacks[index].seal() for index in {job[0] for job in jobs}}
        for job in jobs:
            self.later.pop(job, None)
            names = changed(before[job], after[job])
            stack = self.project.stacks[job[0]]
            old, new = self.seals[job[0]], seals[job[0]]
            if old and (not new or old["code"] != new["code"]):
                doubt = names or [stack.compiled]
            elif not old or job in unsettled or job in strict:
                doubt = names or unsettled.get(job)
            else:
                doubt = stack.doubt(job[1], names, before[job], after[job], old["readers"] | new["readers"])
            if doubt:
                doubts[job] = doubt
            elif names:
                self.later[job] = names

        return doubts

    def build(self, indexes):
        with self.slot(f"dwmt-{self.leader}", 0):
            self.stage(t(self.project.preparing()))
            began, held = time.time(), self.waiter.total()
            for index in sorted(indexes):
                stack = self.project.stacks[index]
                stack.build(self.waiter)
                if isinstance(stack, Unity):
                    self.builds_skipped += stack.skipped_build
                    self.builds += not stack.skipped_build
            self.build_seconds += time.time() - began - (self.waiter.total() - held)

    def perform(self, jobs, todo, cache):
        owner = f"dwmt-{self.leader}"
        for index, stack in enumerate(self.project.stacks):
            wanted = {(job[1], job[2]): job for job in jobs if job in todo and job[0] == index}
            covered = {key for key in wanted if key[1] and (key[0], "") in wanted}
            run = sorted((key for key in wanted if key not in covered), key=lambda key: urgency(cache, self.project.key(index, *key)))
            if not run:
                continue
            with self.slot(owner, stack.min_free_mb):
                self.stage(t("stage_tests", stack=stack.label()))
                began, held = time.time(), self.waiter.total()
                results = stack.run(run, self.waiter)
                self.run_seconds += time.time() - began - (self.waiter.total() - held)
            if isinstance(stack, Unity):
                self.grouped += len(run) - len({suite.split("/")[0] for suite, part in run})
            for key in wanted:
                result = results[(key[0], "")] if key in covered else results[key]
                if "infra" not in result:
                    result = narrow(result, stack, *key) if key in covered else summarize(result)
                    if key not in covered:
                        self.test_seconds += result["seconds"]
                self.done[wanted[key]] = result

    def remember(self, cache, before, hashes, todo, doubts):
        manifests = cache.get("#files", {})
        for job in todo:
            key = self.project.key(*job)
            result = self.done[job]
            known = cache.get(key)
            same = bool(known) and known["inputs"] == hashes[job]
            used = known["again"] + bool(known["failed"]) if same else 0
            if job in doubts:
                cache.pop(key, None)
                continue
            if "infra" in result or not result["total"]:
                continue
            if self.project.stacks[job[0]].name == "pytest":
                manifests[hashes[job]] = before[job]
            cache[key] = dict(result, inputs=hashes[job], tree=self.tree, at=time.strftime("%d.%m %H:%M"), again=used)
        used = {entry["inputs"] for key, entry in cache.items() if key != "#files"}
        cache["#files"] = {digest: found for digest, found in manifests.items() if digest in used}
        write_atomic(self.project.cache, cache)

    def answer(self, request):
        trouble = ""
        lines, failures, code, hits, saved, shared, saved_shared = [], [], 0, 0, 0, 0, 0
        for job in request["jobs"]:
            index, suite, part = job
            title = f"{suite}.{part}" if part else suite
            source = ""
            if job in self.cached:
                result = self.cached[job]
                source = t("cached_from", at=result["at"])
                hits += 1
                saved += result["seconds"]
            else:
                result = self.done[job]
                earlier = self.requests[:self.requests.index(request)]
                if "infra" not in result and any(job in other["jobs"] for other in earlier):
                    shared += 1
                    saved_shared += result["seconds"]
            if "infra" in result:
                lines.append(t("not_run", title=title, reason=result["infra"]))
                trouble = trouble or result["infra"]
                code = 3
                continue
            lines.append(t("result", title=title, total=result["total"], passed=result["passed"],
                           failed=len(result["failed"]), skipped=result["skipped"], seconds=f"{result['seconds']:.1f}",
                           source=source))
            if result["failed"]:
                code = max(code, 1)
            if not result["total"]:
                lines.append(t("empty_filter", title=title))
                trouble = trouble or t("trouble_filter")
                code = 3
            failures += [f"  {title} :: {item['name']}: {item['message']}" for item in result["failed"]]
            if (request["id"], job) in self.refused:
                lines.append(self.refused[(request["id"], job)])
        if failures:
            lines += [t("failures", count=len(failures)), *failures]
        if not request["jobs"] and not request.get("skipped"):
            lines.append(t("no_tests", root=self.project.root))
            trouble = t("trouble_empty")
            code = 3
        elif request["kind"] != "draft":
            lines += self.empty
        lines += request.get("why", [])
        if request.get("skipped"):
            lines.append(t("not_selected", count=len(request["skipped"]), suites=", ".join(request["skipped"])))
        if not request["jobs"] and request.get("skipped"):
            lines.append(t("nothing_to_do"))
        for found, key in ((self.moved, "inputs_moved"), (self.later, "inputs_later")):
            names = sorted({name for job in request["jobs"] for name in found.get(job, ())})
            if names:
                lines.append(t(key, files=", ".join(names[:5]) + (f" (+{len(names) - 5})" if len(names) > 5 else "")))
        if any(job in self.moved for job in request["jobs"]):
            code = code or 3
            trouble = trouble or t("trouble_moved")
        figures = {"cached": hits, "saved_cache": saved, "shared": shared, "saved_shared": saved_shared,
                   "trouble": trouble[:400]}

        return code, lines, figures

    def finish(self, request, code, lines, figures):
        report = {"code": code, "lines": lines}
        journal(self.project, who=request["who"], kind=request["kind"], code=code, batch=self.id,
                merged=len(self.requests), waits=blocked.attribute(self.project, request["time"], self.started, time.time()), build=self.build_seconds,
                run=self.run_seconds, tests=self.test_seconds, builds=self.builds, skipped_builds=self.builds_skipped,
                grouped=self.grouped, jobs=len(request["jobs"]), again=request["again"],
                repeated=self.repeated, kept=bool(self.later) and not self.repeated, disturbed=self.disturbed, **figures)
        write_atomic(self.project.results / f"{request['id']}.json", report)
        remove(self.project.queue / f"{request['id']}.json")


def pending(project):
    found = []
    for path in project.results.glob("*.json"):
        with contextlib.suppress(FileNotFoundError):
            if time.time() - path.stat().st_mtime > 86400:
                remove(path)
    for path in sorted(project.queue.glob("*.json")):
        request = load_state(path)
        if request is None:
            continue
        if system.process_started(request["pid"]) != request["born"]:
            screen.say(t("request_dropped", who=request["who"], pid=request["pid"]))
            remove(path)
        elif request["kind"] != "script" and not (project.results / path.name).exists():
            found.append(request)

    return sorted(found, key=lambda request: request["time"])


def lead(project, own, waiter, leader, nested):
    environment = project.environment()
    requests = [request for request in pending(project)
                if request["id"] == own or not nested and request["environment"] == environment]
    batch = Batch(project, requests, waiter, leader, nested)
    empty = {"cached": 0, "saved_cache": 0, "shared": 0, "saved_shared": 0}
    try:
        for request in requests:
            if request["kind"] == "draft":
                request["jobs"] = [tuple(job) for job in request["jobs"]]
            else:
                request["jobs"] = []
        screen.say(t("leading", count=len(requests), names=", ".join(request["who"] for request in requests)))
        batch.execute()
        answers = [(request, *batch.answer(request)) for request in requests]
    except Expired:
        blocked.append(project, waiter.flush())
        remove(project.queue / f"{own}.json")
        raise
    except BuildFailed as error:
        failed = 2, [t("build_failed", count=len(error.errors)), *error.errors], dict(empty, trouble=error.errors[0][:400])
        answers = [(request, *batch.answers.get(request["id"], failed)) for request in requests]
    except Infra as error:
        failed = 3, [t("infra", error=error)], dict(empty, trouble=str(error)[:400])
        answers = [(request, *batch.answers.get(request["id"], failed)) for request in requests]
    except Exception as error:
        answers = [(request, 3, [describe_crash(error)], dict(empty, trouble=describe_crash(error)[:400])) for request in requests]
    blocked.append(project, waiter.flush())
    for answer in answers:
        batch.finish(*answer)


class Turn:
    def __init__(self, project, request):
        self.project = project
        self.request = request
        self.idle = {}

    def ahead(self):
        found = []
        for path in sorted(self.project.queue.glob("*.json")):
            if path.stem >= self.request["id"]:
                break
            if self.idle.get(path.stem, 0) >= PATIENCE or (self.project.results / path.name).exists():
                continue
            other = load_state(path)
            if other and system.process_started(other["pid"]) == other["born"]:
                found.append(other)

        return found

    def merges(self, other):
        if "script" in (other["kind"], self.request["kind"]):
            return False

        return other["environment"] == self.request["environment"]

    def come(self, waiter):
        ahead = self.ahead()
        if all(self.merges(other) for other in ahead):
            return True
        if held(self.project.lock):
            watch(self.project, waiter)
        else:
            first = ahead[0]
            self.idle[first["id"]] = self.idle.get(first["id"], 0) + POLL
            waiter.wait(t("turn", who=first["who"]), "lock", quiet=5)

        return False


def watch(project, waiter):
    status = load_state(project.status)
    holder = owner_of(project.lock)
    if status and "stage" in status:
        screen.stage(status["stage"], status["leader"], status["merged"])
    if status and "reason" in status:
        waiter.wait(t("leader_waits", holder=holder, reason=status["reason"]), "lock", quiet=5)
    else:
        waiter.wait(t("lock_held", holder=holder), "lock", quiet=5)


def nested_in_script(project):
    return (os.environ.get("DWMT_LOCKED") == str(project.lock)
            and read_lock(project.lock) == os.environ.get("DWMT_HOLDER"))


def ticket(who, kind):
    return {"id": f"{time.time():.6f}-{uuid.uuid4().hex[:6]}", "who": who, "kind": kind, "pid": os.getpid(),
            "born": system.process_started(os.getpid()), "time": time.time()}


def submit(project, kind, who, filters, again, wait):
    jobs = []
    if kind == "draft":
        if not filters:
            raise Infra(t("draft_empty"))
        if len(filters) > DRAFT_LIMIT:
            raise Infra(t("draft_many", limit=DRAFT_LIMIT, count=len(filters)))
        jobs = list(dict.fromkeys(project.resolve(text) for text in filters))
    request = dict(ticket(who, kind), jobs=jobs, again=again, environment=project.environment())
    mine = project.queue / f"{request['id']}.json"
    answer = project.results / mine.name
    if kind == "draft" and not again:
        batch = Batch(project, [request], None, who)
        if not batch.split(jobs, load_state(project.cache) or {}, project.hashes(jobs)):
            batch.finish(request, *batch.answer(request))
            report = read_json(answer)
            remove(answer)
            screen.say("\n".join(report["lines"]))
            return report["code"]
    write_atomic(mine, request)
    waiter = Waiter(project.status, wait)
    nested = nested_in_script(project)
    lock = project.lock.with_name(project.lock.name + ".nested") if nested else project.lock
    turn = Turn(project, request)
    try:
        while not answer.exists():
            if not nested and not turn.come(waiter):
                continue
            if try_lock(lock, f"dwmt-{who}"):
                waiter.leading = True
                try:
                    if not answer.exists():
                        lead(project, request["id"], waiter, who, nested)
                finally:
                    waiter.leading = False
                    try:
                        remove(project.status)
                    finally:
                        unlock(lock)
                continue
            watch(project, waiter)
        report = read_json(answer)
    except Expired:
        if waiter.leading or any(cause != "lock" for cause, start, end in waiter.spans):
            blocked.append(project, waiter.flush())
        now = time.time()
        journal(project, who=who, kind=kind, code=3, batch=uuid.uuid4().hex[:8], merged=1,
                waits=blocked.attribute(project, request["time"], now, now), jobs=len(jobs))
        raise
    finally:
        remove(mine)
    remove(answer)
    screen.say("\n".join(report["lines"]))

    return report["code"]


def check_left_playing(stack):
    try:
        if stack.play_mode() != "stopped":
            screen.say(t("script_play"))
    except Infra as error:
        screen.say(t("script_unseen", error=error))


def script(project, who, command, wait, limit):
    if not command:
        raise Infra(t("script_empty"))
    if nested_in_script(project):
        raise Infra(t("script_nested"))
    waiter = Waiter(project.status, wait)
    arrived, build, spent, code = time.time(), 0, 0, 3
    waited, locked, skipped, built = 0, False, 0, 0
    request = ticket(who, "script")
    mine = project.queue / f"{request['id']}.json"
    write_atomic(mine, request)
    try:
        turn = Turn(project, request)
        while True:
            if not turn.come(waiter):
                continue
            if try_lock(project.lock, f"dwmt-{who}"):
                break
            waiter.wait(t("lock_held", holder=owner_of(project.lock)), "lock", quiet=5)
        locked = waiter.leading = True
        waited = time.time() - arrived
        write_atomic(project.status, {"ids": [request["id"]]})
        with slot(f"dwmt-{who}", max(stack.min_free_mb for stack in project.stacks), waiter):
            screen.stage(t(project.preparing()), who, 1)
            began, held = time.time(), waiter.total()
            try:
                for stack in project.stacks:
                    stack.build(waiter)
                    if isinstance(stack, Unity):
                        skipped += stack.skipped_build
                        built += not stack.skipped_build
            except BuildFailed as error:
                code = 2
                screen.say("\n".join([t("build_failed", count=len(error.errors)), *error.errors]))
                return code
            build = time.time() - began - (waiter.total() - held)
            began = time.time()
            screen.stage(t("stage_script"), who, 1)
            screen.clear()
            environment = dict(os.environ, DWMT_LOCKED=str(project.lock), DWMT_HOLDER=read_lock(project.lock))
            result, _, _ = system.spawn(command, os.getcwd(), limit, lambda: None, capture=False, env=environment)
            spent = time.time() - began
            code = 0 if result == 0 else 1
            if result:
                screen.say(t("script_code", code=result))
            for stack in project.stacks:
                if isinstance(stack, Unity):
                    check_left_playing(stack)
    finally:
        screen.clear()
        remove(mine)
        if locked:
            try:
                remove(project.status)
            finally:
                unlock(project.lock)
        blocked.append(project, waiter.flush())
        journal(project, who=who, kind="script", code=code, batch=uuid.uuid4().hex[:8], merged=1,
                waits=blocked.attribute(project, arrived, arrived + waited, time.time()), build=build, run=spent, tests=spent, builds=built, skipped_builds=skipped)

    return code
