from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class QueueStateDTO:
    pending: int
    oldest_seconds: float
