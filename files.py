"""File acquisition errors shared by HTTP and historical browser capture."""


class IncompleteFile(ValueError):
    def __init__(self, message, details=None):
        super().__init__(message)
        self.details = details or {}
