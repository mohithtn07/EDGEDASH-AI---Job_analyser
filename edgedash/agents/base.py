"""
edgedash/agents/base.py

Defines the Agent protocol and AgentResult dataclass.
Every sub-agent in this project must implement this interface.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from edgedash.config import Config


@dataclass
class AgentResult:
    agent: str
    status: str          # "ok" | "failed"
    records_touched: int
    notes: str = ""


class Agent(Protocol):
    """Every agent exposes a name and a run method. Nothing more."""

    name: str

    def run(self, config: Config) -> AgentResult:
        ...
