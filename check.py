import argparse
import contextlib
import ctypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import uuid
import xml.etree.ElementTree as ElementTree
from ctypes import wintypes
from pathlib import Path

STATE = Path(__file__).resolve().parent / "state" / "check"
POLL = 1.0
SAY_EVERY = 60
SLOTS = 2
AGAIN_LIMIT = 2
DRAFT_LIMIT = 3
SLOW_RELOAD = 12
UNSAVED = ("var n = 0; for (var i = 0; i < UnityEngine.SceneManagement.SceneManager.sceneCount; i++) "
           "if (UnityEngine.SceneManagement.SceneManager.GetSceneAt(i).isDirty) n++; "
           "if (UnityEditor.SceneManagement.PrefabStageUtility.GetCurrentPrefabStage() != null) n++; "
           "foreach (var o in UnityEngine.Resources.FindObjectsOfTypeAll<UnityEngine.ScriptableObject>()) "
           "if (UnityEditor.EditorUtility.IsPersistent(o) && UnityEditor.EditorUtility.IsDirty(o) "
           "&& UnityEditor.AssetDatabase.GetAssetPath(o).StartsWith(\"Assets/\")) n++; return n;")
TRANSIENT = ("timed out", "unreachable", "refused", "reload", "not connected")
JUNK = {".git", ".venv", "venv", "env", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
        ".dart_tool", "build", "dist", "output", "release", "shots", "Library", "Temp", "Logs", "obj", ".idea", ".vs"}

kernel = ctypes.WinDLL("kernel32", use_last_error=True)
kernel.OpenProcess.restype = wintypes.HANDLE
kernel.CreateMutexW.restype = wintypes.HANDLE
kernel.CreateJobObjectW.restype = wintypes.HANDLE
kernel.CloseHandle.argtypes = [wintypes.HANDLE]
kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel.ReleaseMutex.argtypes = [wintypes.HANDLE]
kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.c_void_p] * 4
kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]


class Infra(Exception):
    pass


class Expired(Exception):
    pass


class BuildFailed(Exception):
    def __init__(self, errors):
        super().__init__("\n".join(errors))
        self.errors = errors


def process_started(pid):
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return 0
    try:
        code = wintypes.DWORD()
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:
            return 0
        if not kernel.GetProcessTimes(handle, *[ctypes.byref(item) for item in times]):
            raise Infra(f"GetProcessTimes({pid}) вернул ошибку {ctypes.get_last_error()}")
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
    finally:
        kernel.CloseHandle(handle)


def free_mb():
    class Memory(ctypes.Structure):
        _fields_ = [("length", wintypes.DWORD), ("load", wintypes.DWORD)] + [(name, ctypes.c_ulonglong) for name in
                    ("total", "available", "page_total", "page_available", "virtual_total", "virtual_available", "extended")]

    memory = Memory()
    memory.length = ctypes.sizeof(memory)
    if not kernel.GlobalMemoryStatusEx(ctypes.byref(memory)):
        raise Infra(f"GlobalMemoryStatusEx вернул ошибку {ctypes.get_last_error()}")

    return memory.available // 1048576


def kill_with_parent(process):
    class Basic(ctypes.Structure):
        _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", wintypes.DWORD),
                    ("min_set", ctypes.c_size_t), ("max_set", ctypes.c_size_t), ("active", wintypes.DWORD),
                    ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("basic", Basic), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

    job = kernel.CreateJobObjectW(None, None)
    limits = Extended()
    limits.basic.flags = 0x2000
    if not job or not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
        raise Infra(f"не создать job object: ошибка {ctypes.get_last_error()}")
    if not kernel.AssignProcessToJobObject(job, int(process._handle)) and process.poll() is None:
        raise Infra(f"не привязать процесс {process.pid} к job object: ошибка {ctypes.get_last_error()}")

    return job


def spawn(command, cwd, limit, capture=True, env=None):
    pipe = subprocess.PIPE if capture else None
    executable = shutil.which(command[0]) or command[0]
    try:
        process = subprocess.Popen([executable, *command[1:]], cwd=cwd, stdout=pipe, stderr=pipe, env=env,
                                   text=True, encoding="utf-8", errors="replace")
    except OSError as error:
        raise Infra(f"не запустить {command} в {cwd}: {error}")
    job = kill_with_parent(process)
    try:
        out, err = process.communicate(timeout=limit)
    except subprocess.TimeoutExpired:
        kernel.CloseHandle(job)
        process.communicate()
        raise Infra(f"команда {' '.join(command[:4])} не закончилась за {limit} с и убита вместе с дочерними")
    except BaseException:
        kernel.CloseHandle(job)
        raise
    kernel.CloseHandle(job)

    return process.returncode, out or "", err or ""


def write_atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    for attempt in range(50):
        try:
            os.replace(temp, path)
            return
        except PermissionError:
            if attempt == 49:
                raise
            time.sleep(0.05)


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (FileNotFoundError, PermissionError):
        return None


@contextlib.contextmanager
def mutex(path):
    name = "check-" + hashlib.sha256(str(path).lower().encode()).hexdigest()[:24]
    handle = kernel.CreateMutexW(None, False, name)
    if not handle:
        raise Infra(f"CreateMutexW({name}) вернул ошибку {ctypes.get_last_error()}")
    try:
        if kernel.WaitForSingleObject(handle, 60000) not in (0, 0x80):
            raise Infra(f"мьютекс для {path} не получен за 60 с")
        try:
            yield
        finally:
            kernel.ReleaseMutex(handle)
    finally:
        kernel.CloseHandle(handle)


def read_lock(path):
    try:
        return path.read_text(encoding="utf-8").strip()
    except (FileNotFoundError, PermissionError):
        return ""


def try_lock(path, owner):
    path.parent.mkdir(parents=True, exist_ok=True)
    with mutex(path):
        holder = read_lock(path)
        if holder:
            pid = holder.split()[0]
            if not pid.isdigit():
                raise Infra(f"замок {path} в незнакомом формате: {holder!r}, ждали 'pid владелец'")
            if process_started(int(pid)) or read_lock(path) != holder:
                return False
            print(f"снят замок мёртвого процесса: {holder}")
            remove(path)
        try:
            handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except (FileExistsError, PermissionError):
            return False
        os.write(handle, f"{os.getpid()} {owner}".encode())
        os.close(handle)

    return True


def remove(path):
    for attempt in range(50):
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            if attempt == 49:
                raise
            time.sleep(0.05)


def unlock(path):
    if read_lock(path).split()[:1] == [str(os.getpid())]:
        remove(path)


def digest(root, paths):
    total = hashlib.sha256()
    for path in sorted(paths):
        total.update(os.path.relpath(path, root).replace(os.sep, "/").encode())
        total.update(path.read_bytes())

    return total.hexdigest()


def walk(root, skip=JUNK):
    for folder, folders, names in os.walk(root):
        folders[:] = [name for name in folders if name not in skip]
        for name in names:
            yield Path(folder) / name


def case(name, status, message=""):
    return {"name": name, "status": status, "message": message.strip()[:900]}


class Stack:
    name = ""
    limit = 900
    min_free_mb = 0

    def __init__(self, path, options):
        self.path = path
        self.limit = options.get("limit", self.limit)
        self.min_free_mb = options.get("min_free_mb", self.min_free_mb)

    def suites(self):
        raise NotImplementedError

    def resolve(self, text):
        suites = self.suites()
        for suite in suites:
            stem = Path(suite).name.split(".")[0]
            for alias in (suite, stem, stem.removesuffix("_test")):
                if text == alias:
                    return suite, ""
                if text.startswith(alias + "."):
                    return suite, text[len(alias) + 1:]

        return None

    def hashes(self, suites):
        raise NotImplementedError

    def build(self, waiter):
        pass

    def run(self, jobs, waiter):
        raise NotImplementedError


class Unity(Stack):
    name = "unity"

    def __init__(self, path, options):
        super().__init__(path, options)
        self.tests = path / "Assets" / "Tests"
        self.features = path / "Assets" / "_Features"
        self.marker = None

    def files(self, root, *skip):
        return [item for item in root.rglob("*") if item.is_file() and not item.name.startswith("InitTestScene")
                and not any(part in skip for part in item.relative_to(root).parts)]

    def suites(self):
        found = []
        for mode in ("EditMode", "PlayMode"):
            for path in sorted((self.tests / mode).rglob("*.cs")):
                if re.search(r"\[(?:Unity)?Test(?:Case|CaseSource)?\b", path.read_text(encoding="utf-8-sig")):
                    found.append(f"{mode}/{path.stem}")

        return found

    def resolve(self, text):
        for suite in self.suites():
            mode, stem = suite.split("/")
            for alias in (stem, suite):
                if text == alias:
                    return suite, ""
                if text.startswith(alias + "."):
                    return suite, text[len(alias) + 1:]

        return None

    def hashes(self, suites):
        assets = self.path / "Assets"
        words = {path: set(re.findall(r"\w+", path.read_text(encoding="utf-8-sig")))
                 for path in self.files(self.features) + self.files(self.tests) if path.suffix == ".cs"}
        owners = {}
        for path in words:
            for name in re.findall(r"\b(?:class|struct|interface|enum)\s+(\w+)", path.read_text(encoding="utf-8-sig")):
                owners.setdefault(name, set()).add(path)
        outside = [path for path in self.files(assets) if self.features not in path.parents and self.tests not in path.parents
                   and path.parent != assets / "Scenes"]
        common = digest(self.path, outside + self.files(self.path / "ProjectSettings") + self.files(self.path / "Packages")
                        + [path for path in self.files(self.features) if path.suffix == ".asmdef"])
        content = self.files(self.features) + self.files(assets / "Scenes")
        result = {}
        for suite in suites:
            mode, stem = suite.split("/")
            found, queue = set(), [path for path in words if self.tests / mode in path.parents and path.stem == stem]
            while queue:
                current = queue.pop()
                if current in found:
                    continue
                found.add(current)
                queue += [owner for word in words[current] for owner in owners.get(word, ())]
            if any('"Assets/' in item.read_text(encoding="utf-8-sig") for item in found):
                found.update(content)
            result[suite] = common + digest(self.path, found)

        return result

    def unity(self, *args, timeout=120):
        try:
            result = subprocess.run([shutil.which("unity") or "unity", *args, "--project-path", str(self.path), "--format", "json"],
                                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise Infra(f"unity {' '.join(args)}: {error}")
        try:
            return json.loads(result.stdout)
        except json.JSONDecodeError:
            raise Infra(f"unity {' '.join(args)}: код {result.returncode}, ответ: {result.stdout[-400:]}{result.stderr[-400:]}")

    def command(self, *args, tries=4):
        for attempt in range(tries):
            answer = self.unity("command", *args)
            if answer["success"]:
                return answer["data"]["result"]
            text = json.dumps(answer["errors"], ensure_ascii=False)
            if attempt + 1 == tries or not any(word in text.lower() for word in TRANSIENT):
                raise Infra(f"unity command {' '.join(args)}: {text[:800]}")
            time.sleep(4)

    def play_mode(self):
        status = self.command("editor.status")
        found = {key.lower(): value for key, value in status.items()} if isinstance(status, dict) else {}
        if "playmode" not in found:
            raise Infra(f"editor.status не вернул playMode: {json.dumps(status, ensure_ascii=False)[:400]}")

        return found["playmode"]

    def our_run_in_flight(self):
        marker = read_json(self.marker)
        try:
            request = read_json(self.path / "Temp" / "pipeline_test_request.json")
        except json.JSONDecodeError:
            return False

        return bool(marker and request and request.get("id") == marker["run"]
                    and any((self.path / "Assets").glob("InitTestScene*.unity")))

    def guard(self, waiter):
        seen = time.time()
        while self.play_mode() != "stopped":
            if self.our_run_in_flight():
                if time.time() - seen > self.limit:
                    print(f"наш брошенный прогон висит дольше {self.limit} с, отменяю")
                    self.command("test", "cancel")
                    self.command("editor.playmode", "stop")
                    self.marker.unlink(missing_ok=True)
                waiter.wait("Play Mode: доигрывает наш прогон, оставшийся без ведущего")
            else:
                waiter.wait("Play Mode запущен не нами (играет владелец?), жду и не трогаю", quiet=5)

    def build(self, waiter):
        for attempt in range(5):
            self.guard(waiter)
            answer = self.unity("status", "--until-ready", timeout=420)
            if not answer["success"]:
                raise Infra(f"редактор не готов: {json.dumps(answer['errors'], ensure_ascii=False)[:600]}")
            self.guard(waiter)
            answer = self.unity("recompile", timeout=420)
            data = answer.get("data") or {}
            if data.get("errors"):
                raise BuildFailed([self.describe(error) for error in data["errors"]])
            if answer["success"] and data.get("status") == "up_to_date":
                self.refresh(waiter)
                return
            last = json.dumps(answer.get("errors") or data, ensure_ascii=False)[:600]
            print(f"пересборка {attempt + 1}: {last}")
            time.sleep(POLL * 3)
        raise Infra(f"скрипты не дошли до up_to_date за 5 попыток: {last}")

    def window(self, word):
        result = subprocess.run([shutil.which("unity") or "unity", word, str(self.path)], capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=180)
        if result.returncode:
            raise Infra(f"unity {word}: код {result.returncode}: {result.stdout[-400:]}{result.stderr[-400:]}")

    def reload_seconds(self):
        log = Path(os.environ.get("CHECK_UNITY_LOG") or Path(os.environ["LOCALAPPDATA"]) / "Unity" / "Editor" / "Editor.log")
        if not log.exists():
            return 0
        found = re.findall(rb"Domain Reload Profiling: (\d+)ms", log.read_bytes())

        return int(found[-1]) / 1000 if found else 0

    def refresh(self, waiter):
        seconds = self.reload_seconds()
        if seconds < SLOW_RELOAD:
            return
        self.guard(waiter)
        unsaved = self.command("eval", UNSAVED)
        if str(unsaved) != "0":
            print(f"редактор раздулся: перезагрузка кода {seconds:.0f} с. Сам не перезапускаю, несохранённого: {unsaved}")
            return
        print(f"редактор раздулся: перезагрузка кода {seconds:.0f} с, перезапускаю")
        self.window("close")
        self.window("open")
        answer = self.unity("status", "--until-ready", timeout=420)
        if not answer["success"]:
            raise Infra(f"редактор не поднялся после перезапуска: {json.dumps(answer['errors'], ensure_ascii=False)[:600]}")

    def describe(self, error):
        if not isinstance(error, dict) or "file" not in error:
            return json.dumps(error, ensure_ascii=False)

        return f"{error['file']}:{error.get('line')}: {error.get('message')}"

    def run(self, jobs, waiter):
        results = {}
        by_mode = {}
        for suite, part in jobs:
            by_mode.setdefault(suite.split("/")[0], []).append((suite, part))
        known = self.suites()
        for mode, wanted in by_mode.items():
            every = {suite for suite in known if suite.startswith(mode + "/")}
            whole = {suite for suite, part in wanted if not part}
            if len(every) > 1 and whole == every:
                results.update(self.whole_mode(mode, wanted, waiter))
                continue
            for suite, part in wanted:
                stem = suite.split("/")[1]
                try:
                    results[(suite, part)] = self.test(mode, f"{stem}.{part}" if part else stem, waiter)
                except Infra as error:
                    results[(suite, part)] = {"infra": str(error)}

        return results

    def whole_mode(self, mode, wanted, waiter):
        try:
            outcome = self.test(mode, "", waiter)
        except Infra as error:
            return {job: {"infra": str(error)} for job in wanted}
        results, owned = {}, set()
        for suite, part in wanted:
            prefix = suite.split("/")[1] + "."
            cases = [item for item in outcome["cases"] if item["name"].startswith(prefix)]
            owned.update(item["name"] for item in cases)
            results[(suite, part)] = {"cases": cases, "seconds": outcome["seconds"]}
        strays = [item for item in outcome["cases"] if item["name"] not in owned and item["status"] == "Failed"]
        for result in results.values():
            result["cases"] = result["cases"] + strays

        return results

    def test(self, mode, name, waiter):
        self.guard(waiter)
        args = ["test", "run", "--mode", mode, "--async-tests", "true"]
        if name:
            args += ["--filter", name]
        run = self.command(*args, tries=1)["operation"]["id"]
        write_atomic(self.marker, {"run": run})
        end = time.time() + self.limit
        while time.time() < end:
            time.sleep(POLL)
            try:
                state = read_json(self.path / "Temp" / "pipeline_test_status.json")
            except json.JSONDecodeError:
                continue
            if not state or state.get("id") != run or state.get("status") not in ("completed", "error"):
                continue
            self.marker.unlink(missing_ok=True)
            if state["status"] == "error":
                raise Infra(f"{mode} {name or 'все'}: тест-раннер вернул ошибку: {state.get('message')}")
            cases = [case(item["fullName"], item["status"], item.get("message") or "") for item in state["results"]]
            return {"cases": cases, "seconds": state["duration"]}
        raise Infra(f"{mode} {name or 'все'}: прогон {run} не дал результата за {self.limit} с")


class Flutter(Stack):
    name = "flutter"
    min_free_mb = 8192

    def suites(self):
        return sorted(path.relative_to(self.path).as_posix() for path in (self.path / "test").rglob("*_test.dart"))

    def hashes(self, suites):
        pubspec = (self.path / "pubspec.yaml").read_text(encoding="utf-8-sig")
        package = re.search(r"^name:\s*(\w+)", pubspec, re.M)
        common = [path for path in (self.path / "pubspec.yaml", self.path / "pubspec.lock") if path.is_file()]
        common += [path for path in walk(self.path / "test") if path.suffix != ".dart" or path.name == "flutter_test_config.dart"]
        common += list(walk(self.path / "assets"))
        for local in re.findall(r"^\s+path:\s*['\"]?([^'\"\r\n#]+)", pubspec, re.M):
            common += list(walk(self.path / local.strip()))
        result = {}
        for suite in suites:
            found, queue = set(), [self.path / suite]
            while queue:
                current = queue.pop()
                if current in found or not current.is_file():
                    continue
                found.add(current)
                text = current.read_text(encoding="utf-8-sig")
                for statement in re.findall(r"^\s*(?:import|export|part)\s[^;]*;", text, re.M):
                    for target in re.findall(r"['\"]([^'\"]+)['\"]", statement):
                        if package and target.startswith(f"package:{package[1]}/"):
                            queue.append(self.path / "lib" / target.split("/", 1)[1])
                        elif ":" not in target and target.endswith(".dart"):
                            queue.append(Path(os.path.normpath(current.parent / target)))
            result[suite] = digest(self.path, found | set(common))

        return result

    def run(self, jobs, waiter):
        pubspec = (self.path / "pubspec.yaml").read_text(encoding="utf-8-sig")
        tool = "flutter" if re.search(r"sdk:\s*flutter", pubspec) else "dart"
        groups = {}
        for suite, part in jobs:
            groups.setdefault(part, []).append(suite)
        results = {}
        for part, suites in groups.items():
            command = [tool, "test", "--reporter", "json"]
            if part:
                command += ["--plain-name", part]
            try:
                results.update({(suite, part): outcome for suite, outcome in self.call(command + suites, suites).items()})
            except Infra as error:
                results.update({(suite, part): {"infra": str(error)} for suite in suites})

        return results

    def call(self, command, suites):
        code, out, err = spawn(command, self.path, self.limit)
        files, tests, errors, cases, done = {}, {}, {}, {suite: [] for suite in suites}, False
        seconds, broken = 0, []
        for line in out.splitlines():
            if not line.startswith("{"):
                continue
            event = json.loads(line)
            kind = event.get("type")
            if kind == "suite":
                path = Path(event["suite"]["path"])
                files[event["suite"]["id"]] = Path(os.path.relpath(self.path / path, self.path)).as_posix()
            elif kind == "testStart":
                tests[event["test"]["id"]] = event["test"]
            elif kind == "error":
                errors.setdefault(event["testID"], []).append(event["error"])
            elif kind == "testDone":
                test = tests[event["testID"]]
                message = "\n".join(errors.get(event["testID"], []))
                if test["name"].startswith("loading ") and event["result"] != "success":
                    broken.append(f"{files[test['suiteID']]}: {message}")
                elif not event.get("hidden"):
                    status = "Skipped" if event.get("skipped") else "Passed" if event["result"] == "success" else "Failed"
                    cases[files[test["suiteID"]]].append(case(test["name"], status, message))
            elif kind == "done":
                done, seconds = True, event["time"] / 1000
        if broken:
            raise BuildFailed(broken)
        if not done:
            raise Infra(f"{' '.join(command)}: нет события done, код {code}: {out[-600:]}{err[-600:]}")

        return {suite: {"cases": found, "seconds": seconds} for suite, found in cases.items()}


class Pytest(Stack):
    name = "pytest"

    def suites(self):
        return sorted(path.relative_to(self.path).as_posix() for path in walk(self.path)
                      if path.suffix == ".py" and (path.name.startswith("test_") or path.stem.endswith("_test")))

    def hashes(self, suites):
        inputs = [path for path in walk(self.path) if path.suffix not in (".pyc", ".md", ".log")
                  and path.name != "editor.lock"]
        total = digest(self.path, inputs)

        return {suite: total for suite in suites}

    def run(self, jobs, waiter):
        whole = {suite for suite, part in jobs if not part}
        targets = sorted(whole) + [f"{suite}::{part.replace('.', '::')}" for suite, part in jobs if part and suite not in whole]
        local = self.path / ".venv" / "Scripts" / "python.exe"
        python = str(local) if local.is_file() else sys.executable
        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder) / "report.xml"
            command = [python, "-m", "pytest", *targets, "-q", "-p", "no:cacheprovider", f"--rootdir={self.path}",
                       f"--junitxml={report}", "-o", "junit_family=xunit2"]
            environment = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
            try:
                code, out, err = spawn(command, self.path, self.limit, env=environment)
                if not report.is_file():
                    raise Infra(f"pytest не записал отчёт, код {code}: {out[-800:]}{err[-800:]}")
                tree = ElementTree.parse(report).getroot()
            except Infra as error:
                return {job: {"infra": str(error)} for job in jobs}
        if code == 2:
            raise BuildFailed([f"{item.get('classname') or item.get('name')}: {(found.text or '').strip()[-900:]}"
                               for item in tree.iter("testcase") for found in item.findall("error")] or [out[-900:]])
        if code not in (0, 1):
            return {job: {"infra": f"pytest вышел с кодом {code}: {out[-800:]}{err[-800:]}"} for job in jobs}
        results = {}
        seconds = sum(float(item.get("time", 0)) for item in tree.iter("testsuite"))
        for suite, part in jobs:
            module = suite[:-3].replace("/", ".")
            cases = []
            for item in tree.iter("testcase"):
                owner = item.get("classname", "")
                if owner != module and not owner.startswith(module + "."):
                    continue
                name = f"{owner[len(module) + 1:]}.{item.get('name')}".lstrip(".")
                wrong = item.findall("failure") + item.findall("error")
                status = "Failed" if wrong else "Skipped" if item.findall("skipped") else "Passed"
                message = "\n".join(f"{found.get('message', '')}" for found in wrong)
                cases.append(case(name, status, message))
            results[(suite, part)] = {"cases": cases, "seconds": seconds}

        return results


STACKS = {"unity": Unity, "flutter": Flutter, "pytest": Pytest}


def folders(root, depth):
    yield root
    if depth:
        for item in sorted(root.iterdir()):
            if item.is_dir() and item.name not in JUNK and item.name not in ("Assets", "Packages") and not item.name.startswith("."):
                yield from folders(item, depth - 1)


def is_pytest(path):
    return (path / "pytest.ini").is_file() or (path / "pyproject.toml").is_file() or any((path / "tests").glob("test_*.py"))


def has_marker(path):
    return ((path / "ProjectSettings" / "ProjectVersion.txt").is_file() or (path / "pubspec.yaml").is_file()
            or is_pytest(path))


def find_root(start):
    chain = [start, *start.parents]
    home = Path.home()
    chain = [path for path in chain if path != home and path != path.parent and path not in home.parents]
    for test in (lambda path: (path / "tools" / "check.json").is_file(), lambda path: (path / "AGENTS.md").is_file(),
                 has_marker, lambda path: (path / ".git").exists()):
        for path in (path for path in chain if "Assets" not in path.parts):
            if test(path):
                return path
    raise Infra(f"корень проекта не найден вверх от {start}: нет tools/check.json, AGENTS.md, .git и признаков стека, задай --root")


def find_stacks(root):
    config = root / "tools" / "check.json"
    if config.is_file():
        entries = json.loads(config.read_text(encoding="utf-8-sig"))
        stacks = []
        for entry in entries if isinstance(entries, list) else [entries]:
            unknown = set(entry) - {"stack", "path", "limit", "min_free_mb"}
            if unknown or entry.get("stack") not in STACKS:
                raise Infra(f"{config}: нужен stack из {sorted(STACKS)}, лишние поля {sorted(unknown)}, получено {entry}")
            stacks.append(STACKS[entry["stack"]]((root / entry.get("path", ".")).resolve(), entry))
        return stacks
    stacks = [Unity(path, {}) for path in folders(root, 3) if (path / "ProjectSettings" / "ProjectVersion.txt").is_file()]
    stacks += [Flutter(path, {}) for path in folders(root, 3) if (path / "pubspec.yaml").is_file()]
    for path in folders(root, 2):
        if is_pytest(path) and not any(path == known.path or known.path in path.parents for known in stacks):
            stacks.append(Pytest(path, {}))
    if not stacks:
        raise Infra(f"в {root} не найден ни один стек: ни Unity, ни Flutter/Dart, ни pytest, опиши его в tools/check.json")

    return stacks


class Project:
    def __init__(self, root):
        self.root = root
        self.stacks = find_stacks(root)
        key = hashlib.sha256(str(root).lower().encode()).hexdigest()[:10]
        self.state = STATE / f"{root.name}-{key}"
        self.queue = self.state / "queue"
        self.results = self.state / "results"
        self.cache = self.state / "cache.json"
        self.journal = self.state / "journal.jsonl"
        self.status = self.state / "status.json"
        unity = any(isinstance(stack, Unity) for stack in self.stacks)
        self.lock = root / "other" / "editor.lock" if unity else self.state / "lock"
        for stack in self.stacks:
            if isinstance(stack, Unity):
                stack.marker = self.state / "ours.json"

    def key(self, index, suite, part):
        return f"{index}:{self.stacks[index].name}:{suite}" + (f"#{part}" if part else "")

    def resolve(self, text):
        for index, stack in enumerate(self.stacks):
            found = stack.resolve(text)
            if found:
                return index, found[0], found[1]
        known = [suite for stack in self.stacks for suite in stack.suites()]
        raise Infra(f"нет набора для фильтра '{text}'. Есть: {', '.join(known) or 'ничего'}")

    def every(self):
        return [(index, suite, "") for index, stack in enumerate(self.stacks) for suite in stack.suites()]

    def hashes(self, jobs):
        result = {}
        for index, stack in enumerate(self.stacks):
            suites = {suite for found, suite, part in jobs if found == index}
            if suites:
                hashes = stack.hashes(suites)
                result.update({job: hashes[job[1]] for job in jobs if job[0] == index})

        return result


class Waiter:
    def __init__(self, project, limit):
        self.project = project
        self.end = time.time() + limit
        self.limit = limit
        self.said = 0
        self.reason = ""
        self.since = 0
        self.leading = False

    def wait(self, reason, quiet=0):
        now = time.time()
        if reason != self.reason:
            self.reason, self.since, self.said = reason, now, 0
        if now - self.since >= quiet and now - self.said >= SAY_EVERY:
            print(f"ждём: {reason}; осталось {max(0, self.end - now):.0f} с из {self.limit}")
            self.said = now
            if self.leading:
                write_atomic(self.project.status, {"reason": reason})
        if now > self.end:
            raise Expired(f"не дождались за {self.limit} с: {reason}")
        time.sleep(POLL)


@contextlib.contextmanager
def slot(owner, need_mb, waiter):
    while True:
        taken = next((path for path in (STATE / "slots" / f"{number}" for number in range(SLOTS)) if try_lock(path, owner)), None)
        if not taken:
            waiter.wait(f"оба слота тяжёлых прогонов заняты ({SLOTS} на машину)")
            continue
        available = free_mb() if need_mb else 0
        if available >= need_mb:
            break
        unlock(taken)
        waiter.wait(f"свободно {available} МБ памяти, нужно {need_mb} МБ")
    try:
        yield
    finally:
        unlock(taken)


def summarize(outcome):
    cases = outcome["cases"]
    return {"total": len(cases), "passed": sum(item["status"] == "Passed" for item in cases),
            "failed": [item for item in cases if item["status"] == "Failed"],
            "skipped": sum(item["status"] not in ("Passed", "Failed") for item in cases),
            "seconds": outcome["seconds"], "cases": cases}


def narrow(entry, part):
    cases = [item for item in entry["cases"] if part.lower() in item["name"].lower()]

    return summarize({"cases": cases, "seconds": entry["seconds"]})


class Batch:
    def __init__(self, project, requests, waiter):
        self.project = project
        self.requests = requests
        self.waiter = waiter
        self.started = time.time()
        self.id = uuid.uuid4().hex[:8]
        self.build_seconds = 0
        self.test_seconds = 0
        self.done = {}
        self.cached = {}
        self.refused = {}
        self.notes = []

    def split(self, jobs, cache, hashes):
        todo = set()
        for request in self.requests:
            for job in request["jobs"]:
                key = self.project.key(*job)
                known = cache.get(key)
                if not known or known["inputs"] != hashes[job]:
                    todo.add(job)
                elif request["again"]:
                    if known["again"] < AGAIN_LIMIT:
                        todo.add(job)
                    else:
                        self.refused[(request["id"], job)] = (
                            f"--again для {job[1]} уже использован {known['again']} раз из {AGAIN_LIMIT} при этих входах")
        self.cached = {job: cache[self.project.key(*job)] for job in jobs if job not in todo}

        return todo

    def execute(self):
        jobs = list(dict.fromkeys(job for request in self.requests for job in request["jobs"]))
        cache = read_json(self.project.cache) or {}
        hashes = self.project.hashes(jobs)
        if not self.split(jobs, cache, hashes):
            return
        with slot(f"check-{self.requests[0]['who']}", 0, self.waiter):
            began = time.time()
            for index in sorted({job[0] for job in self.split(jobs, cache, hashes)}):
                self.project.stacks[index].build(self.waiter)
            self.build_seconds = time.time() - began
        self.refused = {}
        hashes = self.project.hashes(jobs)
        todo = self.split(jobs, cache, hashes)
        for index, stack in enumerate(self.project.stacks):
            wanted = {(job[1], job[2]): job for job in jobs if job in todo and job[0] == index}
            covered = {key for key in wanted if key[1] and (key[0], "") in wanted}
            run = [key for key in wanted if key not in covered]
            if not run:
                continue
            with slot(f"check-{self.requests[0]['who']}", stack.min_free_mb, self.waiter):
                began = time.time()
                results = stack.run(run, self.waiter)
                self.test_seconds += time.time() - began
            for key in wanted:
                result = results[(key[0], "")] if key in covered else results[key]
                if "infra" not in result:
                    result = narrow(result, key[1]) if key in covered else summarize(result)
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
                self.notes.append(f"{job[1]}: файлы изменились во время прогона, результат не запомнен")
                cache.pop(key, None)
                continue
            cache[key] = dict(result, inputs=hashes[job], at=time.strftime("%d.%m %H:%M"), again=used)
        write_atomic(self.project.cache, cache)

    def answer(self, request):
        lines, failures, code, hits = [], [], 0, 0
        for job in request["jobs"]:
            index, suite, part = job
            title = f"{suite}.{part}" if part else suite
            source = ""
            if job in self.cached:
                result = self.cached[job]
                source = f" (из кэша от {result['at']}, входы те же)"
                hits += 1
            else:
                result = self.done[job]
            if "infra" in result:
                lines.append(f"{title}: прогон не состоялся: {result['infra']}")
                code = 3
                continue
            lines.append(f"{title}: всего {result['total']}, прошло {result['passed']}, упало {len(result['failed'])}, "
                         f"пропущено {result['skipped']}, {result['seconds']:.0f} с{source}")
            if not result["total"]:
                lines.append(f"{title}: фильтр не выбрал ни одного теста")
            if result["failed"] or not result["total"]:
                code = max(code, 1)
            failures += [f"  {title} :: {item['name']}: {item['message']}" for item in result["failed"]]
            if (request["id"], job) in self.refused:
                lines.append(self.refused[(request["id"], job)])
        if failures:
            lines += [f"Упало {len(failures)}:", *failures]
        if not request["jobs"]:
            lines.append("менять нечего: все наборы зелёные на этих входах")

        return code, lines + self.notes, hits

    def finish(self, request, code, lines, hits):
        report = {"code": code, "lines": lines}
        journal(self.project, who=request["who"], kind=request["kind"], code=code, batch=self.id,
                merged=len(self.requests), wait=self.started - request["time"], build=self.build_seconds,
                tests=self.test_seconds, jobs=len(request["jobs"]), cached=hits, again=request["again"])
        write_atomic(self.project.results / f"{request['id']}.json", report)
        (self.project.queue / f"{request['id']}.json").unlink(missing_ok=True)


def journal(project, **entry):
    project.journal.parent.mkdir(parents=True, exist_ok=True)
    with project.journal.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(dict(entry, time=time.time()), ensure_ascii=False) + "\n")


def pending(project):
    found = []
    for path in project.results.glob("*.json"):
        if time.time() - path.stat().st_mtime > 86400:
            remove(path)
    for path in sorted(project.queue.glob("*.json")):
        request = read_json(path)
        if request is None:
            continue
        if process_started(request["pid"]) != request["born"]:
            print(f"заявка {request['who']} выброшена: процесс {request['pid']} умер")
            path.unlink(missing_ok=True)
        elif not (project.results / path.name).exists():
            found.append(request)

    return sorted(found, key=lambda request: request["time"])


def lead(project, own, waiter):
    requests = pending(project)
    batch = Batch(project, requests, waiter)
    try:
        for request in requests:
            if request["kind"] == "final":
                jobs = project.every()
                cache = read_json(project.cache) or {}
                hashes = project.hashes(jobs)
                request["jobs"] = [job for job in jobs if not (known := cache.get(project.key(*job)))
                                   or known["inputs"] != hashes[job] or known["failed"]]
            else:
                request["jobs"] = [tuple(job) for job in request["jobs"]]
        print(f"веду прогон: заявок {len(requests)} ({', '.join(request['who'] for request in requests)})")
        batch.execute()
        answers = [(request, *batch.answer(request)) for request in requests]
    except Expired:
        (project.queue / f"{own}.json").unlink(missing_ok=True)
        raise
    except BuildFailed as error:
        answers = [(request, 2, [f"не собралось, ошибок {len(error.errors)}:", *error.errors], 0) for request in requests]
    except Infra as error:
        answers = [(request, 3, [f"сбой инфраструктуры: {error}"], 0) for request in requests]
    except Exception:
        answers = [(request, 3, [f"check.py упал у ведущего:\n{traceback.format_exc()}"], 0) for request in requests]
    for answer in answers:
        batch.finish(*answer)


def submit(project, options):
    jobs = []
    if options.kind == "draft":
        if not options.filters:
            raise Infra("draft без фильтра не запускается: назови свой набор или тест, всё задетое гоняет final")
        if len(options.filters) > DRAFT_LIMIT:
            raise Infra(f"draft берёт не больше {DRAFT_LIMIT} фильтров, получено {len(options.filters)}; всё задетое гоняет final")
        jobs = list(dict.fromkeys(project.resolve(text) for text in options.filters))
    request = {"id": f"{time.time():.6f}-{uuid.uuid4().hex[:6]}", "who": options.who, "kind": options.kind,
               "jobs": jobs, "again": getattr(options, "again", None), "pid": os.getpid(),
               "born": process_started(os.getpid()), "time": time.time()}
    mine = project.queue / f"{request['id']}.json"
    answer = project.results / mine.name
    write_atomic(mine, request)
    waiter = Waiter(project, options.wait)
    try:
        while not answer.exists():
            if try_lock(project.lock, f"check-{options.who}"):
                waiter.leading = True
                try:
                    if not answer.exists():
                        lead(project, request["id"], waiter)
                finally:
                    waiter.leading = False
                    project.status.unlink(missing_ok=True)
                    unlock(project.lock)
                continue
            holder = read_lock(project.lock)
            status = read_json(project.status)
            waiter.wait(f"замок у {holder.split(' ', 1)[-1] if holder else 'соседа'}"
                        + (f", ведущий ждёт: {status['reason']}" if status else ""), quiet=5)
        report = read_json(answer)
    except Expired:
        journal(project, who=options.who, kind=options.kind, code=3, batch=uuid.uuid4().hex[:8], merged=1,
                wait=time.time() - request["time"], build=0, tests=0, jobs=len(jobs), cached=0)
        raise
    finally:
        remove(mine)
    remove(answer)
    print("\n".join(report["lines"]))

    return report["code"]


def script(project, options):
    if not options.command:
        raise Infra("после -- нужна команда: check.py script <кто> -- команда аргументы")
    if os.environ.get("CHECK_LOCKED") == str(project.lock):
        raise Infra("check.py вызван из-под своего же script, это мёртвая блокировка")
    waiter = Waiter(project, options.wait)
    arrived, build, spent, code = time.time(), 0, 0, 3
    waited, locked = 0, False
    try:
        while not try_lock(project.lock, f"check-{options.who}"):
            waiter.wait(f"замок у {read_lock(project.lock).split(' ', 1)[-1]}", quiet=5)
        locked = waiter.leading = True
        waited = time.time() - arrived
        with slot(f"check-{options.who}", max(stack.min_free_mb for stack in project.stacks), waiter):
            began = time.time()
            try:
                for stack in project.stacks:
                    stack.build(waiter)
            except BuildFailed as error:
                code = 2
                print("\n".join([f"не собралось, ошибок {len(error.errors)}:", *error.errors]))
                return code
            build = time.time() - began
            began = time.time()
            environment = dict(os.environ, CHECK_LOCKED=str(project.lock))
            result, _, _ = spawn(options.command, os.getcwd(), options.limit, capture=False, env=environment)
            spent = time.time() - began
            code = 0 if result == 0 else 1
            if result:
                print(f"команда вышла с кодом {result}")
            for stack in project.stacks:
                if isinstance(stack, Unity) and stack.play_mode() != "stopped":
                    print("после команды редактор остался в Play Mode, сам не гашу: останови в своей команде")
    finally:
        if locked:
            project.status.unlink(missing_ok=True)
            unlock(project.lock)
        journal(project, who=options.who, kind="script", code=code, batch=uuid.uuid4().hex[:8], merged=1,
                wait=waited, build=build, tests=spent, jobs=0, cached=0)

    return code


def stats(project, hours):
    entries = []
    if project.journal.is_file():
        entries = [json.loads(line) for line in project.journal.read_text(encoding="utf-8").splitlines()]
    entries = [entry for entry in entries if entry["time"] >= time.time() - hours * 3600]
    batches = {entry["batch"]: entry for entry in entries}
    print(f"за {hours:g} ч: заявок {len(entries)}, прогонов {len(batches)}, склеено {len(entries) - len(batches)}")
    print(f"ожидание {sum(entry['wait'] for entry in entries) / 60:.1f} мин, "
          f"сборка {sum(entry['build'] for entry in batches.values()) / 60:.1f} мин, "
          f"тесты {sum(entry['tests'] for entry in batches.values()) / 60:.1f} мин")
    print(f"наборов запрошено {sum(entry['jobs'] for entry in entries)}, из кэша {sum(entry['cached'] for entry in entries)}")
    by_code = {code: sum(entry["code"] == code for entry in entries) for code in range(4)}
    print(f"зелёных {by_code[0]}, красных {by_code[1]}, не собралось {by_code[2]}, сбоев {by_code[3]}")

    return 0


def parse(argv):
    command = []
    if "--" in argv:
        command = argv[argv.index("--") + 1:]
        argv = argv[:argv.index("--")]
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--root")
    common.add_argument("--wait", type=int, default=3000)
    parser = argparse.ArgumentParser(description="Общая очередь прогонов тестов проекта")
    kinds = parser.add_subparsers(dest="kind", required=True)
    draft = kinds.add_parser("draft", parents=[common], help="черновик: до трёх фильтров набор[.тест]")
    draft.add_argument("who")
    draft.add_argument("filters", nargs="*")
    draft.add_argument("--again", help="причина повтора мигающего теста")
    final = kinds.add_parser("final", parents=[common], help="все наборы с изменившимися входами")
    final.add_argument("who")
    run = kinds.add_parser("script", parents=[common], help="команда под замком после пересборки")
    run.add_argument("who")
    run.add_argument("--limit", type=int, default=900)
    report = kinds.add_parser("stats", parents=[common], help="куда ушло время")
    report.add_argument("--hours", type=float, default=24)
    options = parser.parse_args(argv)
    options.command = command

    return options


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
    sys.stderr.reconfigure(encoding="utf-8")
    options = parse(sys.argv[1:] if argv is None else argv)
    try:
        project = Project(Path(options.root).resolve() if options.root else find_root(Path.cwd()))
        if options.kind == "stats":
            return stats(project, options.hours)
        if options.kind == "script":
            return script(project, options)
        return submit(project, options)
    except (Infra, Expired) as error:
        print(f"check.py: {error}")
        return 3


if __name__ == "__main__":
    sys.exit(main())
