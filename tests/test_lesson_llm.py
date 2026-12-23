"""BudgetedLLM: typed answers and hard limits."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from reposentinel.config.settings import Settings
from reposentinel.lessons.llm import BudgetedLLM, RunLimitError
from reposentinel.lessons.models import LessonStoppedError


class Answer(BaseModel):
    value: int


def reply(text: str, tokens: int = 100, reason: str = "STOP") -> SimpleNamespace:
    return SimpleNamespace(
        content=text,
        usage_metadata={"input_tokens": tokens, "output_tokens": 0, "total_tokens": tokens},
        response_metadata={"finish_reason": reason},
    )


class FakeModel:
    def __init__(self, *replies: object) -> None:
        self.replies = list(replies)
        self.prompts: list[object] = []

    async def ainvoke(self, prompt: object) -> object:
        self.prompts.append(prompt)
        item = self.replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def client(model: FakeModel, limit: int = 50_000, now: float = 0.0) -> BudgetedLLM:
    return BudgetedLLM(
        Settings(_env_file=None),
        token_limit=limit,
        deadline=100.0,
        clock=lambda: now,
        build=lambda *a, **k: model,
    )


async def test_returns_typed_answer_and_counts_usage():
    llm = client(FakeModel(reply('{"value": 3}')))
    assert (await llm.ask("s", "u", Answer, 50)).value == 3
    assert llm.usage.total_tokens == 100


async def test_retries_once_with_the_problem_then_succeeds():
    model = FakeModel(reply('{"value": "secret-text"}'), reply('{"value": 1}'))
    assert (await client(model).ask("s", "u", Answer, 50)).value == 1
    follow_up = model.prompts[1][-1].content
    assert "value" in follow_up and "secret-text" not in follow_up


@pytest.mark.parametrize("bad", [reply("not json"), reply('{"value": 1}', reason="MAX_TOKENS")])
async def test_stops_after_two_bad_answers(bad):
    """NFR-3: no silent fallback."""
    with pytest.raises(LessonStoppedError, match="after 2 attempts"):
        await client(FakeModel(bad, bad)).ask("s", "u", Answer, 50)


async def test_model_error_keeps_the_real_cause():
    """AC-16."""
    with pytest.raises(LessonStoppedError, match="quota exceeded"):
        await client(FakeModel(RuntimeError("quota exceeded"))).ask("s", "u", Answer, 50)


async def test_token_limit_blocks_the_next_call():
    """AC-17: the call is not made."""
    model = FakeModel(reply('{"value": 1}', tokens=5_000), reply('{"value": 2}'))
    llm = client(model, limit=20_000)
    await llm.ask("s", "u", Answer, 50)
    with pytest.raises(RunLimitError):
        await llm.ask("s", "u", Answer, 200)
    assert len(model.prompts) == 1


async def test_deadline_blocks_the_next_call():
    """AC-18."""
    model = FakeModel(reply('{"value": 1}'))
    with pytest.raises(RunLimitError, match="time limit"):
        await client(model, now=100.0).ask("s", "u", Answer, 50)
    assert not model.prompts


async def test_prompt_names_every_field_of_the_answer():
    """JSON mode does not tell the model the field names; the first live run would have failed."""
    model = FakeModel(reply('{"value": 1}'))
    await client(model).ask("rules", "u", Answer, 50)
    system = model.prompts[0][0].content
    assert system.startswith("rules") and '"value"' in system and '"integer"' in system


async def test_broken_json_is_explained_to_the_model():
    """Live run 6 stopped after two broken answers, and was only told 'no JSON object'."""
    model = FakeModel(reply('{"value": 1 2}'), reply('{"value": 2}'))
    assert (await client(model).ask("s", "u", Answer, 100)).value == 2
    assert "char 12" in str(model.prompts[1])


async def test_a_line_break_inside_a_string_is_accepted():
    """Seen live: Gemini writes code with real line breaks into its JSON strings."""

    class Code(BaseModel):
        source: str

    model = FakeModel(reply('{"source": "a = 1\n\tb = 2"}'))
    assert (await client(model).ask("s", "u", Code, 100)).source == "a = 1\n\tb = 2"
