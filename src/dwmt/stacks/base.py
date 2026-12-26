import os
from pathlib import Path

from dwmt.files import changed, stamp, walk


def case(name, status, message="", seconds=0.0):
    return {"name": name, "status": status, "message": message.strip()[:900], "seconds": seconds}


class Stack:
    name = ""
    tool = ""
    limit = 900
    min_free_mb = 0
    skipped_build = False
    compiled = ""

    def __init__(self, path, options):
        self.path = path
        self.options = options
        self.limit = options.get("limit", self.limit)
        self.min_free_mb = options.get("min_free_mb", self.min_free_mb)
        self.root = path
        self.exclude = ()
        self.env = []

    def label(self):
        return self.name

    def suites(self):
        raise NotImplementedError

    def resolve(self, text):
        for suite in self.suites():
            stem = Path(suite).name.split(".")[0]
            for alias in (suite, stem, stem.removesuffix("_test")):
                if text == alias:
                    return suite, ""
                if text.startswith(alias + "."):
                    return suite, text[len(alias) + 1:]

        return None

    def manifests(self, suites):
        raise NotImplementedError

    def variables(self):
        return self.env

    def watched(self):
        return {f"<env {name}>": os.environ.get(name) for name in self.variables()}

    def forget(self):
        pass

    def build(self, waiter):
        pass

    def seal(self):
        return None

    def confirm(self):
        pass

    def disturbed(self, before, after):
        return changed(before, after)

    def selects(self, suite, part, name):
        return part in name

    def doubt(self, suite, names, before, after, readers):
        return names

    def stamp(self):
        return stamp(self.path, (path for path in walk(self.path)
                                 if path.suffix not in (".pyc", ".log") and path.name != "editor.lock"))

    def run(self, jobs, waiter):
        raise NotImplementedError
