import hashlib
from pathlib import Path

from dwmt.files import walk


def case(name, status, message="", seconds=0.0):
    return {"name": name, "status": status, "message": message.strip()[:900], "seconds": seconds}


class Stack:
    name = ""
    tool = ""
    limit = 900
    min_free_mb = 0
    skipped_build = False

    def __init__(self, path, options):
        self.path = path
        self.options = options
        self.limit = options.get("limit", self.limit)
        self.min_free_mb = options.get("min_free_mb", self.min_free_mb)
        self.root = path
        self.exclude = ()
        self.env = []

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

    def forget(self):
        pass

    def build(self, waiter):
        pass

    def stamp(self):
        total = hashlib.sha256()
        for path in sorted(walk(self.path)):
            if path.suffix not in (".pyc", ".log") and path.name != "editor.lock":
                info = path.stat()
                total.update(f"{path.relative_to(self.path).as_posix()}|{info.st_size}|{info.st_mtime_ns}\n".encode())

        return total.hexdigest()

    def run(self, jobs, waiter):
        raise NotImplementedError
