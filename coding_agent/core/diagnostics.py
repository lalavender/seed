"""Resource diagnostics types."""

from typing import Literal, TypedDict


class ResourceCollision(TypedDict, total=False):
    resourceType: Literal["extension", "skill", "prompt", "theme"]
    name: str
    winnerPath: str
    loserPath: str
    winnerSource: str
    loserSource: str


class ResourceDiagnostic(TypedDict, total=False):
    type: Literal["warning", "error", "collision"]
    message: str
    path: str | None
    collision: ResourceCollision
