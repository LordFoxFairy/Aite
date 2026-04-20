"""LLM Provider 抽象（infrastructure 层 anti-corruption layer）。

DDD 定位：
    本模块属于 infrastructure 层的 anti-corruption layer，负责把外部
    LLM SDK（Anthropic / OpenAI / ...）的差异屏蔽在一个统一的 Protocol
    后面。`AgentLoop`（application 层）只依赖本模块的 `LLMProvider`
    协议与通用数据类 `LLMResponse` / `ToolCall`，不感知具体厂商的
    消息结构、tool schema 细节、或 stop_reason 编码。

核心协议约定：
    - Aite 内部 "通用 tool 定义" 固定为 Anthropic 风味的
      ``{name, description, input_schema}``，`build_tool_schemas` 负责
      把它翻译成供应商原生格式（Anthropic 直接透传，OpenAI 要包进
      ``{"type": "function", "function": {...}}``）；
    - 通用 `conversation` 列表内的每条消息形状由 provider
      ``format_assistant_message`` / ``format_tool_result`` 决定 —— 这两个
      函数返回值直接 append 进 conversation 下次 request；
    - `LLMResponse.stop_reason` 被限定为 4 种：
      ``end_turn`` / ``tool_use`` / ``max_tokens`` / ``other``，
      `AgentLoop` 只关心前两种。

日志约束：
    - 每次 `create_message` 记录 ``provider.name`` / ``model`` / ``iter``
      （iter 由调用方传 logging extra，可不传）；
    - 绝不记录 raw prompt / 完整 tool_call input；
    - 若发现 args 里带 ``confirmation_token``，记指纹
      ``sha256(token)[:8]``，用于排障时串联 pending_map。
"""
from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

logger = logging.getLogger(__name__)


StopReason = Literal["end_turn", "tool_use", "max_tokens", "other"]


# ---------------------------------------------------------------- data classes


@dataclass
class ToolCall:
    """通用 tool_use 请求，供 `AgentLoop` 消费。"""

    id: str
    name: str
    input: dict


@dataclass
class LLMResponse:
    """通用 LLM 一次 create 的归一化结果。

    - ``text_parts``：本次响应里所有文本段（按原序）；
    - ``tool_calls``：本次响应里所有 tool 调用请求；
    - ``stop_reason``：归一化后的停止原因，`AgentLoop` 只看
      ``end_turn`` / ``tool_use`` 两个值。
    """

    text_parts: list[str] = field(default_factory=list)
    tool_calls: list[ToolCall] = field(default_factory=list)
    stop_reason: StopReason = "other"


# ---------------------------------------------------------------- helpers


def _token_fp(raw_token: str | None) -> str:
    """confirmation_token 指纹：``sha256(token)[:8]``；None 返回 ``<none>``。"""
    if not raw_token:
        return "<none>"
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()[:8]


# ---------------------------------------------------------------- Protocol


@runtime_checkable
class LLMProvider(Protocol):
    """供应商适配器接口（anti-corruption layer）。

    实现类须把外部 SDK 的调用风格翻译成本模块定义的通用形状。
    """

    @property
    def name(self) -> str:
        """供应商短名（如 ``anthropic`` / ``openai``），仅用于日志。"""
        ...

    def build_tool_schemas(self, generic_tools: list[dict]) -> list[dict]:
        """把通用 tool 定义 ``{name, description, input_schema}``
        翻译成供应商原生格式。"""
        ...

    def create_message(
        self,
        system_prompt: str,
        tools: list[dict],
        conversation: list[dict],
    ) -> LLMResponse:
        """发起一次 LLM 调用，返回归一化的 `LLMResponse`。"""
        ...

    def format_tool_result(
        self,
        tool_call_id: str,
        content: str,
    ) -> dict:
        """生成 conversation 里表示 tool 执行结果的消息。"""
        ...

    def format_assistant_message(
        self,
        text_parts: list[str],
        tool_calls: list[ToolCall],
    ) -> dict:
        """生成 conversation 里表示 assistant 回合的消息（含 tool_use）。"""
        ...


# ---------------------------------------------------------------- Anthropic


class AnthropicProvider:
    """Anthropic Messages API 适配器。

    约定 `client` 暴露 ``client.messages.create(...)``，入参与 Anthropic
    原生 SDK 一致（包括 ``system=[{type,text,cache_control}]`` 的 prompt
    caching 形态）。
    """

    def __init__(self, client: Any, model: str = "claude-sonnet-4-6",
                 max_tokens: int = 4096) -> None:
        self.client = client
        self.model = model
        self.max_tokens = max_tokens

    @property
    def name(self) -> str:
        return "anthropic"

    def build_tool_schemas(self, generic_tools: list[dict]) -> list[dict]:
        # Aite 的通用 tool 定义本就采用 Anthropic 形态（name/description/input_schema），
        # 故直接返回；保留浅拷贝避免调用方反向修改共享结构。
        return [dict(t) for t in generic_tools]

    def create_message(
        self,
        system_prompt: str,
        tools: list[dict],
        conversation: list[dict],
    ) -> LLMResponse:
        logger.info(
            "provider.create_message provider=%s model=%s msgs=%d",
            self.name,
            self.model,
            len(conversation),
        )
        response = self.client.messages.create(
            model=self.model,
            max_tokens=self.max_tokens,
            system=[
                {
                    "type": "text",
                    "text": system_prompt,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            tools=tools,
            messages=conversation,
        )

        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        for block in response.content:
            btype = getattr(block, "type", None)
            if btype == "text":
                text_parts.append(block.text)
            elif btype == "tool_use":
                tool_calls.append(
                    ToolCall(id=block.id, name=block.name, input=block.input or {})
                )

        stop_reason = self._map_stop_reason(getattr(response, "stop_reason", None))
        return LLMResponse(
            text_parts=text_parts,
            tool_calls=tool_calls,
            stop_reason=stop_reason,
        )

    @staticmethod
    def _map_stop_reason(raw: str | None) -> StopReason:
        # Anthropic: end_turn / tool_use / max_tokens / stop_sequence
        if raw == "end_turn":
            return "end_turn"
        if raw == "tool_use":
            return "tool_use"
        if raw == "max_tokens":
            return "max_tokens"
        return "other"

    def format_tool_result(self, tool_call_id: str, content: str) -> dict:
        return {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": tool_call_id,
                    "content": content,
                }
            ],
        }

    def format_assistant_message(
        self,
        text_parts: list[str],
        tool_calls: list[ToolCall],
    ) -> dict:
        blocks: list[dict] = []
        for t in text_parts:
            blocks.append({"type": "text", "text": t})
        for tc in tool_calls:
            blocks.append(
                {
                    "type": "tool_use",
                    "id": tc.id,
                    "name": tc.name,
                    "input": tc.input,
                }
            )
        return {"role": "assistant", "content": blocks}


# ---------------------------------------------------------------- OpenAI


class OpenAIProvider:
    """OpenAI Chat Completions API 适配器。

    OpenAI tool-use 格式与 Anthropic 差异较大，几个关键坑：
    - tool schema 要包进 ``{"type": "function", "function": {...}}``，而
      ``input_schema`` 要被改名为 ``parameters``；
    - assistant 消息里，``tool_calls`` 是 message 级字段，不是 content
      内部的块；``content`` 允许为 ``None``；
    - tool 执行结果用 ``role="tool"``（不是 "user"），并通过
      ``tool_call_id`` 绑回 assistant 的某次 tool_call；
    - ``tool_calls[i].function.arguments`` 是 **字符串化 JSON**，不是
      字典；返回时也要再 ``json.dumps`` 回去；
    - ``finish_reason`` 取值：``tool_calls`` / ``stop`` / ``length`` / ...，
      这里归一化为 Aite 内部 4 种。
    """

    def __init__(self, client: Any, model: str = "gpt-4o-mini",
                 max_tokens: int = 4096) -> None:
        self.client = client
        self.model = model
        self.max_tokens = max_tokens

    @property
    def name(self) -> str:
        return "openai"

    def build_tool_schemas(self, generic_tools: list[dict]) -> list[dict]:
        wrapped: list[dict] = []
        for t in generic_tools:
            wrapped.append(
                {
                    "type": "function",
                    "function": {
                        "name": t["name"],
                        "description": t.get("description", ""),
                        "parameters": t.get("input_schema", {"type": "object"}),
                    },
                }
            )
        return wrapped

    def create_message(
        self,
        system_prompt: str,
        tools: list[dict],
        conversation: list[dict],
    ) -> LLMResponse:
        logger.info(
            "provider.create_message provider=%s model=%s msgs=%d",
            self.name,
            self.model,
            len(conversation),
        )
        messages = [{"role": "system", "content": system_prompt}, *conversation]
        # tool_choice="auto" 让模型自行决定是否调工具
        response = self.client.chat.completions.create(
            model=self.model,
            max_tokens=self.max_tokens,
            messages=messages,
            tools=tools,
            tool_choice="auto",
        )

        choice = response.choices[0]
        message = choice.message

        text_parts: list[str] = []
        content = getattr(message, "content", None)
        if content:
            text_parts.append(content)

        tool_calls: list[ToolCall] = []
        raw_tool_calls = getattr(message, "tool_calls", None) or []
        for tc in raw_tool_calls:
            fn = getattr(tc, "function", None)
            if fn is None:
                continue
            args_str = getattr(fn, "arguments", "") or "{}"
            try:
                parsed = json.loads(args_str) if isinstance(args_str, str) else dict(args_str)
            except json.JSONDecodeError:
                # 少数情况模型吐了非法 JSON；保守 fallback 成空 dict，让
                # dispatcher 层报出 schema 不匹配错误即可。
                logger.warning(
                    "provider.openai.tool_args_invalid_json name=%s",
                    getattr(fn, "name", "?"),
                )
                parsed = {}
            if "confirmation_token" in parsed:
                logger.info(
                    "provider.openai.tool_call name=%s token_fp=%s",
                    getattr(fn, "name", "?"),
                    _token_fp(parsed.get("confirmation_token")),
                )
            tool_calls.append(
                ToolCall(id=tc.id, name=fn.name, input=parsed)
            )

        stop_reason = self._map_finish_reason(getattr(choice, "finish_reason", None))
        return LLMResponse(
            text_parts=text_parts,
            tool_calls=tool_calls,
            stop_reason=stop_reason,
        )

    @staticmethod
    def _map_finish_reason(raw: str | None) -> StopReason:
        # OpenAI: stop / length / tool_calls / content_filter / function_call(legacy)
        if raw == "tool_calls" or raw == "function_call":
            return "tool_use"
        if raw == "stop":
            return "end_turn"
        if raw == "length":
            return "max_tokens"
        return "other"

    def format_tool_result(self, tool_call_id: str, content: str) -> dict:
        return {
            "role": "tool",
            "tool_call_id": tool_call_id,
            "content": content,
        }

    def format_assistant_message(
        self,
        text_parts: list[str],
        tool_calls: list[ToolCall],
    ) -> dict:
        joined = "\n".join(t for t in text_parts if t)
        msg: dict[str, Any] = {
            "role": "assistant",
            # OpenAI 允许 content 为 null，但我们始终发非 None 以最大兼容性
            "content": joined if joined else None,
        }
        if tool_calls:
            msg["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {
                        "name": tc.name,
                        "arguments": json.dumps(tc.input, ensure_ascii=False),
                    },
                }
                for tc in tool_calls
            ]
        return msg
