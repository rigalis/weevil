import asyncio
import json

import pytest

from weevil.model_http import OpenAIChatModel, parse_model_reply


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
