from pathlib import Path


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

    def hashes(self, suites):
        raise NotImplementedError

    def build(self, waiter):
        pass

    def run(self, jobs, waiter):
        raise NotImplementedError
