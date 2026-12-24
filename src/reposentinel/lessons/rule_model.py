"""Model calls about rules, within a hard token limit for each lesson (SPEC-006, NFR-2).

``BudgetedLLM`` reserves room for long thinking, more than this whole limit. Here the
output cap includes the thinking, so a call can never pass what is left.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any, TypeVar

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ValidationError

from reposentinel.config.settings import Settings
from reposentinel.lessons.models import LessonStoppedError
from reposentinel.schemas.core import LLMUsage
from reposentinel.services.llm_factory import build_chat_llm, extract_usage
from reposentinel.utils.llm_output import is_truncated, parse_json_object, response_text

RULE_TOKEN_LIMIT = 20_000
# Rather over- than underestimated, also for text that is not Latin.
_BYTES_PER_TOKEN = 3
_MIN_OUTPUT_TOKENS = 1_000

T = TypeVar("T", bound=BaseModel)


class RuleModel:
    """``LessonLLM`` with one try for each question: a later run asks again."""

    def __init__(
        self, settings: Settings, tokens_left: int, build: Callable[..., Any] = build_chat_llm
    ) -> None:
        self._settings = settings
        self._left = tokens_left
        self._build = build
        self.usage = LLMUsage()

    async def ask(self, system: str, user: str, schema: type[T], max_output_tokens: int) -> T:
        system = f"{system}\n\nJSON schema of the answer:\n{json.dumps(schema.model_json_schema())}"
        prompt_tokens = len(f"{system}{user}".encode()) // _BYTES_PER_TOKEN
        room = self._left - self.usage.total_tokens - prompt_tokens
        output = min(max_output_tokens, room)
        if output < _MIN_OUTPUT_TOKENS:
            raise LessonStoppedError("the token limit for this lesson's rules is used up")
        model = self._build(
            self._settings, max_output_tokens=output, json_mode=True, thinking_tokens=0
        )
        try:
            response = await model.ainvoke(
                [SystemMessage(content=system), HumanMessage(content=user)]
            )
        except asyncio.CancelledError:
            # The answer may still be billed, so the most it can cost is counted.
            self.usage = self.usage + LLMUsage(total_tokens=prompt_tokens + output)
            raise
        except Exception as exc:
            raise LessonStoppedError(f"model call failed: {exc}") from exc
        self.usage = self.usage + extract_usage(response, self._settings.model_name)
        if is_truncated(response):
            raise LessonStoppedError("the answer was cut off")
        try:
            return schema.model_validate(parse_json_object(response_text(response)))
        except ValidationError as exc:
            # Field names only: the values come from an untrusted text.
            fields = ", ".join(".".join(map(str, e["loc"])) for e in exc.errors()[:5])
            raise LessonStoppedError(f"unusable {schema.__name__}: {fields}") from None
        except ValueError as exc:
            raise LessonStoppedError(f"unusable {schema.__name__}: {exc}") from exc
