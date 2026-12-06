from __future__ import annotations


class UpdateError(Exception):
    """An update step failed. `code` is a stable machine-readable id the UI translates;
    `message` is an English explanation for logs."""

    def __init__(self, code: str, message: str = "", **extra):
        super().__init__(message or code)
        self.code = code
        self.message = message or code
        self.extra = extra

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, **self.extra}
