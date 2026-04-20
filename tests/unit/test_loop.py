from unittest.mock import MagicMock

import pytest

from aite.agent.loop import MAX_TOOL_ITERATIONS, AgentLoop
from aite.agent.provider import AnthropicProvider


def _mk_msg(stop_reason, blocks):
    m = MagicMock()
    m.stop_reason = stop_reason
    m.content = blocks
    return m


def _text(t):
    b = MagicMock()
    b.type = "text"
    b.text = t
    return b


def _tool_use(tid, name, inp):
    b = MagicMock()
    b.type = "tool_use"
    b.id = tid
    b.name = name
    b.input = inp
    return b


@pytest.fixture
def mock_dispatcher():
    d = MagicMock()
    d.call.return_value = {"ok": True, "address": "0x" + "a" * 40}
    return d


@pytest.fixture
def mock_anthropic():
    client = MagicMock()
    return client


def _make_loop(client, dispatcher):
    provider = AnthropicProvider(client=client, model="claude-x")
    return AgentLoop(provider, dispatcher, model="claude-x")


def test_single_turn_no_tools(mock_anthropic, mock_dispatcher):
    mock_anthropic.messages.create.return_value = _mk_msg(
        "end_turn", [_text("hi!")]
    )
    loop = _make_loop(mock_anthropic, mock_dispatcher)
    result = loop.chat("hello")
    assert "hi!" in result
    mock_dispatcher.call.assert_not_called()


def test_tool_use_then_end_turn(mock_anthropic, mock_dispatcher):
    mock_anthropic.messages.create.side_effect = [
        _mk_msg("tool_use", [_tool_use("t1", "get_wallet_address", {})]),
        _mk_msg("end_turn", [_text("your address is 0xaaaa...")]),
    ]
    loop = _make_loop(mock_anthropic, mock_dispatcher)
    result = loop.chat("what's my address")
    assert mock_dispatcher.call.call_count == 1
    args = mock_dispatcher.call.call_args
    assert args.args[0] == "get_wallet_address"
    assert "0xaaaa" in result


def test_max_iterations_cap(mock_anthropic, mock_dispatcher):
    # 无限的 tool_use 循环
    mock_anthropic.messages.create.return_value = _mk_msg(
        "tool_use", [_tool_use("t1", "get_wallet_address", {})]
    )
    loop = _make_loop(mock_anthropic, mock_dispatcher)
    result = loop.chat("loop forever")
    assert "最大工具调用数" in result or "max iterations" in result.lower()
    assert mock_dispatcher.call.call_count == MAX_TOOL_ITERATIONS


def test_confirmation_token_roundtrip_preserves_turn_id(mock_anthropic, mock_dispatcher):
    """回合 1 返回 pending + token；回合 2 LLM 带 token 再调，loop 应传回同一 turn_id。"""
    # 第一次调用 send_eth 返回 pending
    def dispatch_first(*a, **kw):
        return {"ok": True, "record": {
            "status": "pending_confirmation",
            "policy": {"confirmation_token": "tok_xyz", "confirmation_expires_at": None,
                       "code": "REQUIRES_CONFIRMATION", "reason": "", "allow": True,
                       "details": {}, "requires_confirmation": True},
        }}

    def dispatch_second(*a, **kw):
        # 第二次应复用同一 turn_id
        return {"ok": True, "record": {"status": "submitted"}}
    mock_dispatcher.call.side_effect = [dispatch_first(), dispatch_second()]

    mock_anthropic.messages.create.side_effect = [
        _mk_msg("tool_use", [_tool_use("t1", "send_eth", {
            "to": "0x" + "a" * 40, "amount_eth": "0.5"})]),
        _mk_msg("tool_use", [_tool_use("t2", "send_eth", {
            "to": "0x" + "a" * 40, "amount_eth": "0.5",
            "confirmation_token": "tok_xyz"})]),
        _mk_msg("end_turn", [_text("done")]),
    ]
    loop = _make_loop(mock_anthropic, mock_dispatcher)
    loop.chat("send 0.5 eth")
    # 验证两次 dispatch 用同一 turn_id（第二次带 token，loop 查 pending_map）
    turn_1 = mock_dispatcher.call.call_args_list[0].kwargs["turn_id"]
    turn_2 = mock_dispatcher.call.call_args_list[1].kwargs["turn_id"]
    assert turn_1 == turn_2
