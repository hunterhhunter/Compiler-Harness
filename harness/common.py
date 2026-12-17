"""Tool result types shared across the three stages."""

from dataclasses import dataclass, field


@dataclass
class Result:
    status: str
    data: dict
    diagnostics: list = field(default_factory=list)


class ToolError(Exception):
    def __init__(self, status, message, **fields):
        super().__init__(message)
        self.status = status
        self.data = fields
