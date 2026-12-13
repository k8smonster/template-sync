"""One error type for every failure that is reported to the person reading the job log."""


class SyncError(Exception):
    """A failure with a message meant for the job log.

    Messages may contain text from git or the server. They are redacted
    and escaped by ``log`` before they are printed, never put a secret in one on purpose.
    """


class ApiError(SyncError):
    """The Gitea API answered with an error status."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
