"""Abstract base class that every RepoSentinel agent must implement."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Optional, Type

from pydantic import BaseModel

from reposentinel.schemas.core import AgentContext, AgentOutput


class BaseAgent(ABC):
    """Plug-and-play agent interface — implement all four members."""

    _state_store: Optional[Any] = None

    def set_state_store(self, state_store: Any) -> None:
        self._state_store = state_store

    @property
    @abstractmethod
    def name(self) -> str:
        """Unique agent identifier (snake_case)."""

    @abstractmethod
    async def validate_input(self, context: AgentContext) -> bool:
        """Return True if *context* contains everything this agent needs."""

    @abstractmethod
    async def execute(self, context: AgentContext) -> AgentOutput:
        """Run the agent's core logic and return a standardised output."""

    @abstractmethod
    def get_schema(self) -> Type[BaseModel]:
        """Return the Pydantic model that describes this agent's *data* field."""
