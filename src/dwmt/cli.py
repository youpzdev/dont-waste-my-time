import argparse
import sys
from pathlib import Path

from dwmt import __version__, doctor, rules, stats, status
from dwmt.errors import BuildFailed, Expired, Infra, describe_crash
from dwmt.messages import t
from dwmt.output import outlive_reader, screen
from dwmt.project import Project, find_root
from dwmt.queue import script, submit


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(3, f"{self.prog}: {message}\n")


def parse(argv):
    command = []
    if "--" in argv:
        command = argv[argv.index("--") + 1:]
        argv = argv[:argv.index("--")]
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--root", help=t("help_root"))
    common.add_argument("--wait", type=int, default=3000, help=t("help_wait"))
    parser = Parser(prog="dwmt", description=t("description"), epilog=t("help_limits"))
    parser.add_argument("--version", action="version", version=f"dwmt {__version__}")
    kinds = parser.add_subparsers(dest="kind", required=True)
    draft = kinds.add_parser("draft", parents=[common], help=t("help_draft"), epilog=t("help_limits"))
    draft.add_argument("who", help=t("help_who"))
    draft.add_argument("filters", nargs="*")
    draft.add_argument("--again", help=t("help_again"))
    draft.add_argument("--affected", action="store_true", help=t("help_affected"))
    final = kinds.add_parser("final", parents=[common], help=t("help_final"))
    final.add_argument("who", help=t("help_who"))
    run = kinds.add_parser("script", parents=[common], help=t("help_script"))
    run.add_argument("who", help=t("help_who"))
    run.add_argument("--limit", type=int, default=900)
    report = kinds.add_parser("stats", parents=[common], help=t("help_stats"))
    report.add_argument("--hours", type=float, default=24)
    kinds.add_parser("doctor", parents=[common], help=t("help_doctor"))
    kinds.add_parser("status", parents=[common], help=t("help_status"))
    guide = kinds.add_parser("rules", parents=[common], help=t("help_rules"))
    guide.add_argument("--write", action="store_true", help=t("help_write"))
    options = parser.parse_args(argv)
    options.command = command

    return options


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
    sys.stderr.reconfigure(encoding="utf-8")
    sys.stdout, sys.stderr = outlive_reader(sys.stdout), outlive_reader(sys.stderr)
    options = parse(sys.argv[1:] if argv is None else argv)
    try:
        project = Project(Path(options.root).resolve() if options.root else find_root(Path.cwd()))
        if options.kind == "status":
            return status.report(project)
        if options.kind == "rules":
            return rules.report(project, options.write)
        if options.kind == "stats":
            return stats.report(project, options.hours)
        if options.kind == "doctor":
            return doctor.check(project)
        if options.kind == "script":
            return script(project, options.who, options.command, options.wait, options.limit)
        kind = "affected" if getattr(options, "affected", False) else options.kind
        return submit(project, kind, options.who, options.filters if kind == "draft" else [],
                      getattr(options, "again", None), options.wait)
    except KeyboardInterrupt:
        screen.say(f"dwmt: {t('interrupted')}")
        return 130
    except (Infra, Expired) as error:
        screen.say(f"dwmt: {error}")
        return 3
    except BuildFailed as error:
        screen.say("\n".join([t("build_failed", count=len(error.errors)), *error.errors]))
        return 2
    except Exception as error:
        screen.say(f"dwmt: {describe_crash(error)}")
        return 3
