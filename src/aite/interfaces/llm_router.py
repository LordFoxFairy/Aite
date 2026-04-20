"""读取 ``.aite/config.json`` 的 LLM router 配置。

DDD 定位：
    Infrastructure 层的 configuration source；把外部路由配置文件
    （providers + router.default）解析成 ``ResolvedProvider``，交给
    CLI 按其选择正确的 LLM provider。

支持的配置格式（与用户现有格式兼容）::

    {
      "providers": [
        {
          "name": "openrouter",
          "protocol": "openai",          # 目前只支持 "openai" 或 "anthropic"
          "base_url": "https://...",     # openai 协议需要；anthropic 可省
          "api_key_env": "OPENROUTER_API_KEY",   # 或 "api_key": "..." 直填
          "models": ["..."]              # 仅做文档作用
        },
        ...
      ],
      "router": {
        "opus": "openrouter:anthropic/claude-opus-4",
        "default": "deepseek:glm-5"       # 别名 -> "<provider_name>:<model>"
      }
    }

安全约束：
    - ``api_key`` 直填是**下策**（便于本地 demo），最佳做法用 ``api_key_env``。
    - 本模块仅读取 + 解析；绝不记录 api_key 明文（log 只打前 4 后 4）。
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path

from aite.core.errors import AiteError

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ResolvedProvider:
    """路由后的具体 provider 实例化参数。"""

    protocol: str           # "anthropic" 或 "openai"
    provider_name: str      # 配置里 providers[i].name（日志用）
    model: str
    base_url: str | None    # openai 协议走自定义 endpoint 时非空
    api_key: str            # 从 env 或 literal 解析出来的实际 key


def _candidate_paths() -> list[Path]:
    """按优先级列出可能的 config.json 路径。

    1. ``AITE_CONFIG`` 环境变量明示的路径
    2. ``AITE_HOME`` 下的 ``config.json``
    3. 当前工作目录下 ``.aite/config.json``
    4. ``~/.aite/config.json``
    """
    paths: list[Path] = []
    env_path = os.environ.get("AITE_CONFIG")
    if env_path:
        paths.append(Path(env_path).expanduser())
    home_env = os.environ.get("AITE_HOME")
    if home_env:
        paths.append(Path(home_env).expanduser() / "config.json")
    paths.append(Path.cwd() / ".aite" / "config.json")
    paths.append(Path.home() / ".aite" / "config.json")
    # 去重保序
    seen: set[Path] = set()
    out: list[Path] = []
    for p in paths:
        rp = p.resolve() if p.exists() else p
        if rp in seen:
            continue
        seen.add(rp)
        out.append(p)
    return out


def find_config() -> Path | None:
    """找到第一个存在的 config.json；找不到返回 None。"""
    for p in _candidate_paths():
        if p.is_file():
            return p
    return None


def _resolve_api_key(provider_entry: dict) -> str:
    """按优先级从 ``api_key_env`` -> ``api_key`` 解析 key。"""
    env_name = provider_entry.get("api_key_env")
    if env_name:
        key = os.environ.get(env_name)
        if not key:
            raise AiteError(
                "CONFIG_ENV_MISSING",
                f"provider {provider_entry.get('name')!r} 要求环境变量 {env_name}，但未设置",
            )
        return key
    literal = provider_entry.get("api_key")
    if literal:
        return literal
    raise AiteError(
        "CONFIG_NO_API_KEY",
        f"provider {provider_entry.get('name')!r} 缺少 api_key / api_key_env",
    )


def resolve(config_path: Path, alias: str | None = None) -> ResolvedProvider:
    """把 router.<alias> 或 router.default 解析成具体 provider 配置。

    Args:
        config_path: ``.aite/config.json`` 的路径
        alias: router 里的别名；None 表示用 ``router.default``

    Returns:
        ResolvedProvider
    """
    try:
        cfg = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise AiteError("CONFIG_CORRUPT", f"{config_path} JSON 解析失败: {e}") from e

    router = cfg.get("router", {})
    providers = cfg.get("providers", [])
    if not isinstance(router, dict) or not isinstance(providers, list):
        raise AiteError("CONFIG_SCHEMA_INVALID", "config.json 必须有 providers 和 router")

    target = router.get(alias) if alias else router.get("default")
    if not target:
        key_desc = f"router.{alias}" if alias else "router.default"
        raise AiteError("CONFIG_ROUTE_MISSING", f"config.json 缺少 {key_desc}")

    if ":" not in target:
        raise AiteError(
            "CONFIG_ROUTE_MALFORMED",
            f"router 目标 {target!r} 应为 'provider_name:model'",
        )
    provider_name, model = target.split(":", 1)

    entry = next((p for p in providers if p.get("name") == provider_name), None)
    if entry is None:
        raise AiteError(
            "CONFIG_PROVIDER_MISSING",
            f"providers 列表中找不到 {provider_name!r}",
        )

    protocol = entry.get("protocol", "openai")
    if protocol not in ("openai", "anthropic"):
        raise AiteError(
            "CONFIG_PROTOCOL_UNSUPPORTED",
            f"暂不支持 protocol={protocol!r}（仅 openai / anthropic）",
        )

    base_url = entry.get("base_url")
    api_key = _resolve_api_key(entry)
    redacted = f"{api_key[:4]}...{api_key[-4:]}" if len(api_key) > 8 else "***"
    logger.info(
        "llm_router.resolved provider=%s model=%s protocol=%s base_url=%s key=%s",
        provider_name,
        model,
        protocol,
        base_url,
        redacted,
    )
    return ResolvedProvider(
        protocol=protocol,
        provider_name=provider_name,
        model=model,
        base_url=base_url,
        api_key=api_key,
    )
