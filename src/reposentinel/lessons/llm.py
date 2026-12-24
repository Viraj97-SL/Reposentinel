"""Model client for lessons: typed answers, a hard token limit and a deadline."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any, Protocol, TypeVar

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from pydantic import BaseModel, ValidationError

from reposentinel.config.settings import Settings
from reposentinel.lessons.models import LessonStoppedError
from reposentinel.schemas.core import LLMUsage
from reposentinel.services.lesson_calls import ModelCall
from reposentinel.services.llm_factory import (
    THINKING_HEADROOM_TOKENS,
    build_chat_llm,
    extract_usage,
)
from reposentinel.utils.llm_output import is_truncated, parse_json_object, response_text
from reposentinel.utils.logging import get_logger

log = get_logger(__name__)

T = TypeVar("T", bound=BaseModel)

_ATTEMPTS = 2
# Rough size of a prompt before the provider counts it.
_CHARS_PER_TOKEN = 4


class RunLimitError(LessonStoppedError):
    """The run used up its tokens or its time."""


class LessonLLM(Protocol):
    """What every lesson step depends on; tests pass a fake."""

    async def ask(self, system: str, user: str, schema: type[T], max_output_tokens: int) -> T:
        """Return the model's answer as *schema*, or raise ``LessonStoppedError``."""
        ...


class BudgetedLLM:
    """``LessonLLM`` that refuses a call it cannot afford (NFR-1, NFR-5)."""

    def __init__(
        self,
        settings: Settings,
        token_limit: int,
        deadline: float,
        clock: Callable[[], float] = time.monotonic,
        build: Callable[..., Any] = build_chat_llm,
        record: Callable[[ModelCall], None] = lambda call: None,
    ) -> None:
        self._settings = settings
        self._limit = token_limit
        self._deadline = deadline
        self._clock = clock
        self._build = build
        self.usage = LLMUsage()
        # Receives every request that was sent, whatever came of it (SPEC-005, FR-8).
        self.record = record
        # What the run is doing, stored with each call.
        self.step = "starting"

    async def ask(self, system: str, user: str, schema: type[T], max_output_tokens: int) -> T:
        # JSON mode only promises valid JSON, so the model has to be told the field names.
        system = f"{system}\n\nJSON schema of the answer:\n{json.dumps(schema.model_json_schema())}"
        prompt: list[BaseMessage] = [SystemMessage(content=system), HumanMessage(content=user)]
        model = self._build(self._settings, max_output_tokens=max_output_tokens, json_mode=True)
        problem = ""
        for attempt in range(1, _ATTEMPTS + 1):
            self._check_limits(len(system) + len(user), max_output_tokens)
            call = ModelCall(
                step=self.step,
                prompt=system,
                input="\n\n".join(str(message.content) for message in prompt[1:]),
                model=self._settings.model_name,
            )
            response = await self._send(model, prompt, call)
            usage = extract_usage(response, self._settings.model_name)
            self.usage = self.usage + usage
            answer, problem = _parsed(response, schema)
            text = response_text(response)
            self.record(replace(call, answer=text, failure=problem or None, usage=usage))
            if answer is not None:
                return answer
            log.warning("lesson_llm.bad_answer", schema=schema.__name__, attempt=attempt)
            prompt = [*prompt[:2], HumanMessage(content=f"Your last answer failed: {problem}")]
        raise LessonStoppedError(
            f"no usable {schema.__name__} after {_ATTEMPTS} attempts: {problem}"
        )

    async def _send(self, model: Any, prompt: list[BaseMessage], call: ModelCall) -> Any:
        try:
            return await model.ainvoke(prompt)
        except asyncio.CancelledError:
            self.record(replace(call, failure="the run stopped before the answer came"))
            raise
        except Exception as exc:
            self.record(replace(call, failure=f"{type(exc).__name__}: {exc}"))
            raise LessonStoppedError(f"model call failed: {exc}") from exc

    def _check_limits(self, prompt_chars: int, max_output_tokens: int) -> None:
        if self._clock() >= self._deadline:
            raise RunLimitError("the run reached its time limit")
        expected = prompt_chars // _CHARS_PER_TOKEN + max_output_tokens
        expected += THINKING_HEADROOM_TOKENS
        if self.usage.total_tokens + expected > self._limit:
            raise RunLimitError(
                f"the next model call could pass the {self._limit:,} token limit "
                f"({self.usage.total_tokens:,} used)"
            )


def _parsed(response: Any, schema: type[T]) -> tuple[T | None, str]:
    """The answer, or None and what is wrong with it."""
    if is_truncated(response):
        return None, "the answer was cut off"
    try:
        return schema.model_validate(parse_json_object(response_text(response))), ""
    except ValidationError as exc:
        return None, _describe(exc)
    except ValueError as exc:
        return None, str(exc)
    except RecursionError:
        return None, "the answer is nested too deeply"


def _describe(exc: ValidationError) -> str:
    """Field names and messages only, never the rejected (untrusted) values."""
    return "; ".join(
        f"{'.'.join(str(part) for part in err['loc'])}: {err['msg']}" for err in exc.errors()[:5]
    )
