import contextlib
import json
import os
import time
import traceback
import uuid

from dwmt import blocked, system
from dwmt.errors import BuildFailed, Expired, Infra
from dwmt.files import read_json, remove, write_atomic
from dwmt.locks import Waiter, owner_of, read_lock, slot, try_lock, unlock
from dwmt.messages import t
from dwmt.output import screen
from dwmt.stacks.unity import Unity
from dwmt.stats import journal

AGAIN_LIMIT = 2
DRAFT_LIMIT = 3


def summarize(outcome):
    cases = outcome["cases"]
    return {"total": len(cases), "passed": sum(item["status"] == "Passed" for item in cases),
            "failed": [item for item in cases if item["status"] == "Failed"],
            "skipped": sum(item["status"] not in ("Passed", "Failed") for item in cases),
            "seconds": outcome["seconds"], "cases": cases}


def narrow(entry, part):
    cases = [item for item in entry["cases"] if part.lower() in item["name"].lower()]

    return summarize({"cases": cases, "seconds": sum(item["seconds"] for item in cases)})


def urgency(cache, key):
    known = cache.get(key)
    if not known:
        return 2, 0

    return (0 if known["failed"] else 1), known["seconds"]


def select(project, request):
    jobs = project.every()
    if request["kind"] == "final":
        request["jobs"] = jobs
        return
    cache = read_json(project.cache) or {}
    hashes = project.hashes(jobs)
    request["jobs"], request["skipped"] = [], []
    for job in jobs:
        known = cache.get(project.key(*job))
        if project.stacks[job[0]].name == "pytest" and known and known["inputs"] == hashes[job] and not known["failed"]:
            request["skipped"].append(job[1])
        else:
            request["jobs"].append(job)


class Batch:
    def __init__(self, project, requests, waiter, leader):
        self.project = project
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
        self.notes = []
        self.tree = ""
        if any(request["kind"] == "final" for request in requests):
            self.tree = project.tree()

    def stage(self, text):
        screen.stage(text, self.leader, len(self.requests))
        write_atomic(self.project.status, {"leader": self.leader, "merged": len(self.requests), "stage": text})

    def split(self, jobs, cache, hashes):
        todo = set()
        for request in self.requests:
            for job in request["jobs"]:
                key = self.project.key(*job)
                known = cache.get(key)
                moved = request["kind"] == "final" and known and known["tree"] != self.tree
                if not known or known["inputs"] != hashes[job] or moved:
                    todo.add(job)
                elif request["again"]:
                    if known["again"] < AGAIN_LIMIT:
                        todo.add(job)
                    else:
                        self.refused[(request["id"], job)] = t("again_spent", suite=job[1], used=known["again"],
                                                               limit=AGAIN_LIMIT)
        self.cached = {job: cache[self.project.key(*job)] for job in jobs if job not in todo}

        return todo

    def execute(self):
        jobs = list(dict.fromkeys(job for request in self.requests for job in request["jobs"]))
        cache = read_json(self.project.cache) or {}
        hashes = self.project.hashes(jobs)
        if not self.split(jobs, cache, hashes):
            return
        owner = f"dwmt-{self.leader}"
        with slot(owner, 0, self.waiter):
            self.stage(t("stage_editor"))
            began, held = time.time(), self.waiter.total()
            for index in sorted({job[0] for job in self.split(jobs, cache, hashes)}):
                stack = self.project.stacks[index]
                stack.build(self.waiter)
                if isinstance(stack, Unity):
                    self.builds_skipped += stack.skipped_build
                    self.builds += not stack.skipped_build
            self.build_seconds = time.time() - began - (self.waiter.total() - held)
        self.refused = {}
        hashes = self.project.hashes(jobs)
        todo = self.split(jobs, cache, hashes)
        for index, stack in enumerate(self.project.stacks):
            wanted = {(job[1], job[2]): job for job in jobs if job in todo and job[0] == index}
            covered = {key for key in wanted if key[1] and (key[0], "") in wanted}
            run = sorted((key for key in wanted if key not in covered), key=lambda key: urgency(cache, self.project.key(index, *key)))
            if not run:
                continue
            with slot(owner, stack.min_free_mb, self.waiter):
                self.stage(t("stage_tests", stack=stack.name))
                began, held = time.time(), self.waiter.total()
                results = stack.run(run, self.waiter)
                self.run_seconds += time.time() - began - (self.waiter.total() - held)
            if isinstance(stack, Unity):
                self.grouped += len(run) - len({suite.split("/")[0] for suite, part in run})
            for key in wanted:
                result = results[(key[0], "")] if key in covered else results[key]
                if "infra" not in result:
                    result = narrow(result, key[1]) if key in covered else summarize(result)
                    if key not in covered:
                        self.test_seconds += result["seconds"]
                self.done[wanted[key]] = result
        self.remember(cache, hashes, todo)

    def remember(self, cache, hashes, todo):
        after = self.project.hashes(list(todo))
        for job in todo:
            key = self.project.key(*job)
            result = self.done[job]
            known = cache.get(key)
            same = bool(known) and known["inputs"] == hashes[job]
            used = (known["again"] if same else 0) + (1 if same else 0)
            if "infra" in result or not result["total"]:
                continue
            if after[job] != hashes[job]:
                self.notes.append(t("inputs_moved", suite=job[1]))
                cache.pop(key, None)
                continue
            cache[key] = dict(result, inputs=hashes[job], tree=self.tree, at=time.strftime("%d.%m %H:%M"), again=used)
        write_atomic(self.project.cache, cache)

    def answer(self, request):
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
                code = 3
                continue
            lines.append(t("result", title=title, total=result["total"], passed=result["passed"],
                           failed=len(result["failed"]), skipped=result["skipped"], seconds=f"{result['seconds']:.1f}",
                           source=source))
            if not result["total"]:
                lines.append(t("empty_filter", title=title))
            if result["failed"] or not result["total"]:
                code = max(code, 1)
            failures += [f"  {title} :: {item['name']}: {item['message']}" for item in result["failed"]]
            if (request["id"], job) in self.refused:
                lines.append(self.refused[(request["id"], job)])
        if failures:
            lines += [t("failures", count=len(failures)), *failures]
        if request.get("skipped"):
            lines.append(t("not_selected", count=len(request["skipped"]), suites=", ".join(request["skipped"])))
        if not request["jobs"]:
            lines.append(t("nothing_to_do"))
        figures = {"cached": hits, "saved_cache": saved, "shared": shared, "saved_shared": saved_shared}

        return code, lines + self.notes, figures

    def finish(self, request, code, lines, figures):
        report = {"code": code, "lines": lines}
        journal(self.project, who=request["who"], kind=request["kind"], code=code, batch=self.id,
                merged=len(self.requests), waits=blocked.attribute(self.project, request["time"], self.started, time.time()), build=self.build_seconds,
                run=self.run_seconds, tests=self.test_seconds, builds=self.builds, skipped_builds=self.builds_skipped,
                grouped=self.grouped, jobs=len(request["jobs"]), again=request["again"], **figures)
        write_atomic(self.project.results / f"{request['id']}.json", report)
        (self.project.queue / f"{request['id']}.json").unlink(missing_ok=True)


def pending(project):
    found = []
    for path in project.results.glob("*.json"):
        with contextlib.suppress(FileNotFoundError):
            if time.time() - path.stat().st_mtime > 86400:
                remove(path)
    for path in sorted(project.queue.glob("*.json")):
        request = read_json(path)
        if request is None:
            continue
        if system.process_started(request["pid"]) != request["born"]:
            screen.say(t("request_dropped", who=request["who"], pid=request["pid"]))
            path.unlink(missing_ok=True)
        elif not (project.results / path.name).exists():
            found.append(request)

    return sorted(found, key=lambda request: request["time"])


def lead(project, own, waiter, leader):
    requests = pending(project)
    batch = None
    empty = {"cached": 0, "saved_cache": 0, "shared": 0, "saved_shared": 0}
    try:
        batch = Batch(project, requests, waiter, leader)
        for request in requests:
            if request["kind"] in ("final", "affected"):
                select(project, request)
            else:
                request["jobs"] = [tuple(job) for job in request["jobs"]]
        screen.say(t("leading", count=len(requests), names=", ".join(request["who"] for request in requests)))
        batch.execute()
        answers = [(request, *batch.answer(request)) for request in requests]
    except Expired:
        blocked.append(project, waiter.flush())
        (project.queue / f"{own}.json").unlink(missing_ok=True)
        raise
    except BuildFailed as error:
        answers = [(request, 2, [t("build_failed", count=len(error.errors)), *error.errors], empty) for request in requests]
    except Infra as error:
        answers = [(request, 3, [t("infra", error=error)], empty) for request in requests]
    except Exception:
        answers = [(request, 3, [t("crashed", trace=traceback.format_exc())], empty) for request in requests]
    blocked.append(project, waiter.flush())
    for answer in answers:
        batch.finish(*answer)


def watch(project, waiter):
    status = read_json(project.status)
    holder = owner_of(project.lock)
    if status and "stage" in status:
        screen.stage(status["stage"], status["leader"], status["merged"])
    if status and "reason" in status:
        waiter.wait(t("leader_waits", holder=holder, reason=status["reason"]), "lock", quiet=5)
    else:
        waiter.wait(t("lock_held", holder=holder), "lock", quiet=5)


def submit(project, kind, who, filters, again, wait):
    jobs = []
    if kind == "draft":
        if not filters:
            raise Infra(t("draft_empty"))
        if len(filters) > DRAFT_LIMIT:
            raise Infra(t("draft_many", limit=DRAFT_LIMIT, count=len(filters)))
        jobs = list(dict.fromkeys(project.resolve(text) for text in filters))
    request = {"id": f"{time.time():.6f}-{uuid.uuid4().hex[:6]}", "who": who, "kind": kind, "jobs": jobs,
               "again": again, "pid": os.getpid(), "born": system.process_started(os.getpid()), "time": time.time()}
    mine = project.queue / f"{request['id']}.json"
    answer = project.results / mine.name
    if kind == "draft" and not again:
        batch = Batch(project, [request], None, who)
        if not batch.split(jobs, read_json(project.cache) or {}, project.hashes(jobs)):
            batch.finish(request, *batch.answer(request))
            report = read_json(answer)
            remove(answer)
            screen.say("\n".join(report["lines"]))
            return report["code"]
    write_atomic(mine, request)
    waiter = Waiter(project.status, wait)
    try:
        while not answer.exists():
            if try_lock(project.lock, f"dwmt-{who}"):
                waiter.leading = True
                try:
                    if not answer.exists():
                        lead(project, request["id"], waiter, who)
                finally:
                    waiter.leading = False
                    project.status.unlink(missing_ok=True)
                    unlock(project.lock)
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


def script(project, who, command, wait, limit):
    if not command:
        raise Infra(t("script_empty"))
    if os.environ.get("DWMT_LOCKED") == str(project.lock):
        raise Infra(t("script_nested"))
    waiter = Waiter(project.status, wait)
    arrived, build, spent, code = time.time(), 0, 0, 3
    waited, locked, skipped, built = 0, False, 0, 0
    try:
        while not try_lock(project.lock, f"dwmt-{who}"):
            waiter.wait(t("lock_held", holder=owner_of(project.lock)), "lock", quiet=5)
        locked = waiter.leading = True
        waited = time.time() - arrived
        with slot(f"dwmt-{who}", max(stack.min_free_mb for stack in project.stacks), waiter):
            screen.stage(t("stage_editor"), who, 1)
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
            environment = dict(os.environ, DWMT_LOCKED=str(project.lock))
            result, _, _ = system.spawn(command, os.getcwd(), limit, lambda: None, capture=False, env=environment)
            spent = time.time() - began
            code = 0 if result == 0 else 1
            if result:
                screen.say(t("script_code", code=result))
            for stack in project.stacks:
                if isinstance(stack, Unity) and stack.play_mode() != "stopped":
                    screen.say(t("script_play"))
    finally:
        screen.clear()
        if locked:
            project.status.unlink(missing_ok=True)
            unlock(project.lock)
        blocked.append(project, waiter.flush())
        journal(project, who=who, kind="script", code=code, batch=uuid.uuid4().hex[:8], merged=1,
                waits=blocked.attribute(project, arrived, arrived + waited, time.time()), build=build, run=spent, tests=spent, builds=built, skipped_builds=skipped)

    return code
