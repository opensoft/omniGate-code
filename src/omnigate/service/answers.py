"""Every answer to somebody outside, and what an unsuccessful one says about its effect."""


class Answer(Exception):
    """An unsuccessful answer. It is raised, so that nothing after it happens."""

    status = 500
    kind = None
    why = None      # for the service's own records, never for the one who asked

    def __init__(self, reason, **more):
        super().__init__(reason)
        self.body = {"class": self.kind, "reason": reason, **more}


class Refuse(Answer):
    """The request was understood and refused. The same request gets the same answer."""

    status, kind = 422, "refused"


class Unusable(Refuse):
    """The request itself is at fault, whatever it asks for. Nobody has to read the reason for that."""

    def __init__(self, reason, **more):
        super().__init__(reason, malformed=True, **more)


class Forbid(Refuse):
    status = 403


class Conflict(Refuse):
    status = 409


class Again(Answer):
    """Nothing happened. The same request may be sent again."""

    status, kind = 503, "no effect, send again"


class Unknown(Answer):
    """Whether something happened is not known. The status of the job will show it."""

    status, kind = 500, "unknown effect"
