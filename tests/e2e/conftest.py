"""e2e 测试专用 conftest：默认 deselect slow 用例。

只有显式 `pytest -m slow` 时才会收集/运行 e2e 真网络测试，
从而保证 `uv run pytest tests/e2e -q` 默认报 deselected。
"""
from __future__ import annotations

import pytest


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """没有显式 `-m slow` 时，把 slow 用例从运行列表中剔除。"""
    markexpr = config.getoption("-m", default="") or ""
    # 用户已显式用 `-m` 选中（包含 slow），就尊重原样
    if "slow" in markexpr:
        return
    remaining: list[pytest.Item] = []
    deselected: list[pytest.Item] = []
    for item in items:
        if item.get_closest_marker("slow") is not None:
            deselected.append(item)
        else:
            remaining.append(item)
    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = remaining
