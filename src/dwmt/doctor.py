import platform
import re
import shutil

from dwmt import system
from dwmt.messages import t
from dwmt.stacks.unity import SLOW_RELOAD, Unity


def line(good, key, **values):
    print(t("doctor_ok" if good else "doctor_bad", text=t(key, **values)))


def reloads_on_play(path):
    settings = path / "ProjectSettings" / "EditorSettings.asset"
    if not settings.is_file():
        return True
    text = settings.read_text(encoding="utf-8", errors="replace")
    enabled = re.search(r"m_EnterPlayModeOptionsEnabled:\s*(\d+)", text)
    options = re.search(r"m_EnterPlayModeOptions:\s*(\d+)", text)

    return not (enabled and options and enabled[1] == "1" and int(options[1]) & 1)


def check(project):
    line(True, "doctor_python", version=platform.python_version())
    line(True, "doctor_project", root=project.root, stacks=", ".join(stack.label() for stack in project.stacks))
    free = system.free_mb()
    need = max([4096, *(stack.min_free_mb for stack in project.stacks)])
    line(free >= need, "doctor_memory" if free >= need else "doctor_memory_low", free=free)
    for stack in project.stacks:
        found = shutil.which(stack.tool)
        if stack.tool != "python":
            if found:
                line(True, "doctor_tool", tool=stack.tool, path=found)
            else:
                line(False, "doctor_tool_missing", tool=stack.tool, stack=stack.label())
        if not isinstance(stack, Unity):
            continue
        seconds = stack.reload_seconds()
        if seconds is None:
            line(True, "doctor_reload_unknown", path=stack.log_path())
        else:
            key = "doctor_reload_slow" if seconds >= SLOW_RELOAD else "doctor_reload"
            line(seconds < SLOW_RELOAD, key, seconds=f"{seconds:.1f}")
        if reloads_on_play(stack.path):
            line(False, "doctor_play_reload", project=stack.path.name, seconds="?" if seconds is None else f"{seconds:.1f}")
        else:
            line(True, "doctor_play_fast", project=stack.path.name)

    return 0
