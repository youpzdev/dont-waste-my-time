import json
import re
import time
from collections import Counter

from dwmt.blocked import CAUSES, seconds
from dwmt.files import append_lines, read_lines
from dwmt.messages import t

WIDTH = 30
REASONS = 8


def journal(project, **entry):
    append_lines(project.journal, [json.dumps(dict(entry, time=time.time()), ensure_ascii=False)])


def summary(entries):
    batches = list({entry["batch"]: entry for entry in entries}.values())
    spent = {"stats_editor": sum(entry.get("build", 0) for entry in batches),
             "stats_tests": sum(entry.get("tests", 0) for entry in batches),
             "stats_overhead": sum(max(0, entry.get("run", 0) - entry.get("tests", 0)) for entry in batches)}
    rebuilds = sum(entry.get("builds", 0) for entry in batches)
    skipped = sum(entry.get("skipped_builds", 0) for entry in batches)
    rebuild_time = sum(entry.get("build", 0) for entry in batches if entry.get("builds", 0))
    saved = {"cache": sum(entry.get("saved_cache", 0) for entry in entries),
             "shared": sum(entry.get("saved_shared", 0) for entry in entries),
             "kept": sum(entry.get("run", 0) for entry in batches if entry.get("kept")),
             "builds": skipped * rebuild_time / rebuilds if rebuilds else 0}
    counts = {"requests": len(entries), "merged": len(entries) - len(batches),
              "runs": sum(bool(entry.get("run") or entry.get("build")) for entry in batches), "jobs": sum(entry.get("jobs", 0) for entry in entries),
              "cached": sum(entry.get("cached", 0) for entry in entries),
              "shared": sum(entry.get("shared", 0) for entry in entries), "builds": skipped,
              "kept": sum(bool(entry.get("kept")) for entry in batches),
              "repeated": sum(bool(entry.get("repeated")) for entry in batches),
              "entries": sum(entry.get("grouped", 0) for entry in batches)}

    return spent, saved, counts


def reasons(entries, code):
    found = [(re.sub(r"\b[0-9a-f]{32}\b|\d+", "N", entry["trouble"].strip())[:100], entry["trouble"].strip())
             for entry in entries if entry["code"] == code and entry.get("trouble")]
    samples = dict(found)

    return [(count, " ".join(samples[kind].split())[:160]) for kind, count in Counter(kind for kind, text in found).most_common(REASONS)]


def bar(value, top):
    filled = round(WIDTH * value / top) if top else 0

    return "#" * filled + "." * (WIDTH - filled)


def report(project, hours):
    entries = [entry for entry in read_lines(project.journal) if isinstance(entry, dict) and "time" in entry]
    entries = [entry for entry in entries if entry["time"] >= time.time() - hours * 3600]
    spent, saved, counts = summary(entries)
    print(t("stats_head", hours=f"{hours:g}", requests=counts["requests"], runs=counts["runs"],
            merged=counts["merged"]))
    waited = {cause: [span for entry in entries for span in entry.get("waits", {}).get(cause, [])] for cause in CAUSES}
    workers = {cause: sum(end - start for start, end in spans) for cause, spans in waited.items()}
    print()
    print(t("stats_waited", clock=f"{seconds([span for spans in waited.values() for span in spans]) / 60:.1f}",
            total=f"{sum(workers.values()) / 60:.1f}"))
    names = {cause: t(f"cause_{cause}") for cause in CAUSES}
    width = max(len(name) for name in names.values())
    for cause in CAUSES:
        print(f"  {names[cause]:<{width}}  {bar(workers[cause], max(workers.values()))}  "
              + t("stats_clock", clock=f"{seconds(waited[cause]) / 60:.1f}", total=f"{workers[cause] / 60:.1f}"))
    print()
    print(t("stats_spent"))
    names = {key: t(key) for key in spent}
    width = max(len(name) for name in names.values())
    top = max(spent.values())
    for key, value in spent.items():
        print(f"  {names[key]:<{width}}  {bar(value, top)}  {value / 60:6.1f} {t('minutes')}")
    print()
    print(t("stats_saved", minutes=f"{sum(saved.values()) / 60:.1f}"))
    print(f"  {t('stats_no_play')}")
    for key, amount, count in (("stats_cache", saved["cache"], counts["cached"]),
                               ("stats_shared", saved["shared"], counts["shared"]),
                               ("stats_kept", saved["kept"], counts["kept"]),
                               ("stats_builds", saved["builds"], counts["builds"])):
        print(f"  {amount / 60:6.1f} {t('minutes')}  {t(key, count=count)}")
    print(f"          {t('stats_entries', count=counts['entries'])}")
    print(f"          {t('stats_repeated', count=counts['repeated'])}")
    print()
    by_code = {code: sum(entry["code"] == code for entry in entries) for code in range(4)}
    print(t("stats_requested", jobs=counts["jobs"], cached=counts["cached"]))
    print(t("stats_codes", green=by_code[0], red=by_code[1], broken=by_code[2], infra=by_code[3]))
    for code, title in ((3, "stats_why_infra"), (2, "stats_why_broken")):
        found = reasons(entries, code)
        if found:
            print()
            print(t(title))
            for count, text in found:
                print(f"  {count:>4}  {text}")

    return 0
