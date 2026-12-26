import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve()


def load():
    spec = importlib.util.spec_from_file_location("check", HERE.with_name("check.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


def note(box, text):
    with (box / "editor.log").open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(text + "\n")


def child(box, argv):
    check = load()
    check.STATE = box / "state"
    check.POLL = 0.1
    check.SAY_EVERY = 1
    if (box / "free").exists():
        check.free_mb = lambda: int((box / "free").read_text(encoding="utf-8"))

    def unity(stack, *args, timeout=120):
        state = json.loads((box / "editor.json").read_text(encoding="utf-8"))
        if args[:2] == ("command", "editor.status"):
            return {"success": True, "data": {"result": {"playMode": state["playMode"]}}}
        if args[0] == "status":
            return {"success": True, "data": {}}
        if args[0] == "recompile":
            note(box, "recompile")
            return {"success": True, "data": {"status": "up_to_date", "errors": state["errors"]}}
        if args[:2] == ("command", "eval"):
            return {"success": True, "data": {"result": state.get("unsaved", 0)}}
        if args[1:3] != ("test", "run"):
            note(box, " ".join(args))
            return {"success": True, "data": {"result": {}}}
        mode = args[args.index("--mode") + 1]
        wanted = args[args.index("--filter") + 1] if "--filter" in args else ""
        note(box, f"run {stack.path.parent.name} {mode} {wanted or '*'}")
        time.sleep(state["delay"])
        note(box, f"end {stack.path.parent.name}")
        names = [f"{path.stem}.{test}" for path in sorted((stack.tests / mode).glob("*.cs")) for test in ("One", "Two")]
        results = [{"fullName": name, "status": "Failed" if name in state["fail"] else "Passed",
                    "message": "ждали 12, получили 11" if name in state["fail"] else None}
                   for name in names if wanted.lower() in name.lower()]
        number = f"run-{time.time_ns()}"
        (stack.path / "Temp").mkdir(exist_ok=True)
        (stack.path / "Temp" / "pipeline_test_status.json").write_text(
            json.dumps({"id": number, "status": "completed", "duration": 1.0, "results": results}), encoding="utf-8")

        return {"success": True, "data": {"result": {"operation": {"id": number}}}}

    os.environ["CHECK_UNITY_LOG"] = str(box / "unity.log")
    check.Unity.unity = unity
    check.Unity.window = lambda stack, word: note(box, f"window {word}")
    sys.exit(check.main(argv))


class Box:
    def __init__(self):
        self.path = Path(tempfile.mkdtemp(prefix="check-tests-"))
        self.started = []
        self.editor = {"playMode": "stopped", "errors": [], "delay": 0, "fail": []}
        self.save()
        self.root = self.project("game")

    def project(self, name):
        root = self.path / name
        unity = root / "unity"
        for folder in ("ProjectSettings", "Packages", "Assets/_Features/Core", "Assets/Tests/EditMode", "Assets/Tests/PlayMode"):
            (unity / folder).mkdir(parents=True)
        (root / "AGENTS.md").write_text("test\n", encoding="utf-8")
        (unity / "ProjectSettings" / "ProjectVersion.txt").write_text("6000\n", encoding="utf-8")
        for letter in "ABCDE":
            (unity / "Assets" / "_Features" / "Core" / f"{letter}.cs").write_text(f"class Thing{letter} {{ }}\n", encoding="utf-8")
            (unity / "Assets" / "Tests" / "PlayMode" / f"{letter}Tests.cs").write_text(
                f"class {letter}Tests {{ [Test] void One() {{ new Thing{letter}(); }} }}\n", encoding="utf-8")

        return root

    def save(self):
        temp = self.path / "editor.tmp"
        temp.write_text(json.dumps(self.editor), encoding="utf-8")
        for attempt in range(50):
            try:
                os.replace(temp, self.path / "editor.json")
                return
            except PermissionError:
                time.sleep(0.05)
        raise RuntimeError("editor.json занят")

    def set(self, **values):
        self.editor.update(values)
        self.save()

    def start(self, *argv, root=None):
        out = self.path / f"out-{len(self.started)}.txt"
        stream = out.open("w", encoding="utf-8")
        process = subprocess.Popen([sys.executable, str(HERE), "--child", str(self.path), *argv, "--root", str(root or self.root)]
                                   if "--" not in argv else
                                   [sys.executable, str(HERE), "--child", str(self.path), *argv[:argv.index("--")], "--root",
                                    str(root or self.root), *argv[argv.index("--"):]],
                                   stdout=stream, stderr=subprocess.STDOUT, env=dict(os.environ, PYTHONUTF8="1"))
        process.out, process.stream = out, stream
        self.started.append(process)

        return process

    def finish(self, process, timeout=60):
        code = process.wait(timeout)
        process.stream.close()

        return code, process.out.read_text(encoding="utf-8")

    def run(self, *argv):
        return self.finish(self.start(*argv))

    def log(self, prefix=""):
        path = self.path / "editor.log"
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []

        return [line for line in lines if line.startswith(prefix)]

    def lock(self):
        path = self.root / "other" / "editor.lock"
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"{os.getpid()} run.py-neighbour", encoding="utf-8")

        return path

    def until(self, condition, what, timeout=30):
        end = time.time() + timeout
        while not condition():
            if time.time() > end:
                raise AssertionError(f"за {timeout} с не случилось: {what}; лог редактора {self.log()}")
            time.sleep(0.05)

    def queued(self):
        return list((self.path / "state").glob("*/queue/*.json"))

    def journal(self):
        return [json.loads(line) for path in (self.path / "state").glob("*/journal.jsonl")
                for line in path.read_text(encoding="utf-8").splitlines()]

    def close(self):
        for process in self.started:
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stream.close()
        shutil.rmtree(self.path)


def expect(got, wanted, what):
    if got != wanted:
        raise AssertionError(f"{what}: ждали {wanted!r}, получили {got!r}")


def inside(text, part, what):
    if part not in text:
        raise AssertionError(f"{what}: нет '{part}' в выводе:\n{text}")


def test_merge_five(box):
    lock = box.lock()
    filters = ["ATests", "BTests", "CTests", "ATests", "BTests.One"]
    started = [box.start("draft", f"agent{number}", name) for number, name in enumerate(filters)]
    box.until(lambda: len(box.queued()) == 5, "5 заявок в очереди")
    lock.unlink()
    for process, name in zip(started, filters):
        code, out = box.finish(process)
        expect(code, 0, f"код {name}: {out}")
        inside(out, f"PlayMode/{name}: всего {1 if '.' in name else 2}", f"часть результата {name}")
    expect(len(box.log("recompile")), 1, "пересборок")
    expect(sorted(line.split()[-1] for line in box.log("run")), ["ATests", "BTests", "CTests"], "запуски")
    entries = box.journal()
    expect((len(entries), len({entry["batch"] for entry in entries})), (5, 1), "записей журнала и пачек")
    code, out = box.run("stats")
    inside(out, "заявок 5, прогонов 1, склеено 4", "stats")


def test_leader_dies(box):
    lock = box.lock()
    box.set(delay=4)
    started = [box.start("draft", f"agent{number}", name) for number, name in enumerate(["ATests", "BTests", "CTests"])]
    box.until(lambda: len(box.queued()) == 3, "3 заявки")
    lock.unlink()
    box.until(lambda: box.log("run"), "прогон начался")
    holder = int(lock.read_text(encoding="utf-8").split()[0])
    subprocess.run(["taskkill", "/F", "/PID", str(holder)], capture_output=True, check=True)
    box.set(delay=0)
    outcomes = [box.finish(process) for process in started]
    alive = [(code, out) for code, out in outcomes if "всего 2" in out]
    expect(len(alive), 2, f"выжившие заявители получили результат: {outcomes}")
    expect([code for code, out in alive], [0, 0], "коды выживших")
    inside("".join(out for code, out in alive), "снят замок мёртвого процесса", "замок снят")
    expect(len(box.queued()), 0, "заявок в очереди после")


def test_dead_requester(box):
    lock = box.lock()
    dead = box.start("draft", "dead", "ATests")
    box.until(lambda: len(box.queued()) == 1, "первая заявка")
    dead.kill()
    dead.wait()
    live = box.start("draft", "live", "BTests")
    box.until(lambda: len(box.queued()) == 2, "вторая заявка")
    lock.unlink()
    code, out = box.finish(live)
    expect(code, 0, out)
    inside(out, "заявка dead выброшена", "мёртвый заявитель")
    expect([line.split()[-1] for line in box.log("run")], ["BTests"], "запуски")
    expect(len(box.queued()), 0, "заявок в очереди после")


def test_bloated_editor(box):
    log = box.path / "unity.log"
    log.write_text("Domain Reload Profiling: 1800ms\n", encoding="utf-8")
    box.run("draft", "agent", "ATests")
    expect(box.log("window"), [], "перезапусков при перезагрузке 1,8 с")
    log.write_text("Domain Reload Profiling: 1800ms\nDomain Reload Profiling: 44000ms\n", encoding="utf-8")
    box.set(unsaved=2)
    code, out = box.run("draft", "agent", "BTests")
    expect((code, box.log("window")), (0, []), "код и перезапуски с несохранённым")
    inside(out, "несохранённого: 2", "причина отказа от перезапуска")
    box.set(unsaved=0)
    code, out = box.run("draft", "agent", "CTests")
    expect((code, box.log("window")), (0, ["window close", "window open"]), "код и перезапуски без несохранённого")


def test_foreign_play_mode(box):
    box.set(playMode="playing")
    process = box.start("draft", "agent", "ATests")
    time.sleep(8)
    expect(process.poll(), None, "процесс ждёт, пока владелец играет")
    expect(box.log(), [], "обращения к редактору во время чужого Play Mode (stop, recompile, run)")
    box.set(playMode="stopped")
    code, out = box.finish(process)
    expect(code, 0, out)
    inside(out, "запущен не нами", "сообщение об ожидании")


def test_stale_marker_is_foreign(box):
    box.run("draft", "agent", "ATests")
    state = next((box.path / "state").glob("game-*"))
    temp = box.root / "unity" / "Temp"
    (state / "ours.json").write_text(json.dumps({"run": "dead-run"}), encoding="utf-8")
    (temp / "pipeline_test_request.json").write_text(json.dumps({"id": "dead-run"}), encoding="utf-8")
    box.set(playMode="playing")
    foreign = box.start("draft", "agent", "BTests", "--wait", "8")
    code, out = box.finish(foreign)
    expect(code, 3, out)
    inside(out, "запущен не нами", "без InitTestScene это владелец")
    (box.root / "unity" / "Assets" / "InitTestScene1.unity").write_text("", encoding="utf-8")
    ours = box.start("draft", "agent", "BTests", "--wait", "4")
    code, out = box.finish(ours)
    expect(code, 3, out)
    inside(out, "наш прогон", "с InitTestScene и тем же id это наш прогон")
    expect([line for line in box.log() if "playmode" in line or "cancel" in line], [], "гашения до истечения лимита")


def test_red_cache_and_again(box):
    box.set(fail=["ATests.Two"])
    code, out = box.run("draft", "agent", "ATests")
    expect(code, 1, out)
    inside(out, "ATests.Two: ждали 12, получили 11", "текст падения")
    code, out = box.run("draft", "agent", "ATests")
    expect(code, 1, out)
    inside(out, "из кэша", "красное из кэша")
    inside(out, "ATests.Two: ждали 12, получили 11", "текст падения из кэша")
    expect((len(box.log("run")), len(box.log("recompile"))), (1, 1), "запусков и пересборок после кэша")
    for number in (2, 3):
        code, out = box.run("draft", "agent", "ATests", "--again", "мигает")
        expect((code, len(box.log("run"))), (1, number), f"--again номер {number - 1}: {out}")
    code, out = box.run("draft", "agent", "ATests", "--again", "мигает")
    expect((code, len(box.log("run"))), (1, 3), f"третий --again не запускает: {out}")
    inside(out, "использован 2 раз из 2", "отказ")
    (box.root / "unity" / "Assets" / "_Features" / "Core" / "A.cs").write_text("class ThingA { int x; }\n", encoding="utf-8")
    box.set(fail=[])
    code, out = box.run("draft", "agent", "ATests")
    expect((code, len(box.log("run"))), (0, 4), f"новые входы: {out}")


def test_build_error_for_all(box):
    lock = box.lock()
    box.set(errors=[{"file": "Assets/_Features/Core/A.cs", "line": 7, "message": "CS1002: ; expected"}])
    started = [box.start("draft", f"agent{number}", name) for number, name in enumerate(["ATests", "BTests", "CTests"])]
    box.until(lambda: len(box.queued()) == 3, "3 заявки")
    lock.unlink()
    for process in started:
        code, out = box.finish(process)
        expect(code, 2, out)
        inside(out, "Assets/_Features/Core/A.cs:7: CS1002", "файл и строка")
    expect((len(box.log("recompile")), len(box.log("run"))), (1, 0), "пересборок и запусков")


def test_third_heavy_waits(box):
    box.set(delay=3)
    roots = [box.root, box.project("second"), box.project("third")]
    started = [box.start("draft", "agent", "ATests", root=root) for root in roots]
    outcomes = [box.finish(process) for process in started]
    expect([code for code, out in outcomes], [0, 0, 0], str(outcomes))
    running, peak = 0, 0
    for line in box.log():
        running += line.startswith("run ") - line.startswith("end ")
        peak = max(peak, running)
    expect(peak, 2, f"одновременных прогонов: {box.log()}")
    inside("".join(out for code, out in outcomes), "оба слота тяжёлых прогонов заняты", "сообщение о слоте")


def test_low_memory_waits(box):
    (box.path / "free").write_text("100", encoding="utf-8")
    (box.root / "tools").mkdir()
    (box.root / "tools" / "check.json").write_text(json.dumps({"stack": "unity", "path": "unity", "min_free_mb": 8192}),
                                                   encoding="utf-8")
    code, out = box.run("draft", "agent", "ATests", "--wait", "3")
    expect(code, 3, out)
    inside(out, "свободно 100 МБ памяти, нужно 8192 МБ", "ожидание памяти")
    expect(box.log("run"), [], "запуски без памяти")


def test_final_and_refusals(box):
    code, out = box.run("final", "lead")
    expect((code, [line.split()[-1] for line in box.log("run")]), (0, ["*"]), f"весь режим одним запуском: {out}")
    inside(out, "PlayMode/ETests: всего 2", "разнесено по наборам")
    code, out = box.run("final", "lead")
    expect((code, len(box.log("run")), len(box.log("recompile"))), (0, 1, 1), f"повторный final: {out}")
    (box.root / "unity" / "Assets" / "_Features" / "Core" / "C.cs").write_text("class ThingC { int x; }\n", encoding="utf-8")
    code, out = box.run("final", "lead")
    expect((code, box.log("run")[-1].split()[-1], len(box.log("run"))), (0, "CTests", 2), f"только задетое: {out}")
    for argv, part in ((["draft", "a"], "без фильтра"), (["draft", "a", "ATests", "BTests", "CTests", "DTests"], "не больше 3"),
                       (["draft", "a", "Nope"], "нет набора")):
        code, out = box.run(*argv)
        expect(code, 3, out)
        inside(out, part, "отказ")


def test_script(box):
    code, out = box.run("script", "shots", "--", sys.executable, "-c", "print('кадр снят')")
    expect((code, len(box.log("recompile"))), (0, 1), out)
    inside(out, "кадр снят", "вывод команды")
    code, out = box.run("script", "shots", "--", sys.executable, "-c", "raise SystemExit(5)")
    expect(code, 1, out)
    inside(out, "кодом 5", "код команды")
    expect((box.root / "other" / "editor.lock").exists(), False, "замок снят")


def main():
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
    wanted = sys.argv[1:]
    tests = [value for name, value in globals().items() if name.startswith("test_") and (not wanted or name in wanted)]
    failed = []
    for test in tests:
        box = Box()
        began = time.time()
        try:
            test(box)
            print(f"ok   {test.__name__} {time.time() - began:.1f} с")
        except Exception:
            failed.append((test.__name__, traceback.format_exc()))
            print(f"FAIL {test.__name__} {time.time() - began:.1f} с")
        finally:
            box.close()
    for name, text in failed:
        print(f"\n== {name}\n{text}")
    print(f"всего {len(tests)}, прошло {len(tests) - len(failed)}, упало {len(failed)}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        child(Path(sys.argv[2]), sys.argv[3:])
    main()
