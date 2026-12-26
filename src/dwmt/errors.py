class Infra(Exception):
    pass


class Expired(Exception):
    pass


class BuildFailed(Exception):
    def __init__(self, errors):
        super().__init__("\n".join(errors))
        self.errors = errors
