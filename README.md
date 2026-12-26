<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/hero-dark.svg">
  <img src="assets/hero-light.svg" width="800" alt="dwmt, don't waste my time: five agents press the same Play button one after another, then stack up and press it once">
</picture>

# dwmt: one test queue for AI coding agents

[![tests](https://github.com/youpzdev/dont-waste-my-time/actions/workflows/tests.yml/badge.svg)](https://github.com/youpzdev/dont-waste-my-time/actions/workflows/tests.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-informational)
![no dependencies](https://img.shields.io/badge/dependencies-none-informational)
[![license: MIT](https://img.shields.io/badge/license-MIT-informational)](LICENSE)

[Русская версия](README.ru.md)

Run several Claude Code, Codex or Cursor agents in one Unity project and they fight over one editor. Each of them rebuilds, enters Play Mode and waits on its own, sometimes while you are in the middle of playing.

`dwmt` (don't waste my time) puts those runs in one queue. Requests that arrive together run together, unchanged code is answered from cache, and a Play Mode that `dwmt` did not start is left alone. Unity comes first. Flutter and pytest are found automatically, and any other command-line test runner takes three lines of config.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/race-dark.svg">
  <img src="assets/race-light.svg" width="800" alt="Model on a fake editor: five agents on their own take 276.7 seconds and 10 Play Mode entries, the same requests through dwmt take 94.4 seconds and 1 entry, and the agents fall asleep">
</picture>

Both lanes run on the same clock. Pale blocks are rebuilds, solid ones are test suites. This is a model with delays measured on a live editor. The live numbers are smaller in scope and are listed under [Measurements](#measurements).

## Install

```bash
uv tool install git+https://github.com/youpzdev/dont-waste-my-time
```

`pipx install git+https://github.com/youpzdev/dont-waste-my-time` does the same. For Unity you also need the project open in the editor, the `unity` CLI on `PATH` and the `com.unity.pipeline` package.

## Start

From anywhere inside the project:

```bash
dwmt doctor                      # what is missing and what is slow, changes nothing
dwmt rules --write               # teach your agents: adds a block to AGENTS.md
dwmt draft worker1 PlayerTests   # one suite, or PlayerTests.TakesDamage
dwmt final lead                  # every suite
```

`worker1` and `lead` are names you pick. They show up in the queue, so you can see who is waiting for whom.

`rules --write` touches only its own block, and running it again updates that block. Claude Code reads `CLAUDE.md`, so put a line `@AGENTS.md` there. For any other file `dwmt rules` prints the text.

## Three agents, one run

<picture>
  <source media="(max-width: 600px)" srcset="assets/terminal-narrow.svg">
  <img src="assets/terminal.svg" width="860" alt="Terminal recording: three draft requests wait for the lock, then for a person who is playing, then one test run answers all three; one test fails with expected 12, got 11">
</picture>

Real output of the tool against a fake editor. While one command holds the lock, three agents ask for their suites. One of them becomes the leader, takes all three requests, waits until the person stops playing and runs once. Each agent gets its own suites and its own exit code.

## You are playing, everyone waits

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/playing-dark.svg">
  <img src="assets/playing-light.svg" width="800" alt="Someone in headphones plays in the editor, five agents sit and wait, then press Play once all together">
</picture>

`dwmt` never stops a Play Mode it did not start and never rebuilds under it. The queue waits, however long you take, and goes on by itself when you are done.

## What it does

| When | dwmt |
|---|---|
| several agents ask at once | merges the requests; a suite asked for twice runs once |
| Unity suites of one mode are requested | runs them all in a single Play Mode entry |
| nothing changed since the last run | answers from cache, without the lock or the editor |
| you are playing in the editor | waits, and never stops Play Mode or rebuilds under you |
| sources did not change | skips the Unity rebuild |
| a file changed during the run | runs once more, then exits with `3` and names the file instead of calling it green |
| a domain reload takes 12 s or more | restarts the bloated editor, unless something is unsaved |
| a Unity run got lost | says so 45 s after Play Mode ended instead of waiting for the full limit |
| the process holding the lock died | removes the lock |
| Flutter would eat all the memory | waits for 8 GB free, and allows two heavy runs per machine |

A red result is cached as well, so an agent cannot rerun a failure in a loop hoping for luck. A flaky test gets `--again "reason"`, at most twice on the same inputs.

## How it works

1. **Cache.** Same inputs as last time? The answer comes at once, without the lock or the editor.
2. **Queue.** Whoever takes the lock first becomes the leader and picks up every request waiting with it.
3. **Editor.** Someone is playing? Wait. Bloated and nothing is unsaved? Restart it.
4. **Rebuild.** Skipped when `Assets`, `Packages` and `ProjectSettings` have not changed.
5. **One run.** Exact test names go to `TestRunnerApi`, one Play Mode entry for all suites of a mode.
6. **Answers.** Every caller gets its own suites, failures and exit code.

There is no daemon. Every call hashes the files itself, and whoever takes the lock first runs the queue for everyone.

## Commands

| Command | What it does |
|---|---|
| `dwmt draft <who> Suite [Suite.test ...]` | Run up to three suites or tests |
| `dwmt draft <who> --affected` | pytest: only files whose imports changed, the skipped ones are named. Other stacks: everything |
| `dwmt draft <who> Suite --again "reason"` | Run again past the cache |
| `dwmt final <who>` | Run every suite. Cache is used only if nothing in the project changed since the last `final` |
| `dwmt script <who> -- command` | Rebuild, then run your own command (build, screenshot) under the same lock |
| `dwmt status` | Who holds the lock, what it is doing, who is waiting. Answers at once |
| `dwmt stats [--hours 24]` | Where the time went and what did not have to run |
| `dwmt doctor` | Memory, tools on `PATH`, cost of a domain reload |
| `dwmt rules [--write]` | Rules for coding agents |

All commands take `--root PATH`. `draft`, `final` and `script` take `--wait SECONDS`, 3000 by default. `script` also takes `--limit SECONDS`, 900 by default.

| Exit code | Meaning |
|---|---|
| `0` | everything passed |
| `1` | a test or your script failed |
| `2` | the code did not build, or tests could not be imported |
| `3` | there is no result to trust: no tests found, timeout, broken tool, files kept changing |

`3` is never a pass, and the message says what happened.

## vitest, go test, cargo and everything else

Describe the command in `dwmt.json` in the project root:

```json
{
  "stacks": [
    {"stack": "command", "name": "web", "path": "web",
     "run": ["npx", "vitest", "run", "--reporter=junit", "--outputFile={report}"]},
    {"stack": "command", "name": "core", "path": "core", "run": ["cargo", "test"], "ignore": ["target"]}
  ]
}
```

`dwmt draft worker1 web` now goes through the same queue and cache. With `{report}` in the command `dwmt` reads the JUnit file and shows each failed test. Without it the exit code decides, and you get the end of the output.

The cache key is every file under `path` except `.git`, Python caches and virtual environments, `node_modules` and the folders in `ignore`. List build output there, otherwise a run that changes its own inputs exits with `3`.

## Where the time went

```text
$ dwmt stats
last 24 h: 5 request(s), 2 run(s), merged 2

Waiting: 0.6 min on the clock, 1.8 min summed over requests
  someone is playing          ##############################  0.3 min on the clock, 1.0 summed
  another run holds the lock  ###########################...  0.3 min on the clock, 0.9 summed
  no free slot or memory      ..............................  0.0 min on the clock, 0.0 summed
  editor not ready            ..............................  0.0 min on the clock, 0.0 summed

Where the time went
  rebuild and checks  ##################............     0.5 min
  tests themselves    ####..........................     0.1 min
  launch overhead     ##############################     0.8 min
```

`dwmt stats` splits waiting by cause: someone playing, another run, no free slot or memory, editor not ready. The time you spent playing is never counted as saved.

## Questions

### How do I run Unity tests from several AI agents at once?

One editor cannot run two test sessions at once, so they have to be merged. Every agent calls `dwmt draft <name> <suite>`, one of the calls becomes the leader and runs all the suites in one go.

### "It looks like another Unity instance is running with this project open"

That is what `Unity -batchmode -runTests` says when the editor is open. `dwmt` does not start a second Unity, it runs tests inside the editor you already have open.

### My agent gives up while waiting

The call may wait as long as you keep playing. Let the agent run it in the background or with a long timeout. `dwmt rules` tells it so, and `dwmt status` shows what everybody is waiting for.

### Does it work with git worktrees?

Yes. Each worktree is a separate project with its own queue and cache. The limit of two heavy runs still covers the whole machine.

### Do I need it in CI?

No. A CI job is alone on its machine, call the test runner directly.

### Does it send anything anywhere?

No. `dwmt` makes no network requests. Queue, cache and journal are files in your user folder.

## Settings

Unity, Flutter and pytest projects under the root are found without any config.

<details>
<summary><code>dwmt.json</code> fields</summary>

```json
{
  "stacks": [
    {"stack": "unity", "path": "unity", "content": ["../shared-data"]},
    {"stack": "pytest", "path": "tools", "env": ["API_URL"]}
  ],
  "lock": "other/editor.lock"
}
```

| Field | Meaning |
|---|---|
| `stack` | `unity`, `flutter`, `pytest` or `command` |
| `path` | Folder of that project, relative to the root |
| `limit` | Seconds one run may take, 900 by default |
| `min_free_mb` | Free memory required before a run, 8192 by default for Flutter |
| `env` | Environment variables that affect the tests and belong in the cache key |
| `concurrency` | Flutter only, otherwise picked from cores and memory |
| `tests` | Unity only: tests folder, `Assets/Tests` by default |
| `content` | Unity only: extra folders outside `Assets` that the tests read |
| `name`, `run`, `ignore` | `command` only: suite name, command as a list, folders left out of the cache key |
| `lock` | Top level: a lock file shared with your other scripts. Without it, `other/editor.lock` for Unity if `other/` exists, else a private one |

`tools/check.json` is read as well, if there is no `dwmt.json`.

</details>

<details>
<summary>Environment variables</summary>

| Variable | Meaning |
|---|---|
| `DWMT_HOME` | Where queue, cache and journal live |
| `DWMT_LANG` | `en` or `ru`, otherwise the system language |
| `DWMT_DEBUG` | `1` prints the traceback of an unexpected error |
| `DWMT_UNITY_CLI` | Command used instead of `unity` |
| `DWMT_UNITY_LOG` | Path to `Editor.log` |

</details>

## Measurements

<details>
<summary>Fake editor: 276.7 s and 10 Play Mode entries against 94.4 s and 1</summary>

Windows, 26.12.2026. Delays taken from a live editor: CLI call 1.0 s, rebuild 11.7 s, launch 5.5 s, suite 14.7 s. Five workers ask for two suites each, five different suites in total.

| Model, fake editor | without the tool | dwmt |
|---|---|---|
| time | 276.7 s | 94.4 s |
| Play Mode entries | 10 | 1 |
| rebuilds | 5 | 1 |
| all five requests again | not measured | 1.4 s, 0 entries |

"Without the tool" is a model: workers go one after another, each rebuilds, and each suite pays the launch cost. Your agents may overlap differently.

</details>

<details>
<summary>Live Unity: 3 Play Mode entries against 1, launch overhead 25.1 s against 6 to 11 s</summary>

26.12.2026, Windows 11, Unity 6000.1.17f1, unity CLI 1.0.0-beta.13, one project, 3 PlayMode suites, 29 tests, domain reload on Play Mode entry on (1.8 to 2.0 s). Compared with an older runner script: two runs of it (one lost two suites of three), two `dwmt` runs with tests and one repeat from cache. Other agents changed code between runs, so compare the overhead, not test time. One or two samples each, not statistics.

| Live, 1-2 samples | older script | dwmt |
|---|---|---|
| Play Mode entries | 3 | 1 |
| launch overhead (total minus tests) | 25.1 s | 11.2 s and 6.3 s |
| rebuild and checks | 22.9 s and 7.0 s | 3.7 s and 2.2 s |
| one unity CLI call | 0.9 to 2.8 s | 0.9 to 2.6 s |
| starting tests | 2.4 to 2.9 s per suite | 5.5 s and 2.4 s for all |
| repeat on the same inputs | not measured | 0.4 s |

The 22.9 s includes an 11.7 s rebuild and a second round because the old script did not accept the `completed` answer. Skipping the rebuild was not measured live, only covered by a test.

</details>

## Limitations

- Checked on a live editor on Windows only. Linux and macOS run the test suite with a fake editor in CI; their `Editor.log` paths are not verified.
- Unity runs rely on `PipelineTestRunner`, an internal class of `com.unity.pipeline`. A package update can break that.
- Unity and Flutter have no test selection. Any change under `Assets`, `Packages` or `ProjectSettings` drops the cache of all Unity suites.
- Play Mode is checked right before a bloated editor is restarted, but the check and the close are two CLI calls. Press Play in the second or so between them and the editor still closes.
- A failed Unity test is printed when the run ends, not the moment it fails.
- For Flutter the cache sees `pubspec`, `test/`, `assets/`, local packages and whatever the suite imports. A file read from elsewhere is invisible to it.
- The cache cannot see a dependency outside the project or a variable that is not in `env`. pytest also tracks `PYTHON*`, `PYTEST*` and installed packages. For the rest use `--again`.
- Tests that write files into the project on every run never get a green answer. Write them elsewhere, or for `command` add the folder to `ignore`.
- `--affected` does not notice a test that reads a changed `.py` file as data.
- Restarting a bloated editor and Flutter `--concurrency` were not tried against the real tools.

## Related tools

- [unity-cli-loop](https://github.com/hatayama/unity-cli-loop) lets an agent drive the editor. While one operation runs, another gets a "Unity is busy" answer and has to try again. `dwmt` only runs tests, but it queues and merges them.
- [pytest-testmon](https://github.com/tarpas/pytest-testmon) picks affected Python tests far more precisely than `--affected`, which only looks at imports.

## Development

```bash
pip install -e ".[dev]"
python -m pytest
```

[MIT](LICENSE), youpzdev.
