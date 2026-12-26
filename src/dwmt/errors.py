import os
import traceback

from dwmt.messages import t


class Infra(Exception):
    pass


class Expired(Exception):
    pass


class BuildFailed(Exception):
    def __init__(self, errors):
        super().__init__("\n".join(errors))
        self.errors = errors


def describe_crash(error):
    path = getattr(error, "filename", None)
    if not path:
        frame = traceback.extract_tb(error.__traceback__)[-1]
        path = f"{frame.filename}:{frame.lineno}"
    text = t("crashed", kind=type(error).__name__, error=error, path=path)
    if os.environ.get("DWMT_DEBUG") == "1":
        text += "\n" + "".join(traceback.format_exception(error))

    return text
