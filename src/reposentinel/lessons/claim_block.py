"""Carry claim tests in the description of a pull request (SPEC-005, FR-13; ADR-0007).

The runner's ``claim_tests.py`` reads the block again and trusts nothing in it.
"""

from __future__ import annotations

import base64
import hashlib
import json
import zlib
from collections.abc import Mapping, Sequence

from reposentinel.lessons.claim_mutations import Mutation, is_assert
from reposentinel.utils.redact import redact

# The runner has the same limits; a test checks that they agree.
MAX_BLOCK = 24_000
MAX_JSON = 100_000
# GitHub refuses a description of more than 65,536 characters, and that would lose the lesson.
MAX_BODY = 60_000
_MARK = "reposentinel:claim-tests:1"


def encode_block(
    path: str,
    content: str,
    stop_by: int,
    tests: Mapping[int, tuple[str, str, Sequence[Mutation]]],
) -> str | None:
    """A hidden comment with the tests, or None if it would be too large.

    *tests* holds, by number, the code, the proof line and the mutations. *content* is the exact
    notebook that they belong to. *stop_by* is the Unix time at which the runner has to stop.
    """
    document = {
        "path": path,
        "sha256": hashlib.sha256(content.encode()).hexdigest(),
        "stop_by": stop_by,
        "tests": [
            {
                "id": number,
                "code": code,
                # One of several things that an assert checks is enough to make it fail.
                "any": is_assert(line),
                "mutations": [[edit.model_dump() for edit in one.edits] for one in broken],
            }
            for number, (code, line, broken) in tests.items()
        ],
    }
    raw = json.dumps(document).encode()
    text = base64.b64encode(zlib.compress(raw, 9)).decode()
    # The description is redacted when it is sent, which must not damage the block.
    if len(raw) > MAX_JSON or len(text) > MAX_BLOCK or redact(text) != text:
        return None
    return f"<!-- {_MARK} {text} -->"
