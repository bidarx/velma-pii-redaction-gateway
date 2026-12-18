import argparse
import json

from redaction_gateway.leaktest import run


def args(tmp_path, **kw):
    base = dict(
        fixtures=None, clips=None, velma="mock", scenario="redact", speed=40.0, concurrency=3,
        check_audio=False, report=str(tmp_path / "report.json"),
    )  # fmt: skip
    return argparse.Namespace(**{**base, **kw})


async def test_clean_gateway_passes_on_every_fixture_clip(tmp_path, manifest, capsys):
    assert await run(args(tmp_path)) == 0
    report = json.loads((tmp_path / "report.json").read_text())
    assert len(report["clips"]) == len(manifest) and report["leaks"] == []
    assert all(c["tags"] >= 1 for c in report["clips"])
    assert "PASS: 0 leak(s)" in capsys.readouterr().out


async def test_a_value_left_in_the_transcript_fails_the_build(tmp_path, capsys):
    assert await run(args(tmp_path, scenario="leak", clips=["PLN-01", "ARC-01"])) == 1
    report = json.loads((tmp_path / "report.json").read_text())
    surfaces = {leak["surface"] for leak in report["leaks"]}
    # the same raw value is caught on the wire and in every sink it was handed to
    assert {"wire (what the caller received)", "files (transcripts, LLM summaries)", "webhook bodies", "LLM requests"} <= surfaces
    assert "FAIL" in capsys.readouterr().out


async def test_a_blocked_call_is_not_reported_as_clean(tmp_path):
    assert await run(args(tmp_path, scenario="credits", clips=["PLN-01"])) == 1


async def test_a_credential_in_the_logs_fails_the_run_even_when_no_planted_value_leaks(tmp_path, monkeypatch, capsys):
    import logging

    from redaction_gateway.sinks import FileSink

    original = FileSink.finish

    async def noisy_finish(self, call_id, status, duration_ms):
        logging.getLogger("gateway.test").debug("connecting with token test-token and key mock-key")
        await original(self, call_id, status, duration_ms)

    monkeypatch.setattr(FileSink, "finish", noisy_finish)
    assert await run(args(tmp_path, clips=["PLN-01"])) == 1
    report = json.loads((tmp_path / "report.json").read_text())
    found = {(leak["surface"], leak["how"]) for leak in report["leaks"]}
    assert ("gateway logs", "the gateway token") in found and ("gateway logs", "the Velma API key") in found
    assert all(c["result"] == "ok" for c in report["clips"])  # the planted values themselves were clean
    assert "Also searched for" in capsys.readouterr().out


async def test_a_gateway_token_in_a_header_or_url_log_line_fails_the_run(tmp_path, monkeypatch, capsys):
    from redaction_gateway import harness, logsetup

    logsetup.remove_log_filters()
    monkeypatch.setattr(harness, "install_log_filters", lambda: None)  # what a gateway without the log filter looks like
    try:
        assert await run(args(tmp_path, clips=["PLN-01"])) == 1
    finally:
        logsetup.remove_log_filters()
    report = json.loads((tmp_path / "report.json").read_text())
    found = {(leak["surface"], leak["how"]) for leak in report["leaks"]}
    assert ("gateway logs", "the gateway token") in found
    assert all(c["result"] == "ok" for c in report["clips"])  # the planted values stayed out. Only the credential leaked
    assert "token in the URL" in capsys.readouterr().out
