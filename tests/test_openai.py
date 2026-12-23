import json

import httpx
import openai
import pytest

from formflow.config import Settings, SetupError
from formflow.gateway import Gateway, GatewayError, build_gateway, dump_reply, make_model

SETTINGS = Settings(_env_file=None, openai_api_key="test-key", llm_requests_per_minute=6000)


class Usage:
    def reserve_llm_request(self, *_):
        return True

    def add_llm_tokens(self, *_): ...


def _gateway(respond):
    """The real OpenAI library, with only the network replaced."""
    model = make_model(SETTINGS, "openai", "gpt-6-luna")
    chat = model._chat.bound
    client = openai.OpenAI(
        api_key="test-key", max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(respond))
    )
    chat.root_client, chat.client = client, client.chat.completions
    return Gateway([model], [model], Usage(), sleep=lambda s: None)


def test_a_request_is_strict_low_cost_and_not_kept():
    sent = []

    def respond(request):
        sent.append((request.url, json.loads(request.content)))
        message = {"role": "assistant", "content": dump_reply({"requestType": "claim"})}
        usage = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
        choice = {"index": 0, "finish_reason": "stop", "message": message}
        body = {"id": "x", "object": "chat.completion", "created": 1, "model": "gpt-6-luna"}
        return httpx.Response(200, json=body | {"choices": [choice], "usage": usage})

    result = _gateway(respond).extract("Hello")
    assert result.data["requestType"] == "claim"
    assert (result.calls[0]["inputTokens"], result.calls[0]["outputTokens"]) == (100, 20)
    ((url, body),) = sent
    assert str(url) == "https://api.openai.com/v1/chat/completions"
    assert body["model"] == "gpt-6-luna" and body["reasoning_effort"] == "low" and body["store"] is False
    assert body["max_completion_tokens"] == 2000 and body["response_format"]["json_schema"]["strict"] is True
    assert "temperature" not in body


@pytest.mark.parametrize(("status", "tries"), [(401, 1), (429, 2)])
def test_a_wrong_key_is_not_retried_but_a_limit_is(status, tries):
    gateway = _gateway(lambda request: httpx.Response(status, json={"error": {"message": "secret text"}}))
    with pytest.raises(GatewayError) as failed:
        gateway.extract("Hello")
    assert [c["httpStatus"] for c in failed.value.calls] == [status] * tries
    assert "secret text" not in str(failed.value.calls)


def test_a_key_alone_does_not_send_real_emails_to_openai():
    with pytest.raises(SetupError):
        build_gateway(SETTINGS, Usage())
    chosen = SETTINGS.model_copy(update={"llm_providers": "openai"})
    assert [m.provider for m in build_gateway(chosen, Usage())._simple] == ["openai"]
    with pytest.raises(SetupError):
        build_gateway(chosen.model_copy(update={"app_env": "production"}), Usage())
