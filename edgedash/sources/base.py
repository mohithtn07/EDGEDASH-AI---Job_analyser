"""
edgedash/sources/base.py

Defines the Source protocol, the global registry, and the @register decorator.
Adding a new source: create a class, decorate it with @register, done.
The Fetcher never needs to change.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Dict, List, Type

from edgedash.config import Config

# ---------------------------------------------------------------------------
# Registry: maps source name -> Source class
# ---------------------------------------------------------------------------

SOURCES: Dict[str, Type["Source"]] = {}


def register(cls: Type["Source"]) -> Type["Source"]:
    """Decorator: add the class to the SOURCES registry under cls.name."""
    SOURCES[cls.name] = cls
    return cls


# ---------------------------------------------------------------------------
# Base class
# ---------------------------------------------------------------------------


class Source(ABC):
    """
    Every source must implement fetch() and declare a class-level name.
    fetch() returns normalised dicts per steering rule 10:
      source, external_id, title, company, location, url,
      description, posted_at, raw
    Missing values must be None — not "", not "N/A".
    """

    name: str  # class-level, used as the registry key

    @abstractmethod
    def fetch(self, config: Config) -> List[dict]:
        ...
