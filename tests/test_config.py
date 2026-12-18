import pytest

from redaction_gateway.config import ConfigError, Settings

GOOD = {"VELMA_API_KEY": "k"}


def test_defaults_and_generated_token():
    s = Settings.from_env(GOOD)
    assert s.velma_max_streams == 3 and s.start_padding_ms == 100 and s.end_padding_ms == 0
    assert s.speaker_diarization and len(s.gateway_token) >= 16 and s.token_generated


def test_a_configured_token_is_not_marked_generated():
    s = Settings.from_env({**GOOD, "GATEWAY_TOKEN": "a-token-of-sixteen+"})
    assert s.gateway_token == "a-token-of-sixteen+" and not s.token_generated


def test_every_problem_is_reported_at_once():
    with pytest.raises(ConfigError) as err:
        Settings.from_env(
            {"VELMA_MAX_STREAMS": "0", "LLM_BASE_URL": "http://llm", "WEBHOOK_URL": "ftp://x", "SPEAKER_DIARIZATION": "maybe"}
        )
    text = str(err.value)
    for needle in ("VELMA_API_KEY", "VELMA_MAX_STREAMS", "LLM_MODEL", "WEBHOOK_URL", "SPEAKER_DIARIZATION"):
        assert needle in text


def test_llm_needs_somewhere_to_write():
    with pytest.raises(ConfigError, match="OUT_DIR"):
        Settings.from_env({**GOOD, "LLM_BASE_URL": "http://l", "LLM_MODEL": "m", "OUT_DIR": ""})


@pytest.mark.parametrize(
    "extra",
    [
        {"PORT": "99999"},
        {"PORT": "0"},
        {"PORT": "abc"},
        {"DONE_TIMEOUT_SECONDS": "nan"},
        {"DONE_TIMEOUT_SECONDS": "inf"},
        {"DONE_TIMEOUT_SECONDS": "0"},  # 0 would block every call
        {"DONE_TIMEOUT_SECONDS": "-1"},
        {"VELMA_CONNECT_TIMEOUT_SECONDS": "0"},
        {"SINK_TIMEOUT_SECONDS": "0"},
        {"IDLE_TIMEOUT_SECONDS": "0"},
        {"MAX_CALL_SECONDS": "0"},
        {"DRAIN_TIMEOUT_SECONDS": "nan"},
        {"CAPACITY_WAIT_SECONDS": "nan"},
        {"CAPACITY_WAIT_SECONDS": "-1"},
        {"START_REDACTION_PADDING_MS": "999999999"},
        {"END_REDACTION_PADDING_MS": "-5"},
        {"MAX_BUFFERED_BYTES": "99999999999"},
        {"MAX_BUFFERED_BYTES": "10"},
        {"MAX_BUFFERED_BYTES": "262143"},  # below one whole 256 KiB message: a single legal frame would count as a backlog
        {"GATEWAY_TOKEN": "s3cret"},
        {"GATEWAY_TOKEN": "fifteen-chars-x"},  # 14
        {"MIN_AUDIO_BYTES_PER_SECOND": "-1"},
        {"MIN_AUDIO_BYTES_PER_SECOND": "abc"},
        {"RATE_WINDOW_SECONDS": "0"},
        {"RATE_WINDOW_SECONDS": "nan"},
        {"WEBHOOK_RETRIES": "50"},
        {"VELMA_STREAM_URL": "not a url"},
        {"VELMA_STREAM_URL": "http://platform.modulate.ai/x"},  # websockets would raise with the key in the message
        {"VELMA_STREAM_URL": "wss://"},
        {"HOST": ""},
        {"LOG_LEVEL": "bogus"},
    ],
)
def test_bad_values_are_rejected_with_a_readable_message(extra):
    with pytest.raises(ConfigError):
        Settings.from_env({**GOOD, **extra})


def test_capacity_wait_may_be_zero_to_refuse_at_once():
    assert Settings.from_env({**GOOD, "CAPACITY_WAIT_SECONDS": "0"}).capacity_wait_s == 0


def test_valid_overrides_are_applied():
    s = Settings.from_env(
        {**GOOD, "PORT": "9000", "LOG_LEVEL": "DEBUG", "IDLE_TIMEOUT_SECONDS": "5", "VELMA_STREAM_URL": "ws://127.0.0.1:9100/x",
         "MAX_BUFFERED_BYTES": "1048576"}
    )
    assert (s.port, s.log_level, s.idle_timeout_s, s.max_buffered_bytes) == (9000, "debug", 5.0, 1048576)
    assert s.velma_url == "ws://127.0.0.1:9100/x"


def test_the_buffer_may_be_exactly_one_message_and_a_token_exactly_sixteen_characters():
    s = Settings.from_env({**GOOD, "MAX_BUFFERED_BYTES": "262144", "GATEWAY_TOKEN": "0123456789abcdef"})
    assert s.max_buffered_bytes == 262144 == s.max_message_bytes and len(s.gateway_token) == 16


def test_data_rate_defaults_and_overrides():
    s = Settings.from_env(GOOD)
    assert s.min_audio_bytes_per_s == 200 and s.rate_window_s == 10.0
    s = Settings.from_env({**GOOD, "MIN_AUDIO_BYTES_PER_SECOND": "0", "RATE_WINDOW_SECONDS": "2.5"})
    assert s.min_audio_bytes_per_s == 0 and s.rate_window_s == 2.5  # 0 turns the check off
