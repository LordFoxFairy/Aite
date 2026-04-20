"""LLM tool-use 主循环（供应商无关版）。

本模块位于 application 层，`AgentLoop` 是一个 orchestrator：
- 通过 `LLMProvider`（infrastructure 层的 anti-corruption layer）与外部
  LLM 对话；不直接依赖 Anthropic / OpenAI 任一 SDK；
- 串接 `ToolDispatcher`（application 层）执行 domain 动作；
- 只负责驱动 tool-use 对话协议、维护跨回合的 `pending_map`（token → turn_id），
  以及在达到上限时给用户一个固定回退文本；
- 业务决策（policy、simulation、签名）全部下沉到 core 层，本层保持薄。

DDD 角度：LLM 与链都是外部世界，`AgentLoop` 是唯一把 "LLM 的 tool_use
消息" 翻译成 "domain intent 调用" 的 application service；它不拥有 policy /
signer 语义，也不直接触达 chain，但承担会话级别的协调与状态（仅 `pending_map`）。

日志约束：
- 每轮 iteration 记录 `iter N / stop_reason / tool_calls / has_final_text`；
- pending_map 更新点记录 `token[:8] -> turn_id`（token 只写前 8 字符指纹）；
- 绝不记录完整 prompt / raw tokens / 私钥 / memo 细节。
"""
from __future__ import annotations

import hashlib
import json
import logging
import uuid
from typing import Any

from aite.agent.prompts import SYSTEM_PROMPT
from aite.agent.provider import LLMProvider, ToolCall
from aite.agent.tools import TOOL_SCHEMAS, ToolDispatcher

logger = logging.getLogger(__name__)


# 单回合最多允许的 tool-use 迭代次数，超限即返回回退文本
MAX_TOOL_ITERATIONS = 10


def _token_fp(raw_token: str | None) -> str:
    # token 脱敏：sha256(token)[:8]；None 返回 "<none>"
    if not raw_token:
        return "<none>"
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()[:8]


def _json(x: Any) -> str:
    # tool_result.content 要求字符串；default=str 兜底 datetime/Decimal 之类
    return json.dumps(x, default=str, ensure_ascii=False)


class AgentLoop:
    """LLM tool-use 循环 orchestrator（供应商无关）。

    一次 `chat(user_message)` 驱动一整个用户回合，直到：
    - LLM 给出 `stop_reason == "end_turn"`；或
    - LLM 不再要求 tool_use（无 tool_use block）；或
    - 达到 `MAX_TOOL_ITERATIONS` 上限。

    pending_map（`token → turn_id`）只存活在当前 `chat` 会话的内存里：
    - 当工具返回 `status == "pending_confirmation"` 时写入；
    - 当同一 turn_id 的工具进入终态（`token_consumed` / `submitted` /
      `rejected` / `expired` / `failed`）时清理。
    跨进程重提不被支持（见 spec §4.7.5）。
    """

    def __init__(
        self,
        provider: LLMProvider,
        dispatcher: ToolDispatcher,
        model: str | None = None,
        max_tokens: int | None = None,
    ) -> None:
        """构造 loop。

        - ``provider``：`LLMProvider` 实现（AnthropicProvider / OpenAIProvider）。
        - ``model`` / ``max_tokens`` 保留为兼容参数：若提供则覆盖 provider
          自身的默认设置（把它们写回 provider 的对应属性）。实际运行时
          调用路径仍只经过 provider。
        """
        self.provider = provider
        self.dispatcher = dispatcher
        # 允许调用方在构造 loop 时覆写 provider 的 model / max_tokens
        if model is not None and hasattr(provider, "model"):
            provider.model = model
        if max_tokens is not None and hasattr(provider, "max_tokens"):
            provider.max_tokens = max_tokens
        self.model = getattr(provider, "model", model)
        self.max_tokens = getattr(provider, "max_tokens", max_tokens)

        # 预先把通用 tool 定义翻译成供应商原生格式，避免每轮重算
        self._tool_schemas = provider.build_tool_schemas(TOOL_SCHEMAS)

    def chat(self, user_message: str) -> str:
        """运行一次用户 turn，返回最终 assistant 文本。"""
        conversation: list[dict] = [
            {"role": "user", "content": user_message},
        ]
        # 仅本次 chat 会话有效的 token → turn_id 映射
        pending_map: dict[str, str] = {}
        final_text_parts: list[str] = []

        for _iter in range(MAX_TOOL_ITERATIONS):
            response = self.provider.create_message(
                system_prompt=SYSTEM_PROMPT,
                tools=self._tool_schemas,
                conversation=conversation,
            )

            iter_tool_calls = len(response.tool_calls)
            iter_has_text = bool(response.text_parts)
            final_text_parts.extend(response.text_parts)

            # 先把 assistant 回合（含 tool_use 请求）塞回 conversation
            conversation.append(
                self.provider.format_assistant_message(
                    response.text_parts,
                    response.tool_calls,
                )
            )

            # 再逐个执行 tool_use
            tool_result_msgs: list[dict] = []
            for tc in response.tool_calls:
                args = tc.input or {}
                token = args.get("confirmation_token")
                turn_id = (
                    pending_map[token]
                    if token and token in pending_map
                    else uuid.uuid4().hex
                )

                result = self.dispatcher.call(tc.name, args, turn_id=turn_id)

                rec = result.get("record") if isinstance(result, dict) else None
                if rec and rec.get("status") == "pending_confirmation":
                    tok = (rec.get("policy") or {}).get("confirmation_token")
                    if tok:
                        pending_map[tok] = turn_id
                        logger.info(
                            "loop.pending_map.set token_fp=%s turn_id=%s",
                            _token_fp(tok),
                            turn_id,
                        )
                if rec and rec.get("status") in (
                    "token_consumed",
                    "submitted",
                    "rejected",
                    "expired",
                    "failed",
                ):
                    to_remove = [k for k, v in pending_map.items() if v == turn_id]
                    for k in to_remove:
                        pending_map.pop(k, None)
                        logger.info(
                            "loop.pending_map.clear token_fp=%s turn_id=%s",
                            _token_fp(k),
                            turn_id,
                        )

                tool_result_msgs.append(
                    self.provider.format_tool_result(tc.id, _json(result))
                )

            logger.info(
                "loop.iter provider=%s iter=%d stop_reason=%s tool_calls=%d has_text=%s",
                self.provider.name,
                _iter,
                response.stop_reason,
                iter_tool_calls,
                iter_has_text,
            )

            if response.stop_reason == "end_turn":
                return "\n".join(final_text_parts)
            if not tool_result_msgs:
                # LLM 没要求 tool_use 也没显式 end_turn：当作终止
                return "\n".join(final_text_parts)

            # OpenAI 要求每个 tool_call 用独立的 role="tool" 消息，而 Anthropic
            # 可以把多个 tool_result 合进一条 user message。这里按 provider
            # 返回的单条形状逐条 append，两种格式都兼容。
            for msg in tool_result_msgs:
                conversation.append(msg)

        # 达到迭代上限：返回固定回退文本
        logger.warning(
            "loop.max_iterations_reached provider=%s max=%d",
            self.provider.name,
            MAX_TOOL_ITERATIONS,
        )
        return (
            "Agent 达到本轮最大工具调用数（"
            + str(MAX_TOOL_ITERATIONS)
            + "），已停止。历史见审计日志。"
        )


# 供外部静默引用，让 "ToolCall" 成为 loop 模块的公开符号（便于下游 import）
__all__ = ["AgentLoop", "MAX_TOOL_ITERATIONS", "ToolCall"]
