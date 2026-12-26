import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

from dwmt.errors import BuildFailed, Infra
from dwmt.files import digest, read_json, walk, write_atomic
from dwmt.messages import t
from dwmt.output import screen
from dwmt.stacks.base import Stack, case

SLOW_RELOAD = 12
LOST_EVERY = 15
MODES = ("EditMode", "PlayMode")
TRANSIENT = ("timed out", "unreachable", "refused", "reload", "not connected")
UNSAVED = ("var n = 0; for (var i = 0; i < UnityEngine.SceneManagement.SceneManager.sceneCount; i++) "
           "if (UnityEngine.SceneManagement.SceneManager.GetSceneAt(i).isDirty) n++; "
           "if (UnityEditor.SceneManagement.PrefabStageUtility.GetCurrentPrefabStage() != null) n++; "
           "foreach (var o in UnityEngine.Resources.FindObjectsOfTypeAll<UnityEngine.ScriptableObject>()) "
           "if (UnityEditor.EditorUtility.IsPersistent(o) && UnityEditor.EditorUtility.IsDirty(o) "
           "&& UnityEditor.AssetDatabase.GetAssetPath(o).StartsWith(\"Assets/\")) n++; return n;")
START = """if (UnityEditor.EditorApplication.isPlayingOrWillChangePlaymode) return "playing";
if (UnityEditor.EditorApplication.isCompiling) return "compiling";
for (var i = 0; i < UnityEngine.SceneManagement.SceneManager.sceneCount; i++)
    if (UnityEngine.SceneManagement.SceneManager.GetSceneAt(i).isDirty) return "unsaved";
if (UnityEditor.SceneManagement.PrefabStageUtility.GetCurrentPrefabStage() != null) return "unsaved";
var runner = System.Type.GetType("Unity.Pipeline.Editor.Testing.PipelineTestRunner, Unity.Pipeline.Editor", true);
var flags = System.Reflection.BindingFlags.Static | System.Reflection.BindingFlags.Public | System.Reflection.BindingFlags.NonPublic;
var previous = runner.GetField("m_ActiveCollector", flags).GetValue(null);
if (previous != null) runner.GetMethod("UnregisterCollector", flags).Invoke(null, new[] { previous });
System.IO.File.Delete("Temp/pipeline_test_status.json");
var request = "{\\"id\\":\\"__RUN__\\",\\"filter\\":\\"\\",\\"filterType\\":\\"testname\\",\\"mode\\":\\"__MODE__\\",\\"includeExplicit\\":false,\\"isSync\\":false";
System.IO.File.WriteAllText("Temp/pipeline_test_request.json", request + "}");
var tick = runner.Assembly.GetType("Unity.Pipeline.Editor.Commands.AutoTickCommand");
if (tick != null) tick.GetMethod("KeepTickingForTestRun", flags).Invoke(null, null);
runner.GetMethod("CheckForPendingTests", flags).Invoke(null, null);
if ("__MODE__" == "PlayMode") runner.GetMethod("ResetPlayModeAssemblyCache", flags).Invoke(null, null);
var api = UnityEngine.ScriptableObject.CreateInstance<UnityEditor.TestTools.TestRunner.Api.TestRunnerApi>();
api.RetrieveTestList(UnityEditor.TestTools.TestRunner.Api.TestMode.__MODE__, root => {
try {
var names = new System.Collections.Generic.List<string>();
var open = new System.Collections.Generic.Stack<UnityEditor.TestTools.TestRunner.Api.ITestAdaptor>();
open.Push(root);
while (open.Count > 0) {
    var test = open.Pop();
    if (test.RunState == UnityEditor.TestTools.TestRunner.Api.RunState.Explicit) continue;
    if (test.TypeInfo != null && test.TypeInfo.Type != null && System.Array.Exists(test.TypeInfo.Type.GetCustomAttributes(true), item => item.GetType().Name == "ExplicitAttribute")) continue;
    if (test.Method != null && System.Array.Exists(test.Method.MethodInfo.GetCustomAttributes(true), item => item.GetType().Name == "ExplicitAttribute")) continue;
    if (!test.HasChildren && !test.IsSuite) {
        if (System.Text.RegularExpressions.Regex.IsMatch(test.FullName, @"__PATTERN__")) names.Add(test.FullName);
        continue;
    }
    foreach (var child in test.Children) open.Push(child);
}
if (names.Count == 0) {
    System.IO.File.WriteAllText("Temp/pipeline_test_status.json", "{\\"id\\":\\"__RUN__\\",\\"status\\":\\"completed\\",\\"duration\\":0,\\"results\\":[]}");
    System.IO.File.Delete("Temp/pipeline_test_request.json");
    var idle = runner.GetField("m_ActiveCollector", flags).GetValue(null);
    if (idle != null) runner.GetMethod("UnregisterCollector", flags).Invoke(null, new[] { idle });
    return;
}
var filter = new UnityEditor.TestTools.TestRunner.Api.Filter { testMode = UnityEditor.TestTools.TestRunner.Api.TestMode.__MODE__, testNames = names.ToArray() };
var id = api.Execute(new UnityEditor.TestTools.TestRunner.Api.ExecutionSettings(filter));
System.IO.File.WriteAllText("Temp/pipeline_test_request.json", request + ",\\"runId\\":\\"" + id + "\\"}");
} catch (System.Exception error) {
var text = error.Message.Replace('\\\\', '/').Replace('"', ' ').Replace('\\n', ' ').Replace('\\r', ' ');
System.IO.File.WriteAllText("Temp/pipeline_test_status.json", "{\\"id\\":\\"__RUN__\\",\\"status\\":\\"error\\",\\"message\\":\\"" + text + "\\"}");
}
});
return "started";"""


class Unity(Stack):
    name = "unity"
    tool = "unity"

    def __init__(self, path, options):
        super().__init__(path, options)
        self.assets = path / "Assets"
        self.tests = path / options.get("tests", "Assets/Tests")
        self.state = None
        self.marker = None

    def files(self, root):
        return [item for item in root.rglob("*") if item.is_file() and not item.name.startswith("InitTestScene")]

    def mode(self, path):
        if any(part in ("EditMode", "Editor") for part in path.relative_to(self.path).parts):
            return "EditMode"

        return "PlayMode"

    def test_files(self):
        found = {}
        for path in sorted(self.tests.rglob("*.cs")):
            if re.search(r"\[(?:Unity)?Test(?:Case|CaseSource)?\b", path.read_text(encoding="utf-8-sig")):
                found[f"{self.mode(path)}/{path.stem}"] = path

        return found

    def suites(self):
        return sorted(self.test_files())

    def resolve(self, text):
        for suite in self.suites():
            stem = suite.split("/")[1]
            for alias in (stem, suite):
                if text == alias:
                    return suite, ""
                if text.startswith(alias + "."):
                    return suite, text[len(alias) + 1:]

        return None

    def hashes(self, suites):
        sources = {path: path.read_text(encoding="utf-8-sig") for path in self.files(self.assets) if path.suffix == ".cs"}
        words = {path: set(re.findall(r"\w+", text)) for path, text in sources.items()}
        owners = {}
        for path, text in sources.items():
            for name in re.findall(r"\b(?:class|struct|interface|enum)\s+(\w+)", text):
                owners.setdefault(name, set()).add(path)
        content = []
        for folder in self.options.get("content", []):
            content += [path for path in self.files(self.path / folder) if path.suffix not in (".cs", ".asmdef")]
        separate = set(content)
        common = [path for path in self.files(self.assets) if path.suffix != ".cs" and path not in separate]
        common += self.files(self.path / "ProjectSettings") + self.files(self.path / "Packages")
        total = digest(self.path, common)
        tests = self.test_files()
        result = {}
        for suite in suites:
            found, queue = set(), [tests[suite]]
            while queue:
                current = queue.pop()
                if current in found:
                    continue
                found.add(current)
                queue += [owner for word in words[current] for owner in owners.get(word, ())]
            if any('"Assets/' in sources[item] for item in found):
                found.update(content)
            result[suite] = total + digest(self.path, found)

        return result

    def stamp(self):
        total = hashlib.sha256()
        for folder in ("Assets", "Packages", "ProjectSettings"):
            for path in sorted(walk(self.path / folder, skip=set())):
                if path.name.startswith("InitTestScene"):
                    continue
                info = path.stat()
                total.update(f"{path.relative_to(self.path).as_posix()}|{info.st_size}|{info.st_mtime_ns}\n".encode())

        return total.hexdigest()

    def cli(self):
        chosen = os.environ.get("DWMT_UNITY_CLI")
        if chosen:
            return shlex.split(chosen, posix=True)

        return [shutil.which("unity") or "unity"]

    def unity(self, *args, timeout=120):
        shown = " ".join(args[:3])[:120]
        try:
            result = subprocess.run([*self.cli(), *args, "--project-path", str(self.path), "--format", "json"],
                                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise Infra(t("unity_call", args=shown, error=error))
        screen.tick()
        try:
            return json.loads(result.stdout)
        except json.JSONDecodeError:
            raise Infra(t("unity_answer", args=shown, code=result.returncode,
                          answer=result.stdout[-400:] + result.stderr[-400:]))

    def command(self, *args, tries=4):
        for attempt in range(tries):
            answer = self.unity("command", *args)
            if answer["success"]:
                return answer["data"]["result"]
            text = json.dumps(answer["errors"], ensure_ascii=False)
            if attempt + 1 == tries or not any(word in text.lower() for word in TRANSIENT):
                raise Infra(t("unity_call", args="command " + " ".join(args)[:120], error=text[:800]))
            time.sleep(4)

    def play_mode(self):
        status = self.command("editor.status")
        found = {key.lower(): value for key, value in status.items()} if isinstance(status, dict) else {}
        if "playmode" not in found:
            raise Infra(t("play_missing", status=json.dumps(status, ensure_ascii=False)[:400]))

        return found["playmode"]

    def our_run_in_flight(self):
        marker = read_json(self.marker)
        try:
            request = read_json(self.path / "Temp" / "pipeline_test_request.json")
        except json.JSONDecodeError:
            return False

        return bool(marker and request and request.get("id") == marker["run"]
                    and any(self.assets.glob("InitTestScene*.unity")))

    def guard(self, waiter):
        seen = time.time()
        while self.play_mode() != "stopped":
            if self.our_run_in_flight():
                if time.time() - seen > self.limit:
                    screen.say(t("play_abandoned", limit=self.limit))
                    self.command("test", "cancel")
                    self.command("editor.playmode", "stop")
                    self.marker.unlink(missing_ok=True)
                waiter.wait(t("play_ours"), "editor")
            else:
                waiter.wait(t("play_foreign"), "play")

    def build(self, waiter):
        built = self.state / f"built-{hashlib.sha256(str(self.path).encode()).hexdigest()[:8]}.json"
        stamp = self.stamp()
        last = read_json(built)
        self.skipped_build = bool(last) and last["stamp"] == stamp
        if self.skipped_build:
            screen.say(t("rebuild_skipped"))
        else:
            self.recompile(waiter)
            write_atomic(built, {"stamp": stamp})
        self.refresh(waiter)

    def recompile(self, waiter):
        last = ""
        for attempt in range(5):
            self.guard(waiter)
            answer = self.unity("recompile", timeout=420)
            data = answer.get("data") or {}
            if data.get("errors"):
                raise BuildFailed([self.describe(error) for error in data["errors"]])
            status = data.get("status")
            if answer["success"] and status == "up_to_date":
                return
            if answer["success"] and status == "completed" and not data.get("compiling") and not data.get("compilationFailed"):
                self.ready()
                return
            last = json.dumps(answer.get("errors") or data, ensure_ascii=False)[:600]
            screen.say(t("recompile_retry", attempt=attempt + 1, answer=last))
            self.ready()
        raise Infra(t("recompile_failed", answer=last))

    def ready(self):
        answer = self.unity("status", "--until-ready", timeout=420)
        if not answer["success"]:
            raise Infra(t("editor_not_ready", errors=json.dumps(answer["errors"], ensure_ascii=False)[:600]))

    def window(self, word):
        result = subprocess.run([*self.cli(), word, str(self.path)], capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=180)
        if result.returncode:
            raise Infra(t("window_failed", word=word, code=result.returncode,
                          answer=result.stdout[-400:] + result.stderr[-400:]))

    def log_path(self):
        chosen = os.environ.get("DWMT_UNITY_LOG")
        if chosen:
            return Path(chosen)
        if os.name == "nt":
            return Path(os.environ["LOCALAPPDATA"]) / "Unity" / "Editor" / "Editor.log"
        if sys.platform == "darwin":
            return Path.home() / "Library" / "Logs" / "Unity" / "Editor.log"

        return Path.home() / ".config" / "unity3d" / "Editor.log"

    def reload_seconds(self):
        log = self.log_path()
        if not log.exists():
            return None
        found = re.findall(rb"Domain Reload Profiling: (\d+)ms", log.read_bytes())

        return int(found[-1]) / 1000 if found else None

    def refresh(self, waiter):
        seconds = self.reload_seconds()
        if seconds is None or seconds < SLOW_RELOAD:
            return
        self.guard(waiter)
        unsaved = self.command("eval", UNSAVED)
        if str(unsaved) != "0":
            screen.say(t("bloated_unsaved", seconds=f"{seconds:.0f}", unsaved=unsaved))
            return
        screen.say(t("bloated_restart", seconds=f"{seconds:.0f}"))
        self.window("close")
        self.window("open")
        answer = self.unity("status", "--until-ready", timeout=420)
        if not answer["success"]:
            raise Infra(t("bloated_no_return", errors=json.dumps(answer["errors"], ensure_ascii=False)[:600]))

    def describe(self, error):
        if not isinstance(error, dict) or "file" not in error:
            return json.dumps(error, ensure_ascii=False)

        return f"{error['file']}:{error.get('line')}: {error.get('message')}"

    def pattern(self, mode, wanted):
        every = {suite for suite in self.suites() if suite.startswith(mode + "/")}
        if every <= {suite for suite, part in wanted if not part}:
            return ""
        names = []
        for suite, part in wanted:
            stem = suite.split("/")[1]
            names.append(re.escape(stem) + r"\." + re.escape(part))

        return r"(?i)(^|\.)(?:" + "|".join(dict.fromkeys(names)) + ")"

    def run(self, jobs, waiter):
        results = {}
        by_mode = {}
        for suite, part in jobs:
            by_mode.setdefault(suite.split("/")[0], []).append((suite, part))
        for mode, wanted in by_mode.items():
            try:
                outcome = self.test(mode, self.pattern(mode, wanted), waiter)
            except Infra as error:
                results.update({job: {"infra": str(error)} for job in wanted})
                continue
            results.update(self.share(wanted, outcome))

        return results

    def share(self, wanted, outcome):
        results, owned = {}, set()
        for suite, part in wanted:
            needle = f".{suite.split('/')[1]}.{part}".lower()
            cases = [item for item in outcome["cases"] if needle in f".{item['name']}".lower()]
            owned.update(item["name"] for item in cases)
            results[(suite, part)] = {"cases": cases, "seconds": sum(item["seconds"] for item in cases)}
        strays = [item for item in outcome["cases"] if item["name"] not in owned and item["status"] == "Failed"]
        for result in results.values():
            result["cases"] = result["cases"] + strays

        return results

    def start(self, mode, pattern, waiter):
        run = uuid.uuid4().hex
        code = " ".join(START.split("\n")).replace("__RUN__", run).replace("__MODE__", mode).replace("__PATTERN__", pattern.replace(chr(34), chr(34) * 2))
        while True:
            answer = self.command("eval", code, tries=1)
            if answer == "started":
                write_atomic(self.marker, {"run": run})
                return run
            if answer == "playing":
                self.guard(waiter)
            elif answer == "compiling":
                waiter.wait(t("editor_compiling"), "editor")
            elif answer == "unsaved":
                raise Infra(t("unsaved_scenes"))
            else:
                raise Infra(t("start_answer", mode=mode, answer=json.dumps(answer, ensure_ascii=False)[:600]))

    def test(self, mode, pattern, waiter):
        name = pattern or t("all_tests")
        run = self.start(mode, pattern, waiter)
        end = time.time() + self.limit
        pause = 0.05
        look = time.time() + LOST_EVERY
        idle = 0
        while time.time() < end:
            time.sleep(pause)
            pause = min(pause * 1.2, 0.25)
            screen.tick()
            try:
                state = read_json(self.path / "Temp" / "pipeline_test_status.json")
            except json.JSONDecodeError:
                continue
            if not state or state.get("id") != run or state.get("status") not in ("completed", "error"):
                if mode == "PlayMode" and time.time() > look:
                    look = time.time() + LOST_EVERY
                    idle = idle + 1 if self.play_mode() == "stopped" else 0
                    if idle == 3:
                        self.marker.unlink(missing_ok=True)
                        raise Infra(t("run_lost", mode=mode, name=name, run=run, seconds=3 * LOST_EVERY))
                continue
            self.marker.unlink(missing_ok=True)
            if state["status"] == "error":
                raise Infra(t("runner_error", mode=mode, name=name, message=state.get("message")))
            cases = [case(item["fullName"], item["status"], item.get("message") or "", item["duration"])
                     for item in state["results"]]
            return {"cases": cases, "seconds": state["duration"]}
        raise Infra(t("runner_timeout", mode=mode, name=name, run=run, limit=self.limit))
