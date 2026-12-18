import json

import pytest

from redaction_gateway.protocol import (
    Clip,
    DoneOut,
    ErrorOut,
    Pairing,
    ProtocolViolation,
    UtteranceOut,
    tag_counts,
)


def utterance(text="Hello.", clip=(0, 1000), index=0):
    return json.dumps(
        {
            "type": "utterance",
            "utterance": {
                "utterance_uuid": f"u{index}",
                "text": text,
                "start_ms": 0,
                "duration_ms": 1000,
                "speaker": 1,
                "language": "en",
            },
            "redacted_audio": None if clip is None else {"start_ms": clip[0], "duration_ms": clip[1]},
        }
    )


def done(trailing=None):
    return json.dumps(
        {
            "type": "done",
            "duration_ms": 2000,
            "trailing_redacted_audio": None if trailing is None else {"start_ms": 1000, "duration_ms": trailing},
        }
    )


def test_utterance_is_emitted_only_when_its_audio_has_arrived():
    p = Pairing()
    assert p.text(utterance()) == []
    (event,) = p.binary(b"mp3")
    assert isinstance(event, UtteranceOut)
    assert event.audio == b"mp3" and event.clip == Clip(0, 1000)


def test_utterance_without_audio_window_needs_no_binary_frame():
    p = Pairing()
    (event,) = p.text(utterance(clip=None))
    assert event.audio is None and event.clip is None
    with pytest.raises(ProtocolViolation):
        p.binary(b"stray")


def test_done_with_trailing_audio_waits_for_the_binary_frame():
    p = Pairing()
    assert p.text(done(trailing=500)) == []
    assert not p.finished
    (event,) = p.binary(b"tail")
    assert isinstance(event, DoneOut) and event.audio == b"tail"
    assert p.finished


def test_done_without_trailing_audio_finishes_at_once():
    p = Pairing()
    (event,) = p.text(done())
    assert isinstance(event, DoneOut) and p.finished


@pytest.mark.parametrize(
    "steps",
    [
        [("b", b"orphan")],  # binary with nothing announced
        [("t", utterance()), ("t", utterance(index=1))],  # next JSON while audio is owed
        [("t", utterance()), ("b", b"")],  # empty binary frame
        [("t", done()), ("t", utterance())],  # anything after done
        [("t", "not json")],
        [("t", "[1, 2]")],
        [("t", json.dumps({"type": "mystery"}))],
        [("t", json.dumps({"type": "utterance", "utterance": {"text": 5}}))],
    ],
)
def test_pairing_violations_raise(steps):
    p = Pairing()
    with pytest.raises(ProtocolViolation):
        for kind, payload in steps:
            p.text(payload) if kind == "t" else p.binary(payload)


def test_tag_with_content_is_a_violation_not_a_pass_through():
    p = Pairing()
    with pytest.raises(ProtocolViolation):
        p.text(utterance("my id is <pii:ssn>123-45-6789</pii:ssn>"))
    with pytest.raises(ProtocolViolation):
        Pairing().text(utterance("<phi>asthma</phi>"))


def test_booleans_are_not_integers():
    bad = json.loads(utterance())
    bad["utterance"]["start_ms"] = True
    with pytest.raises(ProtocolViolation):
        Pairing().text(json.dumps(bad))


def test_error_message_is_reported_not_raised():
    (event,) = Pairing().text(json.dumps({"type": "error", "error": "boom"}))
    assert event == ErrorOut("boom")


def test_tag_counts_by_category():
    text = "I am <pii:name></pii:name>, my SSN is <pii:ssn></pii:ssn>, <pii:name></pii:name> again, <phi></phi>."
    assert tag_counts(text) == {"name": 2, "phi": 1, "ssn": 1}
    assert tag_counts("nothing here") == {}


@pytest.mark.parametrize(
    "text",
    [
        "ssn <pii:ssn>123-45-6789",  # unclosed
        "ssn <pii:ssn>123-45-6789</pii:name>",  # mismatched close
        "ssn <PII:ssn>123-45-6789</PII:ssn>",  # upper case
        "ill <PHI>asthma</PHI>",
        "ill <phi >asthma</phi >",  # padded
        "ssn <pii:ssn/>123-45-6789",  # self-closing
        "ssn <pii:ssn></pii:ssn> and later <pii:dob>1990-01-01",  # one good tag does not excuse a bad one
        "ssn </pii:ssn> 123-45-6789",  # stray close
        "x < pii:ssn>123</ pii:ssn>",  # spaces after the bracket
        "<phi>asthma",
    ],
)
def test_any_malformed_or_loaded_tag_is_a_violation(text):
    with pytest.raises(ProtocolViolation):
        Pairing().text(utterance(text))


def test_well_formed_empty_markers_pass_untouched():
    text = "I am <pii:name></pii:name>, SSN <pii:ssn> </pii:ssn>, <pii:id-2></pii:id-2> and <phi></phi>."
    (event,) = Pairing().text(utterance(text, clip=None))
    assert event.text == text


def test_ordinary_text_with_angle_brackets_is_not_mistaken_for_a_tag():
    (event,) = Pairing().text(utterance("if x < 5 and y > 3 then say hello", clip=None))
    assert event.text.startswith("if x < 5")


@pytest.mark.parametrize(
    "category",
    ["name", "professional_license", "account_balance", "us.ssn", "credit-card", "address:street", "id2", "ÜberName", "a+b"],
)
def test_any_category_that_cannot_break_out_of_the_tag_is_accepted(category):
    text = f"x <pii:{category}></pii:{category}> y"
    (event,) = Pairing().text(utterance(text, clip=None))
    assert event.text == text
    assert tag_counts(text) == {category: 1}


@pytest.mark.parametrize("category", ["a b", "a/b", "a<b", "a>b"])
def test_a_category_that_could_break_out_is_not_accepted(category):
    with pytest.raises(ProtocolViolation):
        Pairing().text(utterance(f"x <pii:{category}></pii:{category}> y", clip=None))
