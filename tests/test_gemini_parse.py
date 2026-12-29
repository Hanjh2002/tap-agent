"""Tests for GeminiProvider's translation layer, with fake responses (no API key, no network).

Two directions are covered:
- parsing (Gemini response -> AssistantMessage), via `_parse_response`:
  thought_signature extraction, finish_reason handling, and tool call ids;
- building (tap messages -> Gemini contents), via `_messages_to_contents`:
  tool call ids are sent back in FunctionCall and FunctionResponse.

Fake responses are SimpleNamespace objects shaped like the SDK types; `_wrap`
nests a list of parts into the response structure `_parse_response` reads.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from google.genai import errors

from tap.messages import (
    AssistantMessage,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)
from tap.providers import gemini
from tap.providers.gemini import GeminiProvider, GeminiProviderError


def _wrap(parts, finish_reason="STOP"):
    """Build the nested response structure expected by _parse_response.

    _parse_response reads response.candidates[0].content.parts, so the parts
    list must be wrapped in three layers:
    parts -> content -> candidate -> response.
    """
    content = SimpleNamespace(parts=parts)
    candidate = SimpleNamespace(content=content, finish_reason=finish_reason)
    return SimpleNamespace(candidates=[candidate])


# ============================================================================
# TEST: _parse_response extracts thought_signature from the CORRECT part.
#
# Context (verified through a real API call): when GEMINI is thinking and
# calling tool at the same time, the response contains two parts:
#     [0] thought part       -> DO NOT contains signature
#     [1] function_call part -> DOES contains signature

# _parse_response must read the signature from part [1] and attach it to
# the ToolCall.
#
# This test does NOT make a network call. It creates a fake response and passes
# it directly to _parse_response.
# The goal is to lock in this invariant: if a future refactor reads the
# signature from the wrong part or drops it, this test must fail.
# ============================================================================

def test_parse_extracts_signature_from_function_call_part():
    # ---------- Arrange ----------
    # _parse_response accesses these attributes on EVERY part via getattr:
    # part.text / part.thought / part.function_call / part.thought_signature
    # The fake part must define all four attributes, including None values, so
    # that the test accurately represents the real response structure.
    
    signature = b"\x00\xff\xfe-opaque-signature"
    # Arbitrary bytes, intentionally non-UTF-8 to match the real response.

    # Part [0]: thought part — reasoning text, thought=True, NO signature.
    thought_part = SimpleNamespace(
        text="I need to read the file first...",
        thought=True,
        function_call=None,
        thought_signature=None,
    )

    # Part [1]: function_call part — CONTAINS the signature.
    function_call = SimpleNamespace(name="read", args={"path": "README.md"})
    function_call_part = SimpleNamespace(
        text=None,
        thought=False,
        function_call=function_call,
        thought_signature=signature,
        # The signature is stored HERE, matching the real API response.
    )

    fake_response = _wrap([thought_part, function_call_part])

    # _parse_response does not use self._client; it only parses the response.
    # A fake API key is therefore sufficient because the constructor only
    # stores the key and does not make a network call.
    provider = GeminiProvider(api_key="fake-key", model="gemini-2.5-flash")

    # ---------- Act ----------
    result = provider._parse_response(fake_response)

    # ---------- Assert ----------
    assert isinstance(result, AssistantMessage)

    # The thought part is stored in .thinking and must not become a tool call.
    assert result.thinking == "I need to read the file first..."

    # Exactly one tool call must be created from the function_call part.
    assert len(result.tool_calls) == 1

    call = result.tool_calls[0]
    assert call.name == "read"
    assert call.arguments == {"path": "README.md"}

    # Core invariant: the signature must be exactly the bytes provided by the
    # function_call part. Reading the wrong part would produce None and fail.
    assert call.thought_signature == signature

    assert result.stop_reason == "tool_use"


# ============================================================================
# TEST: GEMINI parse for finish_reason
#
# Context: Gemini can end a response with a finish_reason other than "STOP".
# A common example is "MAX_TOKENS", which means the model was cut off before
# completing normally.
#
# In this case, the parser must treat the response as an abnormal termination
# and return an AssistantMessage with stop_reason="error" instead of
# "end_turn". The description goes in .error; .text keeps only what the model
# said (nothing here: the fixture has a thought part only).
#
# This test does NOT make a real API call. It creates a fake response with a
# thought-only part and finish_reason="MAX_TOKENS", then passes it directly to
# _parse_response to validate the parser behavior.
#
# The goal is to lock in this invariant: any finish_reason other than "STOP"
# must be treated as an error, so the agent does not continue as if the turn
# ended successfully.
# ============================================================================

def test_gemini_finish_reason_is_not_end_turn():
    thinking_part = SimpleNamespace(
        text="I need to read the file first...",
        thought=True,
        function_call=None,
        thought_signature=None,
    )
    fake_response = _wrap([thinking_part], 
                          finish_reason="MAX_TOKENS")
    provider = GeminiProvider(api_key="fake-key", model="gemini-2.5-flash")
    result = provider._parse_response(fake_response)
    assert result.stop_reason == "error"
    assert result.error == "[Gemini ran out of tokens and stopped the response.]"
    assert result.text == ""


def test_gemini_finish_reason_is_government_policy():
    thinking_part = SimpleNamespace(
        text="I need to read the file first...",
        thought=True,
        function_call=None,
        thought_signature=None,
    )
    fake_response = _wrap([thinking_part], 
                          finish_reason="SAFETY")
    provider = GeminiProvider(api_key="fake-key", model="gemini-2.5-flash")
    result = provider._parse_response(fake_response)
    assert result.stop_reason == "error"
    assert result.error == "[Gemini blocked the response due to safety policy.]"
    assert result.text == ""


# ============================================================================
# TEST: unknown finish_reason falls back safely.
#
# Gemini may introduce new finish reasons in the future that this client does not
# recognize yet. When that happens, we must not guess at a human-friendly label
# or silently misclassify the result.
#
# The parser should still mark the response as an error, but .error should fall
# back to the raw finish_reason value instead of inventing a description.
# ============================================================================

def test_gemini_unknown_finish_reason_falls_back_to_raw_value():
    thinking_part = SimpleNamespace(
        text="I need to read the file first...",
        thought=True,
        function_call=None,
        thought_signature=None,
    )
    fake_response = _wrap([thinking_part], finish_reason="NEW_REASON")
    provider = GeminiProvider(api_key="fake-key", model="gemini-2.5-flash")

    result = provider._parse_response(fake_response)

    assert result.stop_reason == "error"
    assert result.error == "Gemini finished with finish_reason=NEW_REASON"
    assert result.text == ""

# ============================================================================
# TEST: tool call ids are unique across the transcript and make the round trip.
#
# Context (bug #1): ids used to be built as f"call_{i}_{name}", where i is the
# part index inside ONE response. Every response restarts i at 0, so the same
# id ("call_0_read") appears in many assistant messages of one transcript, and
# code that treats ids as identities pairs results with the wrong call.
#
# Rule under test:
# - parsing: use the id Gemini sends (fc.id) when it is truthy; otherwise
#   generate a fresh unique id. "" counts as missing, like None.
# - building: send the id back in both FunctionCall and FunctionResponse, so
#   Gemini can pair each response with its call by id, not only by order.
#
# Generated ids are random, so the tests check properties (non-empty, distinct,
# preserved) rather than exact values.
# ============================================================================

def _fc_part(name: str, call_id: str | None):
    """A response part holding one function_call, shaped like the real SDK part.

    `call_id` is the id Gemini sends (the input), not the id tap ends up with.
    """
    function_call = SimpleNamespace(
        name=name,
        args={"path": "CHANGELOG.md"},
        id=call_id,
    )

    return SimpleNamespace(
        text=None,
        thought=False,
        function_call=function_call,
        thought_signature=None,
    )


def test_tool_call_id_is_unique_across_parses():
    """The same response parsed twice (two turns calling `read` at the same part
    index) gives two different ids. The old scheme gave "call_0_read" both times."""
    provider = GeminiProvider(api_key="fake-key", model="gemini-3.5-flash-lite")

    function_call_part = _fc_part(name="read", call_id=None)
    response = _wrap([function_call_part])

    first_parse = provider._parse_response(response)
    second_parse = provider._parse_response(response)

    assert first_parse.tool_calls[0].id
    assert second_parse.tool_calls[0].id
    assert second_parse.tool_calls[0].id != first_parse.tool_calls[0].id


def test_tool_call_id_from_gemini_is_kept():
    """An id sent by Gemini is used as is; tap generates one only when it is missing."""
    provider = GeminiProvider(api_key="fake-key", model="gemini-3.5-flash-lite")

    function_call_part = _fc_part(name="read", call_id="gemini-abc-123")
    response = _wrap([function_call_part])

    result = provider._parse_response(response)

    assert result.tool_calls[0].id == "gemini-abc-123"


def test_tool_call_id_empty_string_is_replaced():
    """An empty id counts as missing: two calls with id "" get distinct, non-empty ids.

    Regression guard: this already passes with the old scheme, because the two
    parts sit at indexes 0 and 1 ("call_0_read", "call_1_read"). It fails if the
    fix keeps "" (for example by checking only `is not None`).
    """
    provider = GeminiProvider(api_key="fake-key", model="gemini-3.5-flash-lite")

    function_call_part_1 = _fc_part(name="read", call_id="")
    function_call_part_2 = _fc_part(name="read", call_id="")
    response = _wrap([function_call_part_1, function_call_part_2])

    result = provider._parse_response(response)
    ids = [tc.id for tc in result.tool_calls]

    assert ids[0] != ids[1]
    assert all(ids)


def test_tool_call_id_is_sent_in_function_call_and_response():
    """When the request is built, the call id appears in both FunctionCall and
    FunctionResponse.

    Each message becomes one Content, in order: [user, model, user]. The assistant
    has no text, so its function_call is parts[0].
    """
    provider = GeminiProvider(api_key="fake-key", model="gemini-3.5-flash-lite")

    messages = [
        UserMessage(content="read README"),
        AssistantMessage(
            tool_calls=(ToolCall(id="x-12", name="read", arguments={"path": "README.md"}),),
            stop_reason="tool_use",
        ),
        ToolResultMessage(tool_call_id="x-12", name="read", content="ok", ok=True),
    ]

    contents = provider._messages_to_contents(messages)

    assert contents[1].parts[0].function_call.id == "x-12"
    assert contents[2].parts[0].function_response.id == "x-12"


# ============================================================================
# TEST: error descriptions live in .error, never in .text.
#
# Invariant: .text holds only what the model said, because the Agent may show
# it as the model's words. A description written by tap (no candidates, a
# known finish_reason, or the raw fallback) goes in .error. What the model
# produced before it stopped (text cut off by MAX_TOKENS) stays in .text.
# ============================================================================

def test_gemini_max_tokens_keeps_partial_text():
    text_part = SimpleNamespace(
        text="This is the first part",
        thought=False,
        function_call=None,
        thought_signature=None,
    )

    provider = GeminiProvider(api_key="fake-key", model="gemini-2.5-flash")
    result = provider._parse_response(_wrap([text_part], finish_reason="MAX_TOKENS"))

    assert result.stop_reason == "error"
    assert result.text == "This is the first part"
    assert result.error == "[Gemini ran out of tokens and stopped the response.]"


def test_gemini_no_candidates_sets_error_not_text():
    provider = GeminiProvider(api_key="fake-key", model="gemini-2.5-flash")
    result = provider._parse_response(SimpleNamespace(candidates=[]))

    assert result.stop_reason == "error"
    assert result.text == ""
    assert "no candidates" in result.error


@pytest.mark.parametrize("reason", [
    "MALFORMED_FUNCTION_CALL",
    "UNEXPECTED_TOOL_CALL",
    "TOO_MANY_TOOL_CALLS",
])
def test_gemini_describes_tool_call_finish_reason(reason):
    thinking_part = SimpleNamespace(
        text="...thinking...",
        thought=True,
        function_call=None,
        thought_signature=None,
    )
    provider = GeminiProvider(api_key="fake-key", model="gemini-2.5-flash")
    result = provider._parse_response(_wrap([thinking_part], finish_reason=reason))

    assert result.error != f"Gemini finished with finish_reason={reason}"
    assert result.error.startswith("[Gemini")
