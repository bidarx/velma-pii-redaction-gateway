import httpx

from redaction_gateway.leak import distinctive_tokens, find_leak, transcribe

SCRIPT = "Hi, my license number is RN-448291, could you confirm that's correct?"


def test_value_is_found_whatever_its_spacing_and_case():
    for text in ("RN-448291", "rn 448291", "it was R N 4 4 8 2 9 1 ok"):
        assert find_leak(text, SCRIPT, "RN-448291"), text


def test_digits_alone_count_as_a_leak():
    assert "digits" in find_leak("number four four eight 448291", SCRIPT, "RN-448291")


def test_clean_text_passes():
    assert find_leak("my license number is <pii:professional_license_number></pii:professional_license_number>", SCRIPT, "RN-448291") is None


def test_one_distinctive_word_of_a_name_is_a_leak():
    script = "Please add my spouse, Anna Kowalski, to the plan. My spouse works nearby."
    value = "my spouse, Anna Kowalski"
    assert distinctive_tokens(script, value) == {"anna", "kowalski"}
    assert find_leak("Please add Kowalski to the plan", script, value)
    assert find_leak("my spouse works nearby", script, value) is None  # role words are not the secret


def test_number_fragments_do_not_match_unrelated_digits():
    script = "The balance is $18,340.22 today."
    assert find_leak("took 340 ms", script, "$18,340.22") is None
    assert find_leak("it is 18340.22", script, "$18,340.22")


async def test_transcribe_posts_the_file_with_the_key():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["key"] = request.headers["x-api-key"]
        seen["has_file"] = b'name="upload_file"' in request.content
        return httpx.Response(200, json={"text": "hello", "duration_ms": 10})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await transcribe("K", b"mp3", client, "http://stt.test/x") == "hello"
    assert seen == {"key": "K", "has_file": True}
