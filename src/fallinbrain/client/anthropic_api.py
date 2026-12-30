"""Haiku through the official Anthropic SDK, with structured output. Imported lazily so the
``anthropic`` package stays an optional extra."""

import anthropic
from pydantic import BaseModel, Field

from fallinbrain.client.candidates import Candidate, candidates_from
from fallinbrain.client.distill import DistillError

MAX_OUTPUT_TOKENS = 8000


class _Memory(BaseModel):
    kind: str = Field(description="decision, solution, preference, howto or fact")
    title: str
    body: str
    tags: list[str]


class _Result(BaseModel):
    memories: list[_Memory]


def distill(model: str, system: str, conversation: str) -> list[Candidate]:
    client = anthropic.Anthropic()
    try:
        response = client.messages.parse(
            model=model,
            max_tokens=MAX_OUTPUT_TOKENS,
            system=system,
            messages=[
                {"role": "user", "content": f"<conversation>\n{conversation}\n</conversation>"}
            ],
            output_format=_Result,
        )
    except anthropic.APIConnectionError as error:
        raise DistillError("Anthropic API unreachable") from error
    except anthropic.APIStatusError as error:
        raise DistillError(f"Anthropic API error {error.status_code}") from error
    if response.stop_reason != "end_turn" or response.parsed_output is None:
        raise DistillError(f"no usable output ({response.stop_reason})")
    return candidates_from([memory.model_dump() for memory in response.parsed_output.memories])
