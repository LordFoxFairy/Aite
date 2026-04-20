"""LLMProvider 适配器单测。

覆盖 AnthropicProvider / OpenAIProvider 的关键翻译逻辑：
    - tool schema 翻译（identity vs function-wrapper）
    - create_message 归一化（多 text + 多 tool_use、stop_reason 映射）
    - format_tool_result / format_assistant_message 形状
    - OpenAI 特有坑：tool_calls 在 message 顶层、arguments 是 JSON 字符串
"""
from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from aite.agent.provider import (
    AnthropicProvider,
    LLMProvider,
    LLMResponse,
    OpenAIProvider,
    ToolCall,
)

# 通用 tool 定义样板（Aite 内部格式 = Anthropic 形态）
GENERIC_TOOLS = [
    {
        "name": "get_wallet_address",
        "description": "Return wallet address.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "send_eth",
        "description": "Send ETH.",
        "input_schema": {
            "type": "object",
            "properties": {
                "to": {"type": "string"},
                "amount_eth": {"type": "string"},
            },
            "required": ["to", "amount_eth"],
        },
    },
]


# ---------------------------------------------------------------- Anthropic


def _ant_text_block(text: str) -> MagicMock:
    b = MagicMock()
    b.type = "text"
    b.text = text
    return b


def _ant_tool_use_block(tid: str, name: str, inp: dict) -> MagicMock:
    b = MagicMock()
    b.type = "tool_use"
    b.id = tid
    b.name = name
    b.input = inp
    return b


def _ant_response(stop_reason: str, blocks: list) -> MagicMock:
    r = MagicMock()
    r.stop_reason = stop_reason
    r.content = blocks
    return r


def test_anthropic_provider_satisfies_protocol():
    client = MagicMock()
    p = AnthropicProvider(client=client, model="claude-x")
    assert isinstance(p, LLMProvider)
    assert p.name == "anthropic"


def test_anthropic_build_tool_schemas_is_identity():
    p = AnthropicProvider(client=MagicMock(), model="claude-x")
    out = p.build_tool_schemas(GENERIC_TOOLS)
    # Anthropic 形态就是 Aite 内部形态，字段原样
    assert len(out) == 2
    assert out[0]["name"] == "get_wallet_address"
    assert out[0]["description"] == "Return wallet address."
    assert out[0]["input_schema"]["type"] == "object"
    # 返回应为独立副本，修改不会穿透
    out[0]["name"] = "MUTATED"
    assert GENERIC_TOOLS[0]["name"] == "get_wallet_address"


def test_anthropic_create_message_multi_text_and_tool_use():
    client = MagicMock()
    client.messages.create.return_value = _ant_response(
        "tool_use",
        [
            _ant_text_block("let me check"),
            _ant_text_block("second chunk"),
            _ant_tool_use_block("tid_1", "get_wallet_address", {}),
            _ant_tool_use_block("tid_2", "send_eth", {"to": "0xabc", "amount_eth": "0.1"}),
        ],
    )
    p = AnthropicProvider(client=client, model="claude-x")
    resp = p.create_message(
        system_prompt="SYS",
        tools=p.build_tool_schemas(GENERIC_TOOLS),
        conversation=[{"role": "user", "content": "hi"}],
    )
    assert isinstance(resp, LLMResponse)
    assert resp.text_parts == ["let me check", "second chunk"]
    assert len(resp.tool_calls) == 2
    assert resp.tool_calls[0] == ToolCall(id="tid_1", name="get_wallet_address", input={})
    assert resp.tool_calls[1].name == "send_eth"
    assert resp.tool_calls[1].input == {"to": "0xabc", "amount_eth": "0.1"}
    assert resp.stop_reason == "tool_use"

    # 验证传给 Anthropic SDK 的参数 shape
    kwargs = client.messages.create.call_args.kwargs
    assert kwargs["model"] == "claude-x"
    assert kwargs["messages"] == [{"role": "user", "content": "hi"}]
    assert kwargs["system"][0]["type"] == "text"
    assert kwargs["system"][0]["cache_control"] == {"type": "ephemeral"}


def test_anthropic_stop_reason_mapping():
    p = AnthropicProvider(client=MagicMock(), model="claude-x")
    assert p._map_stop_reason("end_turn") == "end_turn"
    assert p._map_stop_reason("tool_use") == "tool_use"
    assert p._map_stop_reason("max_tokens") == "max_tokens"
    assert p._map_stop_reason("stop_sequence") == "other"
    assert p._map_stop_reason(None) == "other"


def test_anthropic_format_tool_result_shape():
    p = AnthropicProvider(client=MagicMock(), model="claude-x")
    msg = p.format_tool_result("tid_42", '{"ok": true}')
    assert msg == {
        "role": "user",
        "content": [
            {
                "type": "tool_result",
                "tool_use_id": "tid_42",
                "content": '{"ok": true}',
            }
        ],
    }


def test_anthropic_format_assistant_message_blocks():
    p = AnthropicProvider(client=MagicMock(), model="claude-x")
    msg = p.format_assistant_message(
        text_parts=["hello", "world"],
        tool_calls=[ToolCall(id="t1", name="get_wallet_address", input={"k": 1})],
    )
    assert msg["role"] == "assistant"
    assert msg["content"] == [
        {"type": "text", "text": "hello"},
        {"type": "text", "text": "world"},
        {"type": "tool_use", "id": "t1", "name": "get_wallet_address", "input": {"k": 1}},
    ]


# ---------------------------------------------------------------- OpenAI


def _oai_tool_call(tid: str, name: str, arguments: str) -> MagicMock:
    tc = MagicMock()
    tc.id = tid
    tc.function = MagicMock()
    tc.function.name = name
    tc.function.arguments = arguments
    return tc


def _oai_response(content: str | None, tool_calls: list, finish_reason: str) -> MagicMock:
    r = MagicMock()
    choice = MagicMock()
    msg = MagicMock()
    msg.content = content
    msg.tool_calls = tool_calls
    choice.message = msg
    choice.finish_reason = finish_reason
    r.choices = [choice]
    return r


def test_openai_provider_satisfies_protocol():
    client = MagicMock()
    p = OpenAIProvider(client=client, model="gpt-4o-mini")
    assert isinstance(p, LLMProvider)
    assert p.name == "openai"


def test_openai_build_tool_schemas_wraps_as_function():
    p = OpenAIProvider(client=MagicMock(), model="gpt-4o-mini")
    out = p.build_tool_schemas(GENERIC_TOOLS)
    assert len(out) == 2
    assert out[0] == {
        "type": "function",
        "function": {
            "name": "get_wallet_address",
            "description": "Return wallet address.",
            "parameters": {"type": "object", "properties": {}},
        },
    }
    # 第二个：参数和 required 要原样落到 parameters
    assert out[1]["function"]["name"] == "send_eth"
    assert out[1]["function"]["parameters"]["required"] == ["to", "amount_eth"]


def test_openai_create_message_tool_calls_parsed():
    client = MagicMock()
    # OpenAI 特有坑：tool_calls 是 message 顶层字段；arguments 是字符串化 JSON
    client.chat.completions.create.return_value = _oai_response(
        content="checking...",
        tool_calls=[
            _oai_tool_call("tc_1", "get_wallet_address", "{}"),
            _oai_tool_call(
                "tc_2",
                "send_eth",
                json.dumps({"to": "0xabc", "amount_eth": "0.2"}),
            ),
        ],
        finish_reason="tool_calls",
    )
    p = OpenAIProvider(client=client, model="gpt-4o-mini")
    resp = p.create_message(
        system_prompt="SYS",
        tools=p.build_tool_schemas(GENERIC_TOOLS),
        conversation=[{"role": "user", "content": "hi"}],
    )
    assert resp.text_parts == ["checking..."]
    assert resp.stop_reason == "tool_use"
    assert len(resp.tool_calls) == 2
    assert resp.tool_calls[0] == ToolCall(id="tc_1", name="get_wallet_address", input={})
    assert resp.tool_calls[1].input == {"to": "0xabc", "amount_eth": "0.2"}

    # 验证系统提示被插入到 messages[0]
    kwargs = client.chat.completions.create.call_args.kwargs
    assert kwargs["messages"][0] == {"role": "system", "content": "SYS"}
    assert kwargs["messages"][1] == {"role": "user", "content": "hi"}
    assert kwargs["tool_choice"] == "auto"
    assert kwargs["model"] == "gpt-4o-mini"


def test_openai_create_message_plain_stop():
    """finish_reason='stop' + 无 tool_calls 应归一化为 end_turn。"""
    client = MagicMock()
    client.chat.completions.create.return_value = _oai_response(
        content="all done",
        tool_calls=None,
        finish_reason="stop",
    )
    p = OpenAIProvider(client=client, model="gpt-4o-mini")
    resp = p.create_message(
        system_prompt="SYS",
        tools=[],
        conversation=[{"role": "user", "content": "x"}],
    )
    assert resp.text_parts == ["all done"]
    assert resp.tool_calls == []
    assert resp.stop_reason == "end_turn"


def test_openai_finish_reason_mapping():
    p = OpenAIProvider(client=MagicMock(), model="gpt-4o-mini")
    assert p._map_finish_reason("tool_calls") == "tool_use"
    assert p._map_finish_reason("function_call") == "tool_use"
    assert p._map_finish_reason("stop") == "end_turn"
    assert p._map_finish_reason("length") == "max_tokens"
    assert p._map_finish_reason("content_filter") == "other"
    assert p._map_finish_reason(None) == "other"


def test_openai_format_tool_result_shape():
    p = OpenAIProvider(client=MagicMock(), model="gpt-4o-mini")
    msg = p.format_tool_result("tc_9", '{"ok": true}')
    # OpenAI 特有：role="tool"，tool_call_id 在 message 顶层
    assert msg == {
        "role": "tool",
        "tool_call_id": "tc_9",
        "content": '{"ok": true}',
    }


def test_openai_format_assistant_message_with_tool_calls():
    p = OpenAIProvider(client=MagicMock(), model="gpt-4o-mini")
    msg = p.format_assistant_message(
        text_parts=["ok", "continuing"],
        tool_calls=[
            ToolCall(id="tc_1", name="send_eth", input={"to": "0xabc", "amount_eth": "0.5"}),
        ],
    )
    assert msg["role"] == "assistant"
    # 多段 text 会 join
    assert msg["content"] == "ok\ncontinuing"
    # tool_calls 在 message 顶层；arguments 必须是 JSON 字符串
    assert len(msg["tool_calls"]) == 1
    tc = msg["tool_calls"][0]
    assert tc["id"] == "tc_1"
    assert tc["type"] == "function"
    assert tc["function"]["name"] == "send_eth"
    assert json.loads(tc["function"]["arguments"]) == {
        "to": "0xabc",
        "amount_eth": "0.5",
    }


def test_openai_format_assistant_message_no_text():
    """无文本段时 content 应为 None（OpenAI 允许）。"""
    p = OpenAIProvider(client=MagicMock(), model="gpt-4o-mini")
    msg = p.format_assistant_message(
        text_parts=[],
        tool_calls=[ToolCall(id="tc_1", name="get_wallet_address", input={})],
    )
    assert msg["content"] is None
    assert len(msg["tool_calls"]) == 1


@pytest.mark.parametrize(
    "bad_args",
    ["not-json", "", "{bad: 1}"],
)
def test_openai_create_message_invalid_tool_args_fallback_empty(bad_args: str):
    client = MagicMock()
    client.chat.completions.create.return_value = _oai_response(
        content=None,
        tool_calls=[_oai_tool_call("tc_x", "get_wallet_address", bad_args)],
        finish_reason="tool_calls",
    )
    p = OpenAIProvider(client=client, model="gpt-4o-mini")
    resp = p.create_message(system_prompt="SYS", tools=[], conversation=[])
    assert resp.tool_calls[0].input == {}
