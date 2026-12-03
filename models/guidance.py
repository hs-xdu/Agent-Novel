"""Transient guidance contracts; never serialized into project snapshots."""
from dataclasses import dataclass, field

@dataclass(frozen=True)
class Selection:
    kind: str = 'overview'
    key: str = ''
    number: int = 1
    volume: int = 1

@dataclass(frozen=True)
class RuntimeContext:
    status: str = 'idle'
    key: str = ''
    operation: str = ''

@dataclass(frozen=True)
class EditorContext:
    text: str | None = None
    outline: str | None = None

@dataclass(frozen=True)
class StatusSnapshot:
    version: str
    selection: Selection
    label: str
    content: str
    review: str
    memory: str
    task: str
    modified: bool = False
    incomplete: bool = False
    facts: dict = field(default_factory=dict)
    warnings: tuple[str, ...] = ()

@dataclass(frozen=True)
class ActionDecision:
    id: str
    label: str
    enabled: bool = True
    reason: str = ''
    target: str = ''

@dataclass(frozen=True)
class GuidanceResult:
    snapshot: StatusSnapshot
    primary: ActionDecision
    reason: str
    actions: tuple[ActionDecision, ...]
