"""Tests for ToolCall.thought_signature.

Gemini 2.5+ attaches an opaque thought_signature to each function call and
requires it to be sent back unchanged on the next turn. These tests check that
the field is stored as given and survives the JSON round trip of the session file.
"""

from __future__ import annotations

from tap.messages import ToolCall


def test_tool_call_default_signature_is_none() -> None:
    """The signature is optional: providers other than Gemini never set it."""
    call = ToolCall(id="c1", name="read", arguments={"path": "x"})
    assert call.thought_signature is None


def test_tool_call_stores_signature() -> None:
    """The signature is raw bytes and is stored exactly as given."""
    sig = b"\x01\x02\x03opaque-signature-bytes"
    call = ToolCall(
        id="c1",
        name="read",
        arguments={"path": "x"},
        thought_signature=sig,
    )
    assert call.thought_signature == sig


def test_tool_call_is_still_frozen_with_new_field() -> None:
    """Adding the field did not make ToolCall mutable: it is still frozen."""
    import pytest
    from pydantic import ValidationError

    call = ToolCall(id="c1", name="read", arguments={})
    with pytest.raises(ValidationError):
        call.thought_signature = b"changed"

# ---------- Regression: non-UTF-8 signature bytes must survive JSON ----------
#
# Original v4 bug: Gemini 2.5-flash returns the signature as opaque binary
# (protobuf), so any byte value can appear (often \x00, \xff, ...). By default,
# pydantic writes bytes to JSON by decoding them as UTF-8, so the first turn with
# a tool call raised PydanticSerializationError. ToolCall now base64-encodes the
# signature for JSON and decodes it on load.
#
# The test above uses b"\x01\x02\x03opaque-signature-bytes", which happens to be
# valid UTF-8, so it could not catch the bug. These tests use bytes that are
# definitely NOT valid UTF-8.


def test_tool_call_signature_with_non_utf8_bytes_survives_json_roundtrip() -> None:
    """Reproduces the production bug: a signature with non-UTF-8 bytes can be
    written to JSON and read back unchanged."""
    import json

    # \xff and \xfe never occur in valid UTF-8; \x80 cannot start a character.
    sig = b"\x00\x01\xff\xfe\x80binary-payload"
    call = ToolCall(
        id="c1", name="read", arguments={"path": "x"}, thought_signature=sig
    )

    # 1. model_dump_json must not raise.
    line = call.model_dump_json()

    # 2. After the JSON round trip, the signature equals the original.
    restored = ToolCall.model_validate(json.loads(line))
    assert restored.thought_signature == sig
    assert isinstance(restored.thought_signature, bytes)


def test_assistant_message_with_tool_call_signature_roundtrips_through_jsonl(
    tmp_path,
) -> None:
    """End to end: append an AssistantMessage whose tool call has a signature,
    load the session, and get the same signature back.

    This is the exact path that crashed in production: agent.chat calls
    session.append(assistant) right after the provider returns, and that
    message holds a ToolCall with signature bytes.
    """
    from tap.messages import AssistantMessage
    from tap.storage import SessionStore

    sig = b"\xff\xfe\x00\x01protobuf-opaque"
    msg = AssistantMessage(
        tool_calls=(
            ToolCall(
                id="c1",
                name="read",
                arguments={"path": "harness.py"},
                thought_signature=sig,
            ),
        ),
        stop_reason="tool_use",
    )

    store = SessionStore(session_dir=tmp_path)
    session = store.new_session()
    session.append(msg)  # must not crash

    loaded = store.load(session.id)
    assert len(loaded) == 1
    assert loaded[0].tool_calls[0].thought_signature == sig
