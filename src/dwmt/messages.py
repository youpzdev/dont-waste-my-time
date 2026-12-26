import ctypes
import os

EN = 0
RU = 1

TABLE = {
    "description": ("One shared queue for heavy test runs on this machine",
                    "Общая очередь тяжёлых прогонов тестов на этой машине"),
    "help_draft": ("run up to three suites or tests, written as suite[.test]",
                   "до трёх фильтров набор[.тест]"),
    "help_final": ("run every suite; reuse a result only if nothing in the project changed", "все наборы; кэш только если в проекте не менялось ничего"),
    "help_script": ("run your own command under the lock after a rebuild", "своя команда под замком после пересборки"),
    "help_stats": ("show where the time went and what was not run", "куда ушло время и что не пришлось запускать"),
    "help_doctor": ("check the environment and say what is slow", "проверить окружение и сказать, что тормозит"),
    "help_affected": ("run what a change touched (by imports for pytest, everything for other stacks)",
                      "задетое правкой (для pytest по графу import, для остальных всё)"),
    "help_who": ("name of the terminal or worker asking", "кто просит: имя терминала или работника"),
    "help_again": ("reason to run again, ignoring the cache (a red result at most twice on the same inputs)",
                   "причина прогнать заново мимо кэша (красное не больше двух раз на одни входы)"),
    "help_root": ("project root, detected from the current folder by default", "корень проекта, по умолчанию по текущей папке"),
    "help_wait": ("seconds to wait in the queue before giving up", "сколько секунд ждать очереди"),

    "waiting": ("waiting: {reason}; {left} s of {limit} left", "ждём: {reason}; осталось {left} с из {limit}"),
    "expired": ("gave up after {limit} s: {reason}", "не дождались за {limit} с: {reason}"),
    "status": ("{leader} leads | {merged} merged | {stage} | {elapsed}",
               "ведёт {leader} | склеено заявок {merged} | {stage} | {elapsed}"),
    "stage_queue": ("waiting for the lock", "ждём замок"),
    "stage_editor": ("preparing the editor", "готовим редактор"),
    "stage_tests": ("tests {stack}", "тесты {stack}"),
    "stage_script": ("running your command", "выполняется команда"),

    "lock_held": ("lock is held by {holder}", "замок у {holder}"),
    "lock_neighbour": ("a neighbour", "соседа"),
    "leader_waits": ("lock is held by {holder}, the leader is waiting: {reason}",
                     "замок у {holder}, ведущий ждёт: {reason}"),
    "lock_format": ("lock {path} has an unknown format: {holder!r}, expected 'pid owner'",
                    "замок {path} в незнакомом формате: {holder!r}, ждали 'pid владелец'"),
    "lock_stale": ("removed the lock of a dead process: {holder}", "снят замок мёртвого процесса: {holder}"),
    "slots_busy": ("both heavy run slots are busy ({slots} per machine)",
                   "оба слота тяжёлых прогонов заняты ({slots} на машину)"),
    "low_memory": ("{free} MB of memory free, {need} MB required", "свободно {free} МБ памяти, нужно {need} МБ"),
    "leading": ("leading the run: {count} request(s) ({names})", "веду прогон: заявок {count} ({names})"),
    "request_dropped": ("request from {who} dropped: process {pid} is gone", "заявка {who} выброшена: процесс {pid} умер"),

    "os_error": ("{call}({subject}) failed with error {code}", "{call}({subject}) вернул ошибку {code}"),
    "spawn_failed": ("cannot start {command} in {folder}: {error}", "не запустить {command} в {folder}: {error}"),
    "spawn_timeout": ("command {command} did not finish in {limit} s and was killed with its children",
                      "команда {command} не закончилась за {limit} с и убита вместе с дочерними"),

    "root_missing": ("no project root found above {start}: no dwmt.json, tools/check.json, AGENTS.md, .git or a known stack; pass --root",
                     "корень проекта не найден вверх от {start}: нет dwmt.json, tools/check.json, AGENTS.md, .git и признаков стека, задай --root"),
    "config_bad": ("{path}: stack must be one of {stacks}, unknown fields {unknown}, got {entry}",
                   "{path}: нужен stack из {stacks}, лишние поля {unknown}, получено {entry}"),
    "no_stack": ("no stack found in {root}: no Unity, Flutter, Dart or pytest; describe it in dwmt.json",
                 "в {root} не найден ни один стек: ни Unity, ни Flutter/Dart, ни pytest, опиши его в dwmt.json"),
    "no_suite": ("no suite matches '{text}'. Known: {known}", "нет набора для фильтра '{text}'. Есть: {known}"),
    "nothing": ("none", "ничего"),
    "draft_empty": ("draft needs a filter: name your suite or test; final runs everything affected",
                    "draft без фильтра не запускается: назови свой набор или тест, всё задетое гоняет final"),
    "draft_many": ("draft takes at most {limit} filters, got {count}; final runs everything affected",
                   "draft берёт не больше {limit} фильтров, получено {count}; всё задетое гоняет final"),
    "script_empty": ("give a command after --: dwmt script <who> -- command arguments",
                     "после -- нужна команда: dwmt script <кто> -- команда аргументы"),
    "script_nested": ("dwmt was called from inside its own script command, that would deadlock",
                      "dwmt вызван из-под своего же script, это мёртвая блокировка"),
    "script_code": ("command exited with code {code}", "команда вышла с кодом {code}"),
    "script_play": ("the editor was left in Play Mode after the command; stop it in your own command",
                    "после команды редактор остался в Play Mode, сам не гашу: останови в своей команде"),

    "unity_call": ("unity {args}: {error}", "unity {args}: {error}"),
    "unity_answer": ("unity {args}: exit code {code}, answer: {answer}", "unity {args}: код {code}, ответ: {answer}"),
    "play_missing": ("editor.status returned no playMode: {status}", "editor.status не вернул playMode: {status}"),
    "play_ours": ("Play Mode: looks like our own run without a leader, waiting and not touching it",
                  "Play Mode: похоже, доигрывает наш прогон без ведущего, жду и не трогаю"),
    "play_foreign": ("Play Mode was not started by dwmt (someone is playing?), waiting and not touching it",
                     "Play Mode запущен не нами (кто-то играет?), жду и не трогаю"),
    "play_abandoned": ("Play Mode looks like an abandoned dwmt run older than {limit} s, but that cannot be proven, "
                       "so dwmt does not stop it; stop Play Mode yourself",
                       "Play Mode похож на брошенный прогон dwmt старше {limit} с, но доказать это нельзя, "
                       "поэтому dwmt его не гасит; выйди из Play Mode сам"),
    "editor_not_ready": ("editor is not ready: {errors}", "редактор не готов: {errors}"),
    "editor_compiling": ("the editor is compiling", "редактор компилирует"),
    "recompile_retry": ("rebuild {attempt}: {answer}", "пересборка {attempt}: {answer}"),
    "recompile_failed": ("scripts did not finish compiling after 5 attempts: {answer}",
                         "скрипты не дошли до готовности за 5 попыток: {answer}"),
    "rebuild_skipped": ("sources unchanged since the last rebuild, not recompiling",
                        "исходники не менялись с прошлой пересборки, не компилирую"),
    "window_failed": ("unity {word}: exit code {code}: {answer}", "unity {word}: код {code}: {answer}"),
    "bloated_unsaved": ("editor is bloated: code reload takes {seconds} s. Not restarting it, unsaved objects: {unsaved}",
                        "редактор раздулся: перезагрузка кода {seconds} с. Сам не перезапускаю, несохранённого: {unsaved}"),
    "bloated_restart": ("editor is bloated: code reload takes {seconds} s, restarting it",
                        "редактор раздулся: перезагрузка кода {seconds} с, перезапускаю"),
    "bloated_no_return": ("editor did not come back after the restart: {errors}",
                          "редактор не поднялся после перезапуска: {errors}"),
    "unsaved_scenes": ("the editor has unsaved scene or prefab changes; save or discard them, dwmt does not save for you",
                       "в редакторе несохранённая сцена или префаб; сохрани или отмени, dwmt сам не сохраняет"),
    "start_answer": ("unity command eval did not start the {mode} run, answer: {answer}",
                     "unity command eval не запустил прогон {mode}, ответ: {answer}"),
    "runner_error": ("{mode} {name}: test runner returned an error: {message}", "{mode} {name}: тест-раннер вернул ошибку: {message}"),
    "runner_timeout": ("{mode} {name}: run {run} gave no result in {limit} s", "{mode} {name}: прогон {run} не дал результата за {limit} с"),
    "run_lost": ("{mode} {name}: run {run} was lost, the editor has been out of Play Mode for {seconds} s without a result",
                 "{mode} {name}: прогон {run} потерян, редактор {seconds} с вне Play Mode и без результата"),
    "all_tests": ("all", "все"),

    "no_done": ("{command}: no done event, exit code {code}: {output}", "{command}: нет события done, код {code}: {output}"),
    "no_report": ("pytest wrote no report, exit code {code}: {output}", "pytest не записал отчёт, код {code}: {output}"),
    "pytest_code": ("pytest exited with code {code}: {output}", "pytest вышел с кодом {code}: {output}"),

    "no_python": ("no Python with pytest for {folder}: create .venv there or activate one",
                  "нет Python с pytest для {folder}: создай там .venv или активируй окружение"),

    "again_spent": ("--again for {suite} already used {used} of {limit} times on these inputs",
                    "--again для {suite} уже использован {used} раз из {limit} при этих входах"),
    "cached_from": (" (cached from {at}, same inputs)", " (из кэша от {at}, входы те же)"),
    "not_run": ("{title}: run did not happen: {reason}", "{title}: прогон не состоялся: {reason}"),
    "result": ("{title}: total {total}, passed {passed}, failed {failed}, skipped {skipped}, {seconds} s{source}",
               "{title}: всего {total}, прошло {passed}, упало {failed}, пропущено {skipped}, {seconds} с{source}"),
    "empty_filter": ("{title}: the filter selected no tests", "{title}: фильтр не выбрал ни одного теста"),
    "failures": ("Failed {count}:", "Упало {count}:"),
    "nothing_to_do": ("nothing to run: every suite is green on these inputs",
                      "менять нечего: все наборы зелёные на этих входах"),
    "not_selected": ("not run, nothing they import has changed since their last green run ({count}): {suites}",
                     "не запускались, в их импортах ничего не менялось с прошлого зелёного прогона ({count}): {suites}"),
    "inputs_moved": ("files changed during the run again ({files}), result not remembered and not trusted",
                     "файлы снова изменились во время прогона ({files}), результат не запомнен и ему нельзя верить"),
    "inputs_retry": ("files changed during the run ({files}), running once more",
                     "файлы изменились во время прогона ({files}), гоняю ещё раз"),
    "state_broken": ("warning: {path} is broken ({error}), moved to {aside}",
                     "внимание: {path} повреждён ({error}), отложен в {aside}"),
    "line_broken": ("warning: {path} line {number} is broken and skipped: {error}",
                    "внимание: {path}, строка {number} повреждена и пропущена: {error}"),
    "lock_empty": ("removed an empty abandoned lock: {path}", "снят пустой брошенный замок: {path}"),
    "no_tests": ("no tests found in {root}, this is not a pass", "в {root} не найдено ни одного теста, это не успех"),
    "stack_empty": ("warning: no tests found for {stack} in {path}", "внимание: для {stack} в {path} тестов не найдено"),
    "affected_all": ("running everything: {reason}", "гоняю всё: {reason}"),
    "doubt_environment": ("environment changed ({name})", "изменилось окружение ({name})"),
    "doubt_data": ("a non-python file or conftest changed ({name})", "изменился не-py файл или conftest ({name})"),
    "doubt_deleted": ("a file was deleted ({name})", "удалён файл ({name})"),
    "doubt_dynamic": ("dynamic import or plugin reachable from {name}", "динамический импорт или плагин достижим из {name}"),
    "doubt_unknown": ("no test imports the changed file ({name})", "изменённый файл не импортирует ни один тест ({name})"),
    "bloated_unchecked": ("editor is bloated (code reload {seconds} s) but it could not be checked, not restarting; "
                          "save your work and restart it yourself: {error}",
                          "редактор раздулся (перезагрузка кода {seconds} с), но проверить его не вышло, не перезапускаю; "
                          "сохрани работу и перезапусти сам: {error}"),
    "bloated_playing": ("editor is bloated (code reload {seconds} s) but it is in Play Mode, not restarting",
                        "редактор раздулся (перезагрузка кода {seconds} с), но в нём Play Mode, не перезапускаю"),
    "config_json": ("{path}: line {line}, column {column}: {error}", "{path}: строка {line}, колонка {column}: {error}"),
    "config_field": ("{path}: field {field} must be {wanted}, got {got!r}",
                     "{path}: поле {field} должно быть {wanted}, получено {got!r}"),
    "help_limits": ("The cache sees only files inside the project, the Python packages installed and the variables PYTHON*, "
                    "PYTEST* and those listed in \"env\" of dwmt.json. A dependency outside the project or any other variable "
                    "is invisible to it: use --again, which always bypasses a cached result.",
                    "Кэш видит только файлы проекта, установленные пакеты Python и переменные PYTHON*, PYTEST* и перечисленные "
                    "в \"env\" файла dwmt.json. Зависимость вне проекта и прочие переменные он увидеть не может: "
                    "используй --again, он всегда обходит кэш."),
    "build_failed": ("build failed, {count} error(s):", "не собралось, ошибок {count}:"),
    "infra": ("infrastructure failure: {error}", "сбой инфраструктуры: {error}"),
    "crashed": ("unexpected {kind}: {error} (path {path}); check that the path is readable and not held by another program, "
                "DWMT_DEBUG=1 prints the traceback",
                "непредвиденная {kind}: {error} (путь {path}); проверь, что путь читается и не занят другой программой, "
                "DWMT_DEBUG=1 покажет трейсбек"),

    "stats_head": ("last {hours} h: {requests} request(s), {runs} run(s), merged {merged}",
                   "за {hours} ч: заявок {requests}, прогонов {runs}, склеено {merged}"),
    "stats_spent": ("Where the time went", "Куда ушло время"),
    "stats_waited": ("Waiting: {clock} min on the clock, {total} min summed over requests",
                     "Ожидание: {clock} мин на часах, {total} мин суммой по заявкам"),
    "stats_clock": ("{clock} min on the clock, {total} summed", "{clock} мин на часах, {total} суммой"),
    "stats_no_play": ("time someone was playing is never counted as saved", "время, пока человек играл, в экономию не входит"),
    "cause_play": ("someone is playing", "человек играет"),
    "cause_lock": ("another run holds the lock", "чужой прогон держит замок"),
    "cause_slot": ("no free slot or memory", "нет слота или памяти"),
    "cause_editor": ("editor not ready", "редактор не готов"),
    "stats_editor": ("rebuild and checks", "пересборка и проверки"),
    "stats_tests": ("tests themselves", "сами тесты"),
    "stats_overhead": ("launch overhead", "накладные запуска"),
    "stats_saved": ("Not run, so not waited for: {minutes} min", "Не запускалось, значит не ждали: {minutes} мин"),
    "stats_cache": ("{count} suite result(s) from cache", "результатов из кэша: {count}"),
    "stats_shared": ("{count} duplicate suite request(s) merged into one run", "повторных заявок на набор слито в один прогон: {count}"),
    "stats_builds": ("{count} rebuild(s) skipped, sources unchanged (priced at your average rebuild)",
                     "пересборок пропущено, исходники те же: {count} (по средней вашей пересборке)"),
    "stats_entries": ("{count} extra test launch(es) avoided by grouping suites (not priced)",
                      "лишних запусков тестов убрано склейкой наборов: {count} (в минуты не переведено)"),
    "minutes": ("min", "мин"),
    "stats_codes": ("green {green}, red {red}, not built {broken}, failed runs {infra}",
                    "зелёных {green}, красных {red}, не собралось {broken}, сбоев {infra}"),
    "stats_requested": ("suites requested {jobs}, answered from cache {cached}", "наборов запрошено {jobs}, из кэша {cached}"),

    "doctor_ok": ("ok   {text}", "ок    {text}"),
    "doctor_bad": ("slow {text}", "плохо {text}"),
    "doctor_python": ("Python {version}", "Python {version}"),
    "doctor_project": ("project {root}, stacks: {stacks}", "проект {root}, стеки: {stacks}"),
    "doctor_memory": ("{free} MB of memory free", "свободно памяти {free} МБ"),
    "doctor_memory_low": ("only {free} MB of memory free, heavy runs will swap or wait; close something big",
                          "свободно всего {free} МБ памяти, тяжёлые прогоны будут свопиться или ждать; закрой что-нибудь крупное"),
    "doctor_tool": ("{tool} found: {path}", "{tool} найден: {path}"),
    "doctor_tool_missing": ("{tool} is not on PATH, {stack} runs will fail", "{tool} нет в PATH, прогоны {stack} не пойдут"),
    "doctor_reload": ("last Unity domain reload {seconds} s", "последняя перезагрузка домена Unity {seconds} с"),
    "doctor_reload_slow": ("Unity domain reload takes {seconds} s, the editor is bloated; restart it",
                           "перезагрузка домена Unity занимает {seconds} с, редактор раздулся; перезапусти его"),
    "doctor_reload_unknown": ("no domain reload found in {path}", "в {path} нет записей о перезагрузке домена"),
    "doctor_play_reload": ("{project}: every Play Mode entry reloads the domain (Project Settings, Editor, Enter Play Mode Settings); "
                           "turning it off saves about {seconds} s per entry if your code resets its statics",
                           "{project}: каждый вход в Play Mode перезагружает домен (Project Settings, Editor, Enter Play Mode Settings); "
                           "без этого каждый вход быстрее примерно на {seconds} с, если код сам сбрасывает статику"),
    "doctor_play_fast": ("{project}: Play Mode entry does not reload the domain", "{project}: вход в Play Mode без перезагрузки домена"),
}


def language():
    chosen = os.environ.get("DWMT_LANG")
    if not chosen:
        chosen = os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or os.environ.get("LANG")
    if not chosen and os.name == "nt":
        chosen = "ru" if ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF == 0x19 else "en"

    return RU if (chosen or "").lower().startswith("ru") else EN


def t(key, **values):
    return TABLE[key][language()].format(**values)
