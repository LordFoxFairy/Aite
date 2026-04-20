"""CLI smoke tests。

CLI 是 presentation 层且绝大多数命令需要 RPC / 密码 / Anthropic 真服务，
单元测试只覆盖 ``--help`` 子命令注册与基本可达性。
"""
from __future__ import annotations

from click.testing import CliRunner

from aite.interfaces.cli import main


def test_main_help_lists_all_subcommands():
    """`aite --help` 必须列出所有注册的子命令。"""
    runner = CliRunner()
    result = runner.invoke(main, ["--help"])
    assert result.exit_code == 0, result.output
    for name in ("init", "config", "balance", "chat", "tx", "audit"):
        assert name in result.output


def test_init_help_runs_ok():
    """`aite init --help` 返回 0 并提到关键 flag。"""
    runner = CliRunner()
    result = runner.invoke(main, ["init", "--help"])
    assert result.exit_code == 0, result.output
    assert "--import-from-env" in result.output


def test_config_help_lists_subcommands():
    """`aite config --help` 必须展示子命令列表。"""
    runner = CliRunner()
    result = runner.invoke(main, ["config", "--help"])
    assert result.exit_code == 0, result.output
    for name in (
        "show",
        "set-cap-per-tx",
        "set-daily-cap",
        "set-require-confirm",
        "allow-recipient",
        "allow-token",
        "set-erc20-cap",
    ):
        assert name in result.output


def test_balance_help_runs_ok():
    """`aite balance --help` 返回 0。"""
    runner = CliRunner()
    result = runner.invoke(main, ["balance", "--help"])
    assert result.exit_code == 0, result.output
    # help 文本中必须包含命令描述
    assert "ETH" in result.output or "余额" in result.output


def test_audit_help_lists_subcommands():
    """`aite audit --help` 列出 tail / verify。"""
    runner = CliRunner()
    result = runner.invoke(main, ["audit", "--help"])
    assert result.exit_code == 0, result.output
    assert "tail" in result.output
    assert "verify" in result.output


def test_tx_help_runs_ok():
    """`aite tx --help` 返回 0 并提到 tx_hash 参数。"""
    runner = CliRunner()
    result = runner.invoke(main, ["tx", "--help"])
    assert result.exit_code == 0, result.output
    assert "TX_HASH" in result.output or "tx_hash" in result.output
