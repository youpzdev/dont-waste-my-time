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
from dwmt.files import changed, inputs, load_state, manifest, read_json, remove, stamp, walk, write_atomic
from dwmt.messages import t
from dwmt.output import screen
from dwmt.stacks.base import Stack, case

SLOW_RELOAD = 12
LOST_EVERY = 15
LOG_CHUNK = 1 << 20
CODE = (".cs", ".asmdef", ".asmref")
CODE_META = tuple(f"{suffix}.meta" for suffix in CODE)
READS_SOURCES = re.compile(r'\.(?:cs|asmdef|asmref)\b[^"\n]*"')
COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)
SHAPE = re.compile(r"\bnamespace\s+[\w.]+\s*\{|\b(?:class|struct|record|interface|enum)\s+(\w+)|[{}]")
EXTENSION = re.compile(r"\bstatic\b[^;{}()]*?\b(\w+)\s*(?:<[^<>]*>)?\(\s*this\s")
MODES = ("EditMode", "PlayMode")
ATTRIBUTE = (r"\[(?:[^\[\]\n]*?,\s*)?(?:[\w.]+\.)?(?:UnityTest|TestCaseSource|TestCase|Theory|Test)"
             r"(?:Attribute)?\s*[\](,]")
TRANSIENT = ("timed out", "unreachable", "refused", "reload", "not connected", "invalid response format",
             "http 400: bad request")
STILL_BROKEN = "still have compile errors"
COMPILE_ERROR = re.compile(r"\berror [A-Z]+\d+:")
MISSING = ("pipeline instance", "экземпляр pipeline")
PATIENCE = 60
PAUSE = 2
UNSAVED = ("if (UnityEditor.EditorApplication.isPlayingOrWillChangePlaymode) return \"playing\"; "
           "var n = 0; for (var i = 0; i < UnityEngine.SceneManagement.SceneManager.sceneCount; i++) "
           "if (UnityEngine.SceneManagement.SceneManager.GetSceneAt(i).isDirty) n++; "
           "if (UnityEditor.SceneManagement.PrefabStageUtility.GetCurrentPrefabStage() != null) n++; "
           "foreach (var o in UnityEngine.Resources.FindObjectsOfTypeAll<UnityEngine.Object>()) "
           "if (UnityEditor.EditorUtility.IsPersistent(o) && UnityEditor.EditorUtility.IsDirty(o)) { "
           "var p = UnityEditor.AssetDatabase.GetAssetPath(o); if (p.StartsWith(\"Assets/\") "
           "|| p.StartsWith(\"Packages/\") || p.StartsWith(\"ProjectSettings/\")) n++; } return n.ToString();")
START = """if (UnityEditor.SessionState.GetString("dwmt.run", "") == "__RUN__") return "started";
if (UnityEditor.EditorApplication.isPlayingOrWillChangePlaymode) return "playing";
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
UnityEditor.SessionState.SetString("dwmt.run", "__RUN__");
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


class Hung(Infra):
    pass


def exposed(text):
    text = COMMENT.sub("", text)
    every, outer, spaces, depth = set(), set(), [], 0
    for found in SHAPE.finditer(text):
        if found[1]:
            every.add(found[1])
            if depth == len(spaces):
                outer.add(found[1])
        elif found[0] == "}":
            depth -= 1
            if spaces and depth < spaces[-1]:
                spaces.pop()
        else:
            depth += 1
            if found[0] != "{":
                spaces.append(depth)

    return (every if depth else outer) | set(EXTENSION.findall(text))


class Unity(Stack):
    name = "unity"
    tool = "unity"
    compiled = "Library/ScriptAssemblies"

    def __init__(self, path, options):
        super().__init__(path, options)
        self.assets = path / "Assets"
        self.tests = path / options.get("tests", "Assets/Tests")
        self.state = None
        self.marker = None
        self.known = None
        self.built = None
        self.late = ""
        self.fresh = None
        self.texts = {}

    def mode(self, path):
        if any(part in ("EditMode", "Editor") for part in path.relative_to(self.path).parts):
            return "EditMode"

        return "PlayMode"

    def test_files(self):
        found = {}
        for path in sorted(self.tests.rglob("*.cs")):
            if re.search(ATTRIBUTE, path.read_text(encoding="utf-8-sig")):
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

    def local_packages(self):
        listing = self.path / "Packages" / "manifest.json"
        if not listing.is_file():
            return []
        found = re.findall(r'"file:([^"]+)"', listing.read_text(encoding="utf-8-sig"))

        return [(self.path / "Packages" / item).resolve() for item in found]

    def manifests(self, suites):
        folders = [self.assets, self.path / "ProjectSettings", self.path / "Packages", *self.local_packages()]
        folders += [self.path / folder for folder in self.options.get("content", [])]
        files = {path for folder in folders for path in inputs(folder, self.exclude)}
        files |= {path for path in self.local_packages() if path.is_file()}
        store = self.state and self.state / f"digests-{self.mark()}.json"
        if self.known is None:
            self.known = store and load_state(store) or {}
        before = dict(self.known)
        found = dict(manifest(self.path, files, self.known), **self.watched())
        names = {str(path) for path in files}
        self.known = {name: entry for name, entry in self.known.items() if name in names}
        if store and self.known != before:
            write_atomic(store, self.known)

        return {suite: found for suite in suites}

    def mark(self):
        return hashlib.sha256(str(self.path).encode()).hexdigest()[:8]

    def stamp(self):
        folders = [*(self.path / name for name in ("Assets", "Packages", "ProjectSettings")), *self.local_packages()]

        files = [path for folder in folders for path in walk(folder, skip=set()) if not path.name.startswith("InitTestScene")]

        return stamp(self.path, files + [path for path in self.local_packages() if path.is_file()])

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
        except subprocess.TimeoutExpired as error:
            raise Hung(t("unity_call", args=shown, error=error))
        except OSError as error:
            raise Infra(t("unity_call", args=shown, error=error))
        screen.tick()
        try:
            return json.loads(result.stdout)
        except json.JSONDecodeError:
            raise Infra(t("unity_answer", args=shown, code=result.returncode,
                          answer=result.stdout[-400:] + result.stderr[-400:]))

    def passing(self, text):
        if any(word in text.lower() for word in MISSING):
            return (self.path / "Temp" / "UnityLockfile").exists()

        return any(word in text.lower() for word in TRANSIENT)

    def command(self, *args):
        end = None
        while True:
            try:
                answer = self.unity("command", *args)
            except Hung as error:
                text, passing = str(error), True
            else:
                if answer["success"]:
                    return answer["data"]["result"]
                text = json.dumps(answer["errors"], ensure_ascii=False)
                passing = self.passing(text)
            if not passing or end and time.time() > end:
                raise Infra(t("unity_call", args="command " + " ".join(args)[:120], error=text[:800]))
            if not end:
                end = time.time() + PATIENCE
                screen.say(t("editor_hiccup", seconds=PATIENCE, error=text[:300]))
            time.sleep(PAUSE)

    def play_mode(self):
        status = self.command("editor.status")
        found = {key.lower(): value for key, value in status.items()} if isinstance(status, dict) else {}
        if "playmode" not in found:
            raise Infra(t("play_missing", status=json.dumps(status, ensure_ascii=False)[:400]))

        return found["playmode"]

    def our_run_in_flight(self):
        marker = load_state(self.marker)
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
                    seen = float("inf")
                waiter.wait(t("play_ours"), "editor")
            else:
                waiter.wait(t("play_foreign"), "play")

    def build(self, waiter):
        self.built = self.state / f"built-{self.mark()}.json"
        self.fresh = self.state / f"fresh-{self.mark()}.json"
        stamp = self.stamp()
        last = load_state(self.built)
        self.skipped_build = bool(last) and last["stamp"] == stamp
        if self.skipped_build:
            screen.say(t("rebuild_skipped"))
        else:
            self.recompile(waiter)
            write_atomic(self.built, {"stamp": stamp})
        self.refresh(waiter)
        self.late = self.stamp()

    def confirm(self):
        if self.built and self.late:
            write_atomic(self.built, {"stamp": self.late})
            self.late = ""

    def disturbed(self, before, after):
        names = changed(before, after)

        return [name for name in names if not (name.endswith(".meta") and name not in before
                                               and name.removesuffix(".meta") not in names)]

    def seal(self):
        library = self.path / "Library" / "ScriptAssemblies"
        files = sorted(library.glob("*.dll"))
        if not files:
            return None

        return {"code": stamp(library, files), "readers": self.readers()}

    def facts(self, path):
        info = path.stat()
        mark = (info.st_size, info.st_mtime_ns)
        if path not in self.texts or self.texts[path][0] != mark:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
            self.texts[path] = mark, bool(READS_SOURCES.search(text)), exposed(text), set(re.findall(r"\w+", text))

        return self.texts[path][1:]

    def readers(self):
        suites = self.test_files()
        tests = set(self.tests.rglob("*.cs"))
        sources = tests | {path for folder in (self.assets, self.path / "Packages", *self.local_packages())
                           for path in walk(folder, skip=set()) if path.suffix == ".cs"}
        facts = {path: self.facts(path) for path in sources}
        found = {path for path in sources if facts[path][0]}
        fresh = found
        while fresh:
            helpers = {name for path in fresh for name in facts[path][1]}
            fresh = {path for path in sources - found if helpers & facts[path][2]}
            found |= fresh
        found &= tests
        if found - set(suites.values()):
            return set(suites)

        return {suite for suite, path in suites.items() if path in found}

    def selects(self, suite, part, name):
        return f".{suite.split('/')[1]}.{part}".lower() in f".{name}".lower()

    def doubt(self, suite, names, before, after, readers):
        if suite in readers:
            return names

        return [name for name in names if not name.startswith(("Assets/", "Packages/"))
                or not (name.endswith(CODE) or name.endswith(CODE_META) and (name in before) != (name in after))]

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
            if STILL_BROKEN in last.lower():
                raise BuildFailed(self.console_errors() or [last])
            screen.say(t("recompile_retry", attempt=attempt + 1, answer=last))
            self.ready()
        raise Infra(t("recompile_failed", answer=last))

    def console_errors(self):
        try:
            entries = self.command("console.get", "--level", "error")["entries"]
        except Infra as error:
            return [str(error)]

        return list(dict.fromkeys(entry["message"] for entry in entries if COMPILE_ERROR.search(entry["message"])))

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
        with log.open("rb") as stream:
            left, tail = stream.seek(0, os.SEEK_END), b""
            while left:
                size = min(LOG_CHUNK, left)
                left -= size
                stream.seek(left)
                chunk = stream.read(size) + tail
                found = re.findall(rb"Domain Reload Profiling: (\d+)ms", chunk)
                if found:
                    return int(found[-1]) / 1000
                tail = chunk[:64]

        return None

    def refresh(self, waiter):
        limit = self.options.get("restart")
        seconds = self.reload_seconds() if limit else None
        if seconds is None:
            return
        fresh = load_state(self.fresh)
        if fresh and fresh["seconds"] is None:
            write_atomic(self.fresh, {"seconds": seconds})
            return
        if seconds < max(limit, 2 * fresh["seconds"] if fresh else 0):
            return
        try:
            self.guard(waiter)
            unsaved = str(self.command("eval", UNSAVED))
            mode = self.play_mode()
        except Infra as error:
            screen.say(t("bloated_unchecked", seconds=f"{seconds:.0f}", error=error))
            return
        if unsaved == "playing" or mode != "stopped":
            screen.say(t("bloated_playing", seconds=f"{seconds:.0f}"))
            return
        if unsaved != "0":
            screen.say(t("bloated_unsaved", seconds=f"{seconds:.0f}", unsaved=unsaved))
            return
        screen.say(t("bloated_restart", seconds=f"{seconds:.0f}"))
        self.window("close")
        self.window("open")
        answer = self.unity("status", "--until-ready", timeout=420)
        if not answer["success"]:
            raise Infra(t("bloated_no_return", errors=json.dumps(answer["errors"], ensure_ascii=False)[:600]))
        write_atomic(self.fresh, {"seconds": self.reload_seconds()})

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
            cases = [item for item in outcome["cases"] if self.selects(suite, part, item["name"])]
            owned.update(item["name"] for item in cases)
            results[(suite, part)] = {"cases": cases, "seconds": sum(item["seconds"] for item in cases)}
        strays = [dict(item, stray=True) for item in outcome["cases"] if item["name"] not in owned and item["status"] == "Failed"]
        for result in results.values():
            result["cases"] = result["cases"] + strays

        return results

    def start(self, mode, pattern, waiter):
        run = uuid.uuid4().hex
        code = " ".join(START.split("\n")).replace("__RUN__", run).replace("__MODE__", mode).replace("__PATTERN__", pattern.replace(chr(34), chr(34) * 2))
        while True:
            answer = self.command("eval", code)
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
                        remove(self.marker)
                        raise Infra(t("run_lost", mode=mode, name=name, run=run, seconds=3 * LOST_EVERY))
                continue
            remove(self.marker)
            if state["status"] == "error":
                raise Infra(t("runner_error", mode=mode, name=name, message=state.get("message")))
            cases = [case(item["fullName"], item["status"], item.get("message") or "", item["duration"])
                     for item in state["results"]]
            return {"cases": cases, "seconds": state["duration"]}
        raise Infra(t("runner_timeout", mode=mode, name=name, run=run, limit=self.limit))
