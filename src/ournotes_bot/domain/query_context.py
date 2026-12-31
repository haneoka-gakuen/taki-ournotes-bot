# L3: Immutable ACK-bound query evidence/context value; no runtime or writer.
from __future__ import annotations
from dataclasses import dataclass


@dataclass(frozen=True)
class ReadOnlyContext:
    text: str
    origin: str = 'direct'
    evidence: tuple = ()
