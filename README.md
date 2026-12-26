<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/hero-dark.svg">
  <img src="assets/hero-light.svg" width="800" alt="dwmt, don't waste my time: five agent lanes merge into one test run line with a single Play Mode entry">
</picture>

# dwmt: don't waste my time

[![tests](https://github.com/youpzdev/dont-waste-my-time/actions/workflows/tests.yml/badge.svg)](https://github.com/youpzdev/dont-waste-my-time/actions/workflows/tests.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-informational)](LICENSE)

[Русская версия](README.ru.md)

You have several AI coding agents working in one Unity project, and they fight over one editor. Each of them rebuilds, enters Play Mode and waits on its own, sometimes while you are in the middle of playing.

`dwmt` is one queue for those runs. Requests that arrive together run together, unchanged code is answered from cache, and a Play Mode that `dwmt` did not start is left alone. It is a Python 3.11+ command line tool with no dependencies. Unity comes first; Flutter and pytest work too.

## What you get back

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/bench-dark.svg">
  <img src="assets/bench-light.svg" width="800" alt="Model on a fake editor: five agents on their own take 276.7 seconds and 10 Play Mode entries, the same requests through dwmt take 94.4 seconds and 1 entry">
</picture>

These numbers come from a **model on a fake editor with measured delays**, not from a live Unity. Five workers ask for two suites each, five different suites in total. "On their own" means they take turns, each rebuilds and runs its two suites, and every suite pays the launch cost. Delays and conditions are in [Measurements](#measurements).

## Install

```bash
pipx install git+https://github.com/youpzdev/dont-waste-my-time
```

or

```bash
uv tool install git+https://github.com/youpzdev/dont-waste-my-time
```

For Unity you also need the editor open on the project, the `unity` CLI on `PATH` and the `com.unity.pipeline` package.

## One minute start

From anywhere inside the project:

```bash
dwmt doctor                      # what is missing and what is slow, changes nothing
dwmt draft worker1 PlayerTests   # your own suite, or PlayerTests.TakesDamage
dwmt final lead                  # every suite
dwmt stats                       # where the time went
```

`worker1` and `lead` are names you pick. They show up in the queue, so you can tell who is waiting for whom. No config file is needed: `dwmt` looks for Unity, Flutter and pytest projects under the root.

## Three agents, one run

<picture>
  <source media="(max-width: 600px)" srcset="assets/merge-narrow.gif">
  <img src="assets/merge.gif" width="860" alt="Terminal recording: a script holds the lock, three draft requests queue up, the leader waits while someone is playing, then one test run answers all three; one test fails with expected 12, got 11">
</picture>

This is real output of the tool against a fake editor. While a `dwmt script` command holds the lock, three agents ask for their suites. One of them becomes the leader, takes all three requests, waits until the person stops playing, and runs once. Each agent gets only its own suite and its own exit code. The test durations in the output (1.0 s) are what the fake editor reports, not real test time.

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/flow-dark.svg">
  <img src="assets/flow-light.svg" width="800" alt="Request path: cache check, shared queue with one leader, wait for the editor, rebuild only if needed, one Play Mode entry, separate answers">
</picture>

There is no daemon. Every call hashes the files itself, and whoever takes the lock first runs the queue for everyone.

## Features

### Merged requests

Requests that arrive while the lock is busy go into the next run. A suite asked for twice runs once. All Unity suites of one mode go into a single Play Mode entry.

```bash
dwmt draft worker1 PlayerTests &
dwmt draft worker2 InventoryTests &
```

### Cache by inputs

If the files a suite depends on did not change, the previous result comes back without taking the lock or touching the editor.

<picture>
  <source media="(max-width: 600px)" srcset="assets/cache-narrow.gif">
  <img src="assets/cache.gif" width="828" alt="Terminal recording: the same draft request is answered from cache in 0.2 seconds">
</picture>

A red result is cached too, so agents do not rerun a failure in a loop. For a flaky test there is `--again "reason"`, at most two times on the same inputs:

```bash
dwmt draft worker1 PlayerTests --again "timing assert, failed once on a loaded machine"
```

### Your game is left alone

If the editor is in a Play Mode that `dwmt` did not start, it waits and does not stop it, rebuild under it or press anything.

```
waiting: Play Mode was not started by dwmt (someone is playing?), waiting and not touching it; 2982 s of 3000 left
```

### Rebuild only when something changed

If nothing under `Assets`, `Packages` and `ProjectSettings` changed since the last rebuild, there is no rebuild:

```
sources unchanged since the last rebuild, not recompiling
```

### Only what a change touched (pytest)

`--affected` follows Python imports and names what it skipped. When it cannot be sure (a data file or `conftest.py` changed, a file was deleted, a dynamic import), it runs everything and says why. For Unity and Flutter it always runs everything.

```bash
dwmt draft worker1 --affected
```

`final` runs every suite. It reuses a cached result only if that result came from an earlier `final` and nothing in the project changed since.

### Your own command under the same lock

Builds, screenshots or an editor script, after a rebuild, with nobody else in the editor:

```bash
dwmt script lead -- bash shot.sh
```

### It knows when the editor is sick

- A domain reload of 12 s or more gets the editor restarted, unless there are unsaved changes.
- A run that left Play Mode 45 s ago without a result is reported as lost instead of hanging for 900 s.
- A lock left by a dead process is removed.
- At most two heavy runs at a time on the machine, counted across `dwmt` calls only.

### Where the time went

<img src="assets/stats.gif" width="1078" alt="Terminal recording of dwmt stats: waiting time split by cause, time spent on rebuilds, tests and launches, and work that did not have to run">

`dwmt stats` splits waiting by cause (someone playing, another run, no free slot or memory, editor not ready), on the clock and summed over requests. Time when you were playing is never counted as saved.

<details>
<summary>The same output as text</summary>

```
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

Not run, so not waited for: 0.0 min
  time someone was playing is never counted as saved
     0.0 min  1 suite result(s) from cache
     0.0 min  0 duplicate suite request(s) merged into one run
     0.0 min  0 rebuild(s) skipped, sources unchanged (priced at your average rebuild)
          2 extra test launch(es) avoided by grouping suites (not priced)

suites requested 4, answered from cache 1
green 4, red 1, not built 0, failed runs 0
```

</details>

### Check the machine

`dwmt doctor` changes nothing. On a live project (the lines with local paths are left out):

```
ok   Python 3.14.4
ok   9214 MB of memory free
ok   last Unity domain reload 2.0 s
slow <project>: every Play Mode entry reloads the domain (Project Settings, Editor, Enter Play Mode Settings); turning it off saves about 2.0 s per entry if your code resets its statics
```

Messages come in English or Russian, chosen by `DWMT_LANG` or the system locale.

## Commands

| Command | What it does |
|---|---|
| `dwmt draft <who> Suite [Suite.test ...]` | Run up to three suites or tests |
| `dwmt draft <who> --affected` | pytest: files whose imports changed. Unity, Flutter: everything |
| `dwmt draft <who> Suite --again "reason"` | Run again past the cache; a red result at most twice on the same inputs |
| `dwmt final <who>` | Run every suite |
| `dwmt script <who> -- command` | Rebuild, then run your command under the lock. `--limit` seconds, default 900 |
| `dwmt stats [--hours 24]` | Waiting, time spent, work skipped |
| `dwmt doctor` | Check memory, tools on PATH, domain reload cost |
| `--root PATH` | Project root, found from the current folder by default |
| `--wait SECONDS` | How long to stay in the queue, default 3000 |

Exit codes: `0` green, `1` a test failed or your script failed, `2` the build failed, `3` there is no result to trust: infrastructure, timeout, bad arguments, a filter that matched no tests, or files that kept changing during the run.

## Settings

Optional `dwmt.json` in the root (`tools/check.json` is read as well):

```json
{
  "stacks": [
    {"stack": "unity", "path": "unity", "content": ["Assets/Data"]},
    {"stack": "pytest", "path": "tools"}
  ],
  "lock": "other/editor.lock"
}
```

| Field | Meaning |
|---|---|
| `stack` | `unity`, `flutter` or `pytest` |
| `path` | Folder of that project, relative to the root |
| `limit` | Seconds one run may take, default 900 |
| `min_free_mb` | Free memory required before a run; Flutter defaults to 8192 |
| `concurrency` | Flutter only, otherwise picked from cores and memory |
| `content` | Unity only: folders whose non-C# files matter only to suites that mention an `Assets/` path |
| `tests` | Unity only: tests folder, default `Assets/Tests` |
| `env` | Extra environment variables that are part of the cache key, for example `["API_URL"]` |
| `lock` | Top level: lock file shared with your other scripts. Without it, `other/editor.lock` for Unity if `other/` exists, else a private one |

| Variable | Meaning |
|---|---|
| `DWMT_HOME` | Where queue, cache and journal live |
| `DWMT_LANG` | `en` or `ru` |
| `DWMT_UNITY_CLI` | Command used instead of `unity` |
| `DWMT_UNITY_LOG` | Path to `Editor.log` |

## Tell your agents

Paste this into `AGENTS.md` or whatever instructions file your agent reads:

```markdown
## Tests

Run tests only through `dwmt`. Do not start Play Mode or the test runner yourself,
and do not open a second Unity on this project.

- Worker: `dwmt draft <your name> <YourTests>` (up to three suites or tests). Only your own suites.
- Lead: `dwmt final lead` once, after all workers are done and their changes are merged.
- Editor script or screenshot: `dwmt script <your name> -- <command>`.
- The call may wait a long time: someone is playing or another run holds the lock.
  Run it in the background or with a long timeout. Do not kill it and do not start another one.
- Do not repeat a red run without changing the code. For a flaky test use `--again "reason"`.
```

`draft` is for the loop while an agent works on its own feature. `final` is for the moment before you accept or commit the merged result.

## Measurements

### Fake editor

Windows, 26.12.2026. Delays taken from a live editor: CLI call 1.0 s, rebuild 11.7 s, launch 5.5 s, suite 14.7 s. Five workers, two suites each.

| Model, fake editor | without the tool | dwmt |
|---|---|---|
| time | 276.7 s | 94.4 s |
| Play Mode entries | 10 | 1 |
| rebuilds | 5 | 1 |
| all five requests again | not measured | 1.4 s, 0 entries |

"Without the tool" is a model: workers go one after another and each suite pays the launch cost. Your agents may overlap differently.

### Live Unity

26.12.2026, Windows 11, Unity 6000.1.17f1, unity CLI 1.0.0-beta.13, one project, 3 PlayMode suites, 29 tests, domain reload on Play Mode entry on (1.8 to 2.0 s). Compared with an older runner script: two runs of it (one lost two suites of three), two `dwmt` runs with tests and one repeat from cache. Other agents changed code between runs, so compare the overhead, not test time (in the second old run 15 tests failed in SetUp and finished early). **One or two samples each, not statistics.**

| Live, 1-2 samples | older script | dwmt |
|---|---|---|
| Play Mode entries | 3 | 1 |
| launch overhead (total minus tests) | 25.1 s | 11.2 s and 6.3 s |
| rebuild and checks | 22.9 s and 7.0 s | 3.7 s and 2.2 s |
| one unity CLI call | 0.9 to 2.8 s | 0.9 to 2.6 s |
| starting tests | 2.4 to 2.9 s per suite | 5.5 s and 2.4 s for all |
| repeat on the same inputs | not measured | 0.4 s |

The 22.9 s includes an 11.7 s rebuild and a second round because the old script did not accept the `completed` answer. Skipping the rebuild was not measured live, only covered by a test.

## Limitations

- Checked on a live editor on Windows only. Linux and macOS have tests with the fake editor in CI; their `Editor.log` paths are not verified.
- Unity needs `com.unity.pipeline`, and runs rely on its internal `PipelineTestRunner` class. A package update can break that.
- Test order inside Unity is up to the Test Framework.
- A failed test is printed when the run ends, not the moment it fails.
- No test selection for Unity: `--affected` runs everything there.
- The cache sees files inside the project, installed Python packages, `PYTHON*`, `PYTEST*` and the variables in `env`. A dependency outside the project is invisible to it: use `--again`.
- By default, changing any non-C# asset drops the Unity cache. `content` narrows that, but then loading by name from `Resources` is not seen.
- The limit of two heavy runs covers `dwmt` calls only.
- Restarting a bloated editor and Flutter `--concurrency` were not tried against the real tools.

## Related tools

- [unity-cli-loop (uloop)](https://github.com/hatayama/unity-cli-loop) is how an agent drives the editor. It runs one operation per editor, and while one is running another gets a "Unity is busy" answer asking to run it again later. `dwmt` is about test runs: it queues and merges them.
- [pytest-testmon](https://github.com/tarpas/pytest-testmon) selects affected tests, for Python. `dwmt draft --affected` is a much coarser import-based version of that idea; its main job is the shared queue.

## Development

```bash
pip install -e ".[dev]"
python -m pytest
```

## License

[MIT](LICENSE), youpzdev.
