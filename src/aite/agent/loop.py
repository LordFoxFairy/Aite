"""Anthropic tool-use 主循环。

本模块位于 application 层，`AgentLoop` 是一个 orchestrator：
- 串接外部 LLM（Anthropic messages API）与 domain tools（通过 `ToolDispatcher`）；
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
    """Anthropic tool-use 循环 orchestrator。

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
        anthropic_client: Any,
        dispatcher: ToolDispatcher,
        model: str = "claude-sonnet-4-6",
        max_tokens: int = 4096,
    ) -> None:
        self.client = anthropic_client
        self.dispatcher = dispatcher
        self.model = model
        self.max_tokens = max_tokens

    def chat(self, user_message: str) -> str:
        """运行一次用户 turn，返回最终 assistant 文本。"""
        messages: list[dict] = [
            {"role": "user", "content": user_message},
        ]
        # 仅本次 chat 会话有效的 token → turn_id 映射
        pending_map: dict[str, str] = {}
        final_text_parts: list[str] = []

        for _iter in range(MAX_TOOL_ITERATIONS):
            response = self.client.messages.create(
                model=self.model,
                max_tokens=self.max_tokens,
                system=[
                    {
                        "type": "text",
                        "text": SYSTEM_PROMPT,
                        "cache_control": {"type": "ephemeral"},
                    }
                ],
                tools=TOOL_SCHEMAS,
                messages=messages,
            )

            assistant_blocks: list[dict] = []
            tool_results: list[dict] = []
            iter_tool_calls = 0
            iter_has_text = False

            for block in response.content:
                if block.type == "text":
                    iter_has_text = True
                    final_text_parts.append(block.text)
                    assistant_blocks.append({"type": "text", "text": block.text})
                elif block.type == "tool_use":
                    iter_tool_calls += 1
                    assistant_blocks.append(
                        {
                            "type": "tool_use",
                            "id": block.id,
                            "name": block.name,
                            "input": block.input,
                        }
                    )
                    # 决定 turn_id：带 token 且命中 map → 复用；否则分配新 uuid
                    args = block.input or {}
                    token = args.get("confirmation_token")
                    if token and token in pending_map:
                        turn_id = pending_map[token]
                    else:
                        turn_id = uuid.uuid4().hex

                    result = self.dispatcher.call(block.name, args, turn_id=turn_id)

                    # 根据 result 更新 pending_map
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
                        # 清理同 turn_id 的 token 条目
                        to_remove = [k for k, v in pending_map.items() if v == turn_id]
                        for k in to_remove:
                            pending_map.pop(k, None)
                            logger.info(
                                "loop.pending_map.clear token_fp=%s turn_id=%s",
                                _token_fp(k),
                                turn_id,
                            )

                    tool_results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": block.id,
                            "content": _json(result),
                        }
                    )

            logger.info(
                "loop.iter iter=%d stop_reason=%s tool_calls=%d has_text=%s",
                _iter,
                response.stop_reason,
                iter_tool_calls,
                iter_has_text,
            )

            messages.append({"role": "assistant", "content": assistant_blocks})
            if response.stop_reason == "end_turn":
                return "\n".join(final_text_parts)
            if not tool_results:
                # LLM 没要求 tool_use 也没显式 end_turn：当作终止
                return "\n".join(final_text_parts)
            messages.append({"role": "user", "content": tool_results})

        # 达到迭代上限：返回固定回退文本
        logger.warning("loop.max_iterations_reached max=%d", MAX_TOOL_ITERATIONS)
        return (
            "Agent 达到本轮最大工具调用数（"
            + str(MAX_TOOL_ITERATIONS)
            + "），已停止。历史见审计日志。"
        )
