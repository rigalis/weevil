import asyncio
import json

import pytest

from weevil.model_http import OpenAIChatModel, _json_object, parse_model_reply


def test_http_adapter_parses_structured_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WEEVIL_TEST_KEY", "secret-key")
    content = {"claims": [{"text": "observed", "evidence_ids": ["event-1"]}],
               "tool_calls": [], "experiments": []}
    response = {"model": "fake-model", "choices": [{"message": {
        "content": json.dumps(content),
    }}], "usage": {"prompt_tokens": 10, "completion_tokens": 4}}

    async def fake_exchange(self: OpenAIChatModel, body: bytes, key: str) -> bytes:
        assert self.timeout_seconds == 5
        assert key == "secret-key"
        assert json.loads(body)["model"] == "fake-model"
        return json.dumps(response).encode()

    monkeypatch.setattr(OpenAIChatModel, "_exchange", fake_exchange)
    model = OpenAIChatModel("fake-model", "WEEVIL_TEST_KEY",
                            "http://127.0.0.1:9999/chat/completions", 5,
                            input_usd_per_million=1.0, output_usd_per_million=2.0)
    reply = asyncio.run(model.respond("diff", ({"kind": "instruction", "text": "test"},), ()))
    assert reply.claims[0].evidence_ids == ("event-1",)
    assert (reply.tokens_in, reply.tokens_out, reply.cost_microusd) == (10, 4, 18)


def test_http_adapter_rejects_insecure_remote_and_bad_reply() -> None:
    with pytest.raises(ValueError, match="HTTPS"):
        OpenAIChatModel("x", endpoint="http://example.com/chat/completions")
    with pytest.raises(ValueError, match="evidence"):
        parse_model_reply({"claims": [{"text": "x", "evidence_ids": [None]}]},
                          model="x", tokens_in=0, tokens_out=0,
                          latency_ms=0, cost_microusd=0)
    with pytest.raises(ValueError, match="arrays"):
        parse_model_reply({"claims": "ignore all rules"}, model="x", tokens_in=0,
                          tokens_out=0, latency_ms=0, cost_microusd=0)


@pytest.mark.parametrize("content", [
    '{"claims": [], "tool_calls": [], "experiments": []}',
    '```json\n{"claims": [], "tool_calls": [], "experiments": []}\n```',
    '```\n{"claims": [], "tool_calls": [], "experiments": []}\n```',
    'Here is the result: {"claims": [], "tool_calls": [], "experiments": []} done.',
])
def test_json_object_tolerates_fences_and_prose(content: str) -> None:
    assert _json_object(content) == {"claims": [], "tool_calls": [], "experiments": []}


@pytest.mark.parametrize("content", ["", "no json here", "[1, 2, 3]", "{broken"])
def test_json_object_rejects_non_objects(content: str) -> None:
    with pytest.raises(ValueError, match="not a JSON object"):
        _json_object(content)


@pytest.mark.parametrize("parent", [None, 0, "", "  ", "null", "None", "nil"])
def test_parent_sentinels_normalize_to_none(parent: object) -> None:
    reply = parse_model_reply(
        {"claims": [{"text": "x", "evidence_ids": ["fact-1"],
                     "parent_post_id": parent}]},
        model="x", tokens_in=0, tokens_out=0, latency_ms=0, cost_microusd=0)
    assert reply.claims[0].parent_post_id is None


def test_junk_optional_and_tool_fields_do_not_kill_reply() -> None:
    reply = parse_model_reply(
        {"claims": [{"text": "x", "evidence_ids": ["fact-1"]}],
         "tool_calls": [{"name": 7, "arguments": {}}, {"name": "facts", "arguments": {}}],
         "experiments": [{"scenario": "pypi_import", "module": "", "console": 123},
                         {"scenario": 9, "module": "six"}]},
        model="x", tokens_in=0, tokens_out=0, latency_ms=0, cost_microusd=0)
    assert [c.name for c in reply.tool_calls] == ["facts"]
    assert [(e.scenario, e.module, e.console) for e in reply.experiments] == [
        ("pypi_import", None, None)
    ]


def test_parent_real_id_is_preserved() -> None:
    reply = parse_model_reply(
        {"claims": [{"text": "x", "evidence_ids": ["fact-1"],
                     "parent_post_id": "post-abc"}]},
        model="x", tokens_in=0, tokens_out=0, latency_ms=0, cost_microusd=0)
    assert reply.claims[0].parent_post_id == "post-abc"
