from __future__ import annotations


class WorkLogError(Exception):
    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(message)


class WorkLogIntegrityError(WorkLogError):
    pass


class IncidentConfirmationRequired(WorkLogError):
    pass
