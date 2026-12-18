import os

from redaction_gateway.__main__ import banner, load_dotenv, uvicorn_options
from redaction_gateway.config import Settings


def load(tmp_path, text, monkeypatch, names):
    for name in names:
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / ".env"
    path.write_text(text)
    load_dotenv(path)
    return {n: os.environ.get(n) for n in names}


def test_values_comments_and_quotes(tmp_path, monkeypatch):
    got = load(tmp_path, "# c\n\nA=plain\nB='single'\nC=\"double\"\nnot a setting\nD = spaced \n", monkeypatch, "ABCD")
    assert got == {"A": "plain", "B": "single", "C": "double", "D": "spaced"}


def test_inline_comments_are_not_part_of_the_value(tmp_path, monkeypatch):
    got = load(tmp_path, "PORT=8080 # the port\nURL=http://x/#anchor\nQ=\"a # b\" # tail\nEMPTY= # nothing\n", monkeypatch, ["PORT", "URL", "Q", "EMPTY"])
    assert got == {"PORT": "8080", "URL": "http://x/#anchor", "Q": "a # b", "EMPTY": ""}  # a # without a space before it stays


def test_export_prefix_is_accepted(tmp_path, monkeypatch):
    got = load(tmp_path, "export FOO=bar\nexport   BAZ='q q'\n", monkeypatch, ["FOO", "BAZ"])
    assert got == {"FOO": "bar", "BAZ": "q q"}


def test_real_environment_wins_over_the_file(tmp_path, monkeypatch):
    monkeypatch.setenv("KEEP", "from-env")
    (tmp_path / ".env").write_text("KEEP=from-file\n")
    load_dotenv(tmp_path / ".env")
    assert os.environ["KEEP"] == "from-env"


def test_missing_file_is_not_an_error(tmp_path):
    load_dotenv(tmp_path / "nope.env")


def test_banner_prints_only_a_generated_token():
    generated = Settings.from_env({"VELMA_API_KEY": "k"})
    assert generated.gateway_token in "\n".join(banner(generated))
    chosen = Settings.from_env({"VELMA_API_KEY": "k", "GATEWAY_TOKEN": "s3cret-token-123456"})
    text = "\n".join(banner(chosen))
    assert "s3cret-token-123456" not in text and "GATEWAY_TOKEN" in text
    assert "?token=" not in text and "Bearer" in text


def test_the_access_log_is_off_so_urls_with_tokens_are_never_written():
    options = uvicorn_options(Settings.from_env({"VELMA_API_KEY": "k"}))
    assert options["access_log"] is False and options["port"] == 8080
