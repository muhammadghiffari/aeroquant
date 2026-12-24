"""Model answers from a file, so a replay needs no key and always says the same."""

from __future__ import annotations

import json
import re
from pathlib import Path

from pydantic import BaseModel


class ScriptedGateway:
    """
    The file maps each role to its answer. "$FIRST" in an answer becomes the ID of the first
    candidate that the program offered, as a real model would copy it from the question.
    """

    def __init__(self, path: Path) -> None:
        self._answers = json.loads(Path(path).read_text(encoding="utf-8"))

    def generate(
        self, *, role: str, policy: str, messages: list, response_model: type[BaseModel], correlation_id: str
    ) -> tuple[BaseModel, str]:
        if role not in self._answers:
            raise RuntimeError(f"the script has no answer for {role}")
        answer = json.dumps(self._answers[role])
        offered = re.search(r"xsp-ic-[0-9a-f]{16}", json.dumps(messages))
        if offered:
            answer = answer.replace("$FIRST", offered.group())
        return response_model.model_validate_json(answer), "scripted"
