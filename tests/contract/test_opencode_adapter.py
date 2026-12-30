import json
from pathlib import Path

import pytest

from badgerloop.execution import opencode
from badgerloop.execution.process import RawRun

FIXTURE = (
    Path(__file__).parents[1] / "fixtures" / "opencode" / "1.19.6" / "fragmented.jsonl"
)
MODEL = "anthropic/test-opus"


def normalize(stdout=None, *, exit_code=0, reason="exited", version="1.19.6"):
    raw = RawRun(
        exit_code,
        FIXTURE.read_bytes() if stdout is None else stdout,
        b"provider diagnostics\n",
        250,
        reason,
    )
    return opencode.normalize_opencode(MODEL, raw, cli_version=version)


def test_rl_17_01_completed_text_fragments_are_assembled_in_event_order():
    result = normalize()
    assert result.response.verdict == "APPROVED"
    assert result.response.decisions == []
    assert result.response.new == []
    assert result.session_id == "ses_review"
    assert result.message_id == "msg_final"
    assert result.final_text == '{"verdict":"APPROVED","decisions":[],"new":[]}'
    assert result.raw.stdout == FIXTURE.read_bytes()
    assert result.usage.input_total == 14
    assert result.usage.output_total == 7
    assert result.usage.cache_read == 3
    assert result.usage.cache_write == 1
    assert result.usage.reasoning_subset == 2


def test_rl_17_02_tool_json_cannot_supply_the_final_verdict():
    stdout = (FIXTURE.parent / "tool-then-review.jsonl").read_bytes()
    result = normalize(stdout)
    assert result.response.verdict == "CHANGES_REQUIRED"
    assert result.response.new[0].evidence == "Valid email is rejected"
    assert result.message_id == "msg_final"
    assert result.usage.input_total == 40
    assert result.usage.output_total == 14
    assert result.raw.stdout == stdout


def events():
    return [json.loads(line) for line in FIXTURE.read_bytes().splitlines()]


def stream(items):
    return b"".join(json.dumps(item).encode() + b"\n" for item in items)


@pytest.mark.parametrize(
    "ending", ["error", "missing", "length", "truncated", "timeout", "nonzero"]
)
def test_rl_17_03_partial_or_interrupted_stream_is_rejected(ending):
    items = events()
    exit_code, reason = 0, "exited"
    if ending == "error":
        stdout = stream(
            items[:2]
            + [
                {
                    "type": "error",
                    "sessionID": "ses_review",
                    "error": {"name": "failure"},
                }
            ]
        )
    elif ending == "missing":
        stdout = stream(items[:-1])
    elif ending == "length":
        items[-1]["part"]["reason"] = "length"
        stdout = stream(items)
    elif ending == "truncated":
        stdout = stream(items[:-1]) + b'{"type":"step_finish"'
    else:
        stdout = stream(items)
        if ending == "timeout":
            reason = "timeout"
        else:
            exit_code = 1
    with pytest.raises(opencode.OpenCodeError) as error:
        normalize(stdout, exit_code=exit_code, reason=reason)
    assert error.value.raw.stdout == stdout


@pytest.mark.parametrize(
    "variant",
    [
        "session",
        "part-session",
        "message",
        "version",
        "two-stops",
        "two-json",
        "duplicate-part",
    ],
)
def test_rl_17_04_unrelated_session_unknown_version_or_ambiguity_is_rejected(variant):
    items = events()
    version = "1.19.6"
    if variant == "session":
        items[1]["sessionID"] = "ses_other"
    elif variant == "part-session":
        items[1]["part"]["sessionID"] = "ses_other"
    elif variant == "message":
        items[1]["part"]["messageID"] = "msg_other"
    elif variant == "version":
        version = "1.19.7"
    elif variant == "two-stops":
        items += events()
    elif variant == "two-json":
        items[2]["part"]["text"] += '{"verdict":"APPROVED","decisions":[],"new":[]}'
    else:
        items.insert(2, items[1])
    with pytest.raises(opencode.OpenCodeError):
        normalize(stream(items), version=version)


def test_rl_34_03_replayed_steps_are_excluded_from_failed_session_usage():
    from hashlib import sha256

    raw = RawRun(0, FIXTURE.read_bytes(), b"", 250, "exited")
    previous = [
        sha256(event["part"]["id"].encode()).hexdigest()
        for event in events()
        if event["type"] == "step_finish"
    ]
    usage = opencode.observed_usage(raw, prior_parts=previous)
    assert not usage.complete
    assert usage.input_total is None
    assert usage.output_total is None
