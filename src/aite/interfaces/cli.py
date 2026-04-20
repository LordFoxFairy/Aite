"""Click CLI 主入口（presentation/adapter 层）。

DDD 定位：
    本模块是 Aite 的 presentation 层，负责把人类或 shell 调用翻译成对
    application/infrastructure service（ConfigStore / Keystore / ChainClient /
    AuditLog / Signer / ToolDispatcher / AgentLoop）的调用。本层不包含任何
    domain 逻辑，只做 IO、参数解析、提示、错误码 → exit code 映射。

环境变量：
    - ``AITE_HOME``：数据目录（默认 ``~/.aite``），内含 ``keystore.json`` /
      ``policy.json`` / ``audit.jsonl`` / ``aite.log``。
    - ``AITE_RPC_URL``：Sepolia RPC endpoint（``chat`` / ``balance`` / ``tx``
      所需）。
    - ``AITE_CHAIN_ID``：链 ID，默认 ``11155111`` (Sepolia)。
    - ``AITE_LLM_PROVIDER``：LLM 供应商，``anthropic`` (默认) 或 ``openai``。
    - ``AITE_MODEL``：模型名；不同 provider 的默认值不同
      (anthropic→``claude-sonnet-4-6``、openai→``gpt-4o-mini``)。
    - ``AITE_LOG_LEVEL``：日志级别，默认 ``INFO``。
    - ``ANTHROPIC_API_KEY``：Anthropic SDK 自动读取（provider=anthropic 必需）。
    - ``OPENAI_API_KEY``：OpenAI SDK 自动读取（provider=openai 必需）。
    - ``AITE_IMPORT_PRIVATE_KEY``：仅 ``init --import-from-env`` 读取。

安全：CLI 只做 setup，不额外打印敏感字段（地址/金额/hash 等详细字段由 core
层控制脱敏）。交互式提示的密码使用 ``click.prompt(hide_input=True)``。
"""
from __future__ import annotations

import json
import logging
import os
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import click
from eth_utils import to_checksum_address

from aite.agent.loop import AgentLoop
from aite.agent.provider import AnthropicProvider, LLMProvider, OpenAIProvider
from aite.agent.tools import ToolDispatcher
from aite.core.audit import AuditLog
from aite.core.chain import ChainClient
from aite.core.errors import AiteError
from aite.core.policy import PolicyEngine
from aite.core.signer import Signer
from aite.core.simulator import Simulator
from aite.core.types import PolicyConfig
from aite.core.wallet import Keystore
from aite.interfaces.config_store import ConfigStore

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- 路径/常量

_KEYSTORE_FILE = "keystore.json"
_POLICY_FILE = "policy.json"
_AUDIT_FILE = "audit.jsonl"
_LOG_FILE = "aite.log"


def _home_dir() -> Path:
    """返回 Aite 数据目录。

    优先级：
      1. ``AITE_HOME`` 环境变量（显式覆盖）
      2. 当前工作目录下的 ``./.aite/``（若已存在，便于项目内 demo）
      3. ``~/.aite``（全局默认）
    """
    override = os.environ.get("AITE_HOME")
    if override:
        return Path(override).expanduser()
    local = Path.cwd() / ".aite"
    if local.is_dir():
        return local
    return Path.home() / ".aite"


def _setup_logging(home: Path) -> None:
    """在 home 目录下配置 root logger，输出到文件 + stderr。

    重复调用会去重已存在的 handler，避免 REPL 多次触发多路输出。
    """
    home.mkdir(parents=True, exist_ok=True)
    level_name = os.environ.get("AITE_LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    root = logging.getLogger()
    root.setLevel(level)
    # 已经配置过则跳过（避免测试 CliRunner 多次 invoke 叠加 handler）
    if any(getattr(h, "_aite_marker", False) for h in root.handlers):
        return
    fmt = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    fh = logging.FileHandler(home / _LOG_FILE, encoding="utf-8")
    fh.setFormatter(fmt)
    fh._aite_marker = True  # type: ignore[attr-defined]
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    sh._aite_marker = True  # type: ignore[attr-defined]
    root.addHandler(fh)
    root.addHandler(sh)


def _eth_to_wei(s: str) -> int:
    """人类可读 ETH 字符串 → wei 整数。"""
    try:
        return int(Decimal(s) * (10**18))
    except (InvalidOperation, ValueError) as exc:
        raise click.BadParameter(f"invalid ETH amount: {s!r}") from exc


def _short_addr(addr: str | None) -> str:
    """地址脱敏显示：首 6 + 末 4。"""
    if not addr:
        return "<none>"
    if len(addr) <= 10:
        return addr
    return f"{addr[:6]}...{addr[-4:]}"


def _short_hash(h: str | None, head: int = 10, tail: int = 6) -> str:
    """tx_hash 脱敏：首 head 后 tail。"""
    if not h:
        return "<none>"
    if len(h) <= head + tail:
        return h
    return f"{h[:head]}...{h[-tail:]}"


# ---------------------------------------------------------------- Click group


@click.group(help="Aite — Sepolia 上的 AI Agent 热钱包 CLI。")
@click.version_option("0.1.0", prog_name="aite")
def main() -> None:
    """Aite CLI 主入口。

    子命令被分派到 ``init`` / ``config`` / ``balance`` / ``chat`` / ``tx`` /
    ``audit``。每个命令在执行前会初始化 ``~/.aite`` 目录与日志。
    """
    _setup_logging(_home_dir())


# ================================================================= init


@main.command("init", help="首次初始化：生成或导入 keystore 并写入默认策略。")
@click.option(
    "--import-from-env",
    is_flag=True,
    default=False,
    help="从环境变量 AITE_IMPORT_PRIVATE_KEY 导入已有私钥（不生成新 pk）。",
)
def cmd_init(import_from_env: bool) -> None:
    """创建 ``~/.aite`` 目录、keystore、默认 PolicyConfig。

    - 若 ``keystore.json`` 已存在：拒绝覆盖并以 exit code 1 退出。
    - 交互式两次输入主密码（hide_input=True, confirmation_prompt=True）。
    - ``--import-from-env``：读 ``AITE_IMPORT_PRIVATE_KEY``；成功后提示用户
      手动从 ``.env`` 删除该行（spec §6）。
    """
    home = _home_dir()
    home.mkdir(parents=True, exist_ok=True)
    ks_path = home / _KEYSTORE_FILE
    if ks_path.exists():
        click.echo(f"keystore 已存在: {ks_path}（为安全起见不会覆盖）", err=True)
        sys.exit(1)

    password = click.prompt(
        "设置主密码",
        hide_input=True,
        confirmation_prompt="再次输入以确认",
    )

    if import_from_env:
        raw_pk = os.environ.get("AITE_IMPORT_PRIVATE_KEY")
        if not raw_pk:
            click.echo(
                "错误：--import-from-env 但环境变量 AITE_IMPORT_PRIVATE_KEY 为空。",
                err=True,
            )
            sys.exit(1)
        try:
            ks = Keystore.import_pk(ks_path, password, raw_pk)
        except AiteError as e:
            click.echo(f"导入失败: [{e.code}] {e.message}", err=True)
            sys.exit(1)
        click.echo(
            "重要：已加密保存私钥。请立即从 .env / shell 历史中删除 "
            "AITE_IMPORT_PRIVATE_KEY 环境变量。",
        )
    else:
        ks = Keystore.create(ks_path, password)

    # 写入默认 PolicyConfig
    cfg_store = ConfigStore(home / _POLICY_FILE)
    cfg_store.load()  # 触发默认写入

    click.echo(f"Address: {ks.address}")
    click.echo(f"数据目录: {home}")
    click.echo("已完成初始化。接下来可以 `aite config show` 查看默认策略。")


# ================================================================= config group


@main.group("config", help="查看与修改策略配置 (PolicyConfig)。")
def cmd_config() -> None:
    """策略配置子命令集合。"""


def _format_policy(cfg: PolicyConfig) -> str:
    """把 PolicyConfig 渲染成人类可读的多行文本。"""
    lines: list[str] = []
    lines.append("策略配置 PolicyConfig:")
    lines.append(
        f"  per_tx_cap           = {cfg.per_tx_cap_wei} wei "
        f"({Decimal(cfg.per_tx_cap_wei) / Decimal(10**18)} ETH)"
    )
    lines.append(
        f"  daily_cap            = {cfg.daily_cap_wei} wei "
        f"({Decimal(cfg.daily_cap_wei) / Decimal(10**18)} ETH)"
    )
    lines.append(
        f"  require_confirm_eth  = {cfg.require_confirmation_above_wei} wei "
        f"({Decimal(cfg.require_confirmation_above_wei) / Decimal(10**18)} ETH)"
    )
    lines.append(f"  rate_limit_per_min   = {cfg.rate_limit_per_minute}")
    lines.append("  recipient_allowlist  :")
    for a in sorted(cfg.recipient_allowlist):
        lines.append(f"    - {a}")
    if not cfg.recipient_allowlist:
        lines.append("    (empty)")
    lines.append("  token_allowlist      :")
    for a in sorted(cfg.token_allowlist):
        lines.append(f"    - {a}")
    if not cfg.token_allowlist:
        lines.append("    (empty)")
    lines.append("  erc20_per_tx_cap     :")
    for k, v in sorted(cfg.erc20_per_tx_cap.items()):
        lines.append(f"    - {k}: {v} (base units)")
    if not cfg.erc20_per_tx_cap:
        lines.append("    (empty)")
    lines.append("  erc20_daily_cap      :")
    for k, v in sorted(cfg.erc20_daily_cap.items()):
        lines.append(f"    - {k}: {v} (base units)")
    if not cfg.erc20_daily_cap:
        lines.append("    (empty)")
    return "\n".join(lines)


def _get_store() -> ConfigStore:
    """拿到 ConfigStore 实例；若目录不存在会被 ConfigStore.save 自动创建。"""
    return ConfigStore(_home_dir() / _POLICY_FILE)


@cmd_config.command("show", help="打印当前 PolicyConfig（格式化）。")
def cmd_config_show() -> None:
    store = _get_store()
    cfg = store.load()
    click.echo(_format_policy(cfg))


@cmd_config.command("set-cap-per-tx", help="设置 ETH 单笔上限 (单位 ETH)。")
@click.argument("eth_decimal")
def cmd_config_set_cap_per_tx(eth_decimal: str) -> None:
    wei = _eth_to_wei(eth_decimal)
    _get_store().set_per_tx_cap_wei(wei)
    click.echo(f"已更新 per_tx_cap = {eth_decimal} ETH ({wei} wei)")


@cmd_config.command("set-daily-cap", help="设置 ETH 日累计上限 (单位 ETH)。")
@click.argument("eth_decimal")
def cmd_config_set_daily_cap(eth_decimal: str) -> None:
    wei = _eth_to_wei(eth_decimal)
    _get_store().set_daily_cap_wei(wei)
    click.echo(f"已更新 daily_cap = {eth_decimal} ETH ({wei} wei)")


@cmd_config.command(
    "set-require-confirm",
    help="设置触发人工确认的 ETH 阈值 (单位 ETH)。",
)
@click.argument("eth_decimal")
def cmd_config_set_require_confirm(eth_decimal: str) -> None:
    wei = _eth_to_wei(eth_decimal)
    _get_store().set_require_confirmation_above_wei(wei)
    click.echo(f"已更新 require_confirmation_above = {eth_decimal} ETH ({wei} wei)")


@cmd_config.command("allow-recipient", help="把地址加入 recipient_allowlist。")
@click.argument("addr")
def cmd_config_allow_recipient(addr: str) -> None:
    try:
        checksum = to_checksum_address(addr)
    except ValueError as exc:
        raise click.BadParameter(f"非法地址: {addr!r}") from exc
    _get_store().add_recipient(checksum)
    click.echo(f"已添加收款人: {checksum}")


@cmd_config.command("allow-token", help="把 ERC-20 合约地址加入 token_allowlist。")
@click.argument("addr")
def cmd_config_allow_token(addr: str) -> None:
    try:
        checksum = to_checksum_address(addr)
    except ValueError as exc:
        raise click.BadParameter(f"非法地址: {addr!r}") from exc
    _get_store().add_token(checksum)
    click.echo(f"已添加代币: {checksum}")


@cmd_config.command(
    "set-erc20-cap",
    help="设置某 ERC-20 代币的单笔 (或 --daily 累计) 上限 (十进制金额)。",
)
@click.argument("token")
@click.argument("decimal_amount")
@click.option(
    "--daily",
    is_flag=True,
    default=False,
    help="设置日累计上限 (默认为单笔上限)。",
)
def cmd_config_set_erc20_cap(token: str, decimal_amount: str, daily: bool) -> None:
    try:
        checksum = to_checksum_address(token)
    except ValueError as exc:
        raise click.BadParameter(f"非法 token 地址: {token!r}") from exc
    # token 最小单位金额需要 decimals；但 CLI 层无 RPC 访问时，按用户提供的
    # 原始整数 base units 存储最稳（解析规则：若带小数点，按 18 decimals 兜底）。
    # 更精确的换算应由用户自行完成；这里接受整数字符串直接作为 base units。
    try:
        if "." in decimal_amount:
            # 兜底：按 18 decimals 处理（多数代币如 USDC/USDT 非 18，但这是
            # 一个下位保守默认；用户对精度敏感时请传整数 base units）。
            amount_base = int(Decimal(decimal_amount) * (10**18))
        else:
            amount_base = int(decimal_amount)
    except (InvalidOperation, ValueError) as exc:
        raise click.BadParameter(f"非法数量: {decimal_amount!r}") from exc

    store = _get_store()
    if daily:
        store.set_erc20_daily_cap(checksum, amount_base)
        click.echo(f"已更新 {checksum} 日累计上限 = {amount_base} (base units)")
    else:
        store.set_erc20_per_tx_cap(checksum, amount_base)
        click.echo(f"已更新 {checksum} 单笔上限 = {amount_base} (base units)")


# ================================================================= balance


@main.command("balance", help="查询 ETH 余额与白名单代币余额。")
def cmd_balance() -> None:
    """ETH 余额 + token_allowlist 中每个代币的余额。

    需要 ``AITE_RPC_URL``；keystore 以地址展示即可（无需私钥，免密码输入）。
    """
    home = _home_dir()
    ks_path = home / _KEYSTORE_FILE
    if not ks_path.exists():
        click.echo("未找到 keystore，请先 `aite init`。", err=True)
        sys.exit(1)

    # 从 keystore json 里读 address 字段（无需解密）
    try:
        blob = json.loads(ks_path.read_text(encoding="utf-8"))
        address = to_checksum_address(blob["address"])
    except (OSError, json.JSONDecodeError, KeyError, ValueError) as exc:
        click.echo(f"keystore 读失败: {exc}", err=True)
        sys.exit(1)

    # RPC：未设置 AITE_RPC_URL 时使用 PublicNode Sepolia 免费端点
    rpc = os.environ.get("AITE_RPC_URL", "https://ethereum-sepolia-rpc.publicnode.com")
    chain_id = int(os.environ.get("AITE_CHAIN_ID", "11155111"))
    try:
        chain = ChainClient(rpc_url=rpc, chain_id=chain_id)
    except AiteError as e:
        click.echo(f"RPC 连接失败: [{e.code}] {e.message}", err=True)
        sys.exit(1)

    eth_wei = chain.get_balance(address)
    click.echo(f"Address: {address}")
    click.echo(
        f"ETH: {Decimal(eth_wei) / Decimal(10**18)} ETH ({eth_wei} wei)"
    )
    cfg = _get_store().load()
    if not cfg.token_allowlist:
        click.echo("(token_allowlist 为空)")
        return
    for token in sorted(cfg.token_allowlist):
        try:
            bal = chain.get_erc20_balance(token, address)
            decimals = chain.get_erc20_decimals(token)
            symbol = chain.get_erc20_symbol(token)
            human = Decimal(bal) / Decimal(10**decimals)
            click.echo(f"{symbol} ({token}): {human} ({bal} base)")
        except Exception as e:  # noqa: BLE001 — 展示级别，逐 token 容错
            click.echo(f"{token}: 查询失败 {e}", err=True)


# ================================================================= chat (REPL)


class _VerboseDispatcher(ToolDispatcher):
    """ToolDispatcher 的 REPL 包装：每次 call 在终端打一行简报。

    简报一律脱敏：地址只显示首 6 末 4，hash 只显示首 10 末 6。
    """

    def call(self, name: str, args: dict, turn_id: str | None = None) -> dict:
        # 抽取一些常见字段用于简报
        to_short = _short_addr(args.get("to"))
        amount = args.get("amount_eth") or args.get("amount_token") or ""
        hint = ""
        if to_short != "<none>" and amount:
            hint = f" to={to_short} amount={amount}"
        elif to_short != "<none>":
            hint = f" to={to_short}"
        click.echo(f"[tool: {name}{hint}]", err=True)
        result = super().call(name, args, turn_id=turn_id)
        # 简要反馈 status / tx_hash
        if isinstance(result, dict):
            rec = result.get("record")
            if isinstance(rec, dict):
                status = rec.get("status")
                tx_hash = rec.get("tx_hash")
                click.echo(
                    f"[tool:  -> status={status} tx={_short_hash(tx_hash)}]",
                    err=True,
                )
            elif result.get("ok") is False:
                click.echo(
                    f"[tool:  -> error code={result.get('code')}]",
                    err=True,
                )
        return result


@main.command("chat", help="启动与 Aite Agent 的对话 REPL（主 demo 入口）。")
def cmd_chat() -> None:
    """主 demo：REPL 会话。

    启动顺序：
        1. 载 keystore（询问密码）
        2. 读 PolicyConfig
        3. 连 RPC (``AITE_RPC_URL``)
        4. 打开 AuditLog 并 **先** 校验 hash 链，链破则 exit 2
        5. 构造 PolicyEngine / Simulator / Signer / Dispatcher (verbose)
        6. 根据 ``AITE_LLM_PROVIDER`` 构造对应 LLMProvider（Anthropic / OpenAI）
           并校验 API key（缺失时 exit 3）
        7. 进入 REPL：`> ` 提示符，输入 exit/quit/Ctrl-C 退出
    """
    home = _home_dir()
    ks_path = home / _KEYSTORE_FILE
    if not ks_path.exists():
        click.echo("未找到 keystore，请先 `aite init`。", err=True)
        sys.exit(1)

    password = click.prompt("主密码", hide_input=True)
    try:
        ks = Keystore.load(ks_path, password)
    except AiteError as e:
        click.echo(f"keystore 载入失败: [{e.code}] {e.message}", err=True)
        sys.exit(1)

    cfg = _get_store().load()

    # RPC：未设置 AITE_RPC_URL 时使用 PublicNode Sepolia 免费端点
    rpc = os.environ.get("AITE_RPC_URL", "https://ethereum-sepolia-rpc.publicnode.com")
    chain_id = int(os.environ.get("AITE_CHAIN_ID", "11155111"))
    try:
        chain = ChainClient(rpc_url=rpc, chain_id=chain_id)
    except AiteError as e:
        click.echo(f"RPC 连接失败: [{e.code}] {e.message}", err=True)
        sys.exit(1)

    audit = AuditLog(home / _AUDIT_FILE)
    if not audit.verify_chain():
        click.echo("审计链校验失败：audit.jsonl 被篡改或损坏。", err=True)
        sys.exit(2)

    policy = PolicyEngine(cfg, audit)
    simulator = Simulator(chain)
    signer = Signer(ks, chain, policy, simulator, audit)
    dispatcher = _VerboseDispatcher(signer, chain, audit)

    # LLM provider 选择优先级：
    #   1) AITE_LLM_PROVIDER env 显式覆盖（anthropic / openai）
    #   2) 找到 .aite/config.json 且含 router.default → 用其指定的 provider + base_url
    #   3) 默认走 anthropic
    explicit = os.environ.get("AITE_LLM_PROVIDER", "").strip().lower()
    provider: LLMProvider
    model: str = ""

    if not explicit:
        # 尝试路由 config
        from aite.interfaces.llm_router import find_config, resolve
        cfg_path = find_config()
        if cfg_path is not None:
            try:
                alias = os.environ.get("AITE_ROUTE")  # 可选：别名切换
                resolved = resolve(cfg_path, alias=alias)
            except AiteError as e:
                click.echo(f"读取 {cfg_path} 失败：[{e.code}] {e.message}", err=True)
                sys.exit(3)
            try:
                if resolved.protocol == "openai":
                    import openai
                    oai_client: Any = openai.OpenAI(
                        api_key=resolved.api_key,
                        base_url=resolved.base_url,
                    )
                    provider = OpenAIProvider(client=oai_client, model=resolved.model)
                else:  # anthropic 协议（自定义 base_url 支持）
                    import anthropic
                    ant_kwargs: dict[str, Any] = {"api_key": resolved.api_key}
                    if resolved.base_url:
                        ant_kwargs["base_url"] = resolved.base_url
                    ant_client: Any = anthropic.Anthropic(**ant_kwargs)
                    provider = AnthropicProvider(client=ant_client, model=resolved.model)
                model = resolved.model
                click.echo(
                    f"已从 {cfg_path} 加载路由：provider={resolved.provider_name} "
                    f"protocol={resolved.protocol} model={resolved.model}"
                )
            except ImportError as e:
                click.echo(f"缺少 SDK：{e}", err=True)
                sys.exit(3)
            except Exception as e:  # noqa: BLE001
                click.echo(f"LLM client 初始化失败: {e}", err=True)
                sys.exit(3)
        else:
            # 无 config.json，回退到默认 anthropic
            explicit = "anthropic"

    # 若 config 路径已经完成 provider 构造（model 非空），跳过下方 explicit 分支
    if not model:
        provider_name = explicit  # 仅在显式模式使用
        if explicit == "anthropic":
            try:
                import anthropic
            except ImportError:
                click.echo("缺少 anthropic SDK，请 `pip install anthropic`。", err=True)
                sys.exit(3)
            if not os.environ.get("ANTHROPIC_API_KEY"):
                click.echo(
                    "错误：环境变量 ANTHROPIC_API_KEY 未设置；无法启动 chat。",
                    err=True,
                )
                sys.exit(3)
            try:
                ant_client_explicit: Any = anthropic.Anthropic()
            except Exception as e:  # noqa: BLE001
                click.echo(f"Anthropic client 初始化失败: {e}", err=True)
                sys.exit(3)
            model = os.environ.get("AITE_MODEL", "claude-sonnet-4-6")
            provider = AnthropicProvider(client=ant_client_explicit, model=model)
        elif provider_name == "openai":
            try:
                import openai
            except ImportError:
                click.echo("缺少 openai SDK，请 `pip install openai`。", err=True)
                sys.exit(3)
            if not os.environ.get("OPENAI_API_KEY"):
                click.echo(
                    "错误：环境变量 OPENAI_API_KEY 未设置；无法启动 chat。",
                    err=True,
                )
                sys.exit(3)
            try:
                oai_client_explicit: Any = openai.OpenAI()
            except Exception as e:  # noqa: BLE001
                click.echo(f"OpenAI client 初始化失败: {e}", err=True)
                sys.exit(3)
            model = os.environ.get("AITE_MODEL", "gpt-4o-mini")
            provider = OpenAIProvider(client=oai_client_explicit, model=model)
        else:
            click.echo(
                f"错误：未知 AITE_LLM_PROVIDER={provider_name!r}，支持 anthropic / openai。",
                err=True,
            )
            sys.exit(3)

    loop = AgentLoop(provider, dispatcher, model=model)

    click.echo(
        f"Aite chat 已就绪 (address={ks.address}, "
        f"provider={provider.name}, model={model})"
    )
    click.echo("输入 exit / quit / Ctrl-D 退出。")
    while True:
        try:
            user = click.prompt("> ", prompt_suffix="", type=str, default="",
                                show_default=False)
        except (click.Abort, EOFError):
            click.echo("\n再见。")
            break
        user = user.strip()
        if not user:
            continue
        if user in {"exit", "quit"}:
            click.echo("再见。")
            break
        try:
            reply = loop.chat(user)
        except KeyboardInterrupt:
            click.echo("\n[已中断]", err=True)
            continue
        except Exception as e:  # noqa: BLE001 — REPL 顶层兜底，不让单次错误杀掉会话
            click.echo(f"[Agent 调用失败] {e}", err=True)
            continue
        click.echo(reply)


# ================================================================= tx


@main.command("tx", help="查询 tx receipt (非阻塞, timeout=0)。")
@click.argument("tx_hash")
def cmd_tx(tx_hash: str) -> None:
    """查询单笔交易回执。

    非阻塞（timeout=0）：若尚未上链则打印 ``pending``，否则打印 status +
    gasUsed + blockNumber。
    """
    # RPC：未设置 AITE_RPC_URL 时使用 PublicNode Sepolia 免费端点
    rpc = os.environ.get("AITE_RPC_URL", "https://ethereum-sepolia-rpc.publicnode.com")
    chain_id = int(os.environ.get("AITE_CHAIN_ID", "11155111"))
    try:
        chain = ChainClient(rpc_url=rpc, chain_id=chain_id)
    except AiteError as e:
        click.echo(f"RPC 连接失败: [{e.code}] {e.message}", err=True)
        sys.exit(1)
    receipt = chain.wait_receipt(tx_hash, timeout=0)
    if receipt is None:
        click.echo(f"{tx_hash}: pending")
        return
    status_code = receipt.get("status")
    status = "confirmed" if status_code == 1 else "failed"
    click.echo(f"{tx_hash}: {status}")
    click.echo(f"  blockNumber = {receipt.get('blockNumber')}")
    click.echo(f"  gasUsed     = {receipt.get('gasUsed')}")


# ================================================================= audit group


@main.group("audit", help="审计日志相关操作。")
def cmd_audit() -> None:
    """审计日志子命令集合。"""


def _audit_path() -> Path:
    return _home_dir() / _AUDIT_FILE


@cmd_audit.command("tail", help="打印最近 N 条审计（脱敏）。")
@click.option(
    "-n",
    "--num",
    type=int,
    default=20,
    show_default=True,
    help="条数上限。",
)
def cmd_audit_tail(num: int) -> None:
    """尾部展示：每行一条，列格式：
    ``timestamp status turn_id[:8] code amount_eth to_short tx_hash_short``。
    """
    p = _audit_path()
    if not p.exists() or p.stat().st_size == 0:
        click.echo("(审计日志为空)")
        return

    lines = [ln for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]
    tail = lines[-num:] if num > 0 else lines
    for ln in tail:
        try:
            obj = json.loads(ln)
        except json.JSONDecodeError:
            click.echo(f"[损坏行] {ln[:80]}", err=True)
            continue
        ts = obj.get("timestamp", "?")
        status = obj.get("status", "?")
        turn = (obj.get("turn_id") or "")[:8]
        code = (obj.get("policy") or {}).get("code", "?")
        intent = obj.get("intent") or {}
        amount_base = intent.get("amount_base", 0)
        if intent.get("kind") == "eth":
            amount_disp = f"{Decimal(amount_base) / Decimal(10**18)}ETH"
        else:
            amount_disp = f"{amount_base}(base)"
        to_short = _short_addr(intent.get("to"))
        tx_short = _short_hash(obj.get("tx_hash"))
        click.echo(
            f"{ts} {status:<22} {turn} {code:<26} "
            f"{amount_disp:<14} {to_short:<16} {tx_short}"
        )


@cmd_audit.command("verify", help="校验审计哈希链；exit 0 表示完整。")
def cmd_audit_verify() -> None:
    """校验审计链。

    使用 ``AuditLog.verify_chain``：完整退出 0；破坏退出 1。
    """
    audit = AuditLog(_audit_path())
    ok = audit.verify_chain()
    if ok:
        click.echo("audit chain ok")
        sys.exit(0)
    click.echo("audit chain broken", err=True)
    sys.exit(1)


if __name__ == "__main__":  # pragma: no cover
    main()
