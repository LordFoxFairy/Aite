# AI 协作记录

作业要求如果借助 AI 完成，需要说明协作过程。本文记录本项目实际使用 Claude Code + subagent 的方式。

## 背景

我的 Python 经验够用，但区块链基础几乎为零。两天时间要交代码 + 设计文档 + 画像分析，纯靠自学来不及。因此整个项目围绕 AI 协作组织：我负责方向和取舍，AI 负责调研、设计、编码、评审。

## 工具

- **Claude Code**（主 agent + 对话主线）
- **Subagents**（通过 `Agent` tool 派发的并行子任务，各自独立上下文）
- **git worktrees**（给并行 subagent 隔离工作目录）
- **superpowers skills**：`brainstorming`、`writing-plans`、`subagent-driven-development`

## 流程

### 1. 调研

三个 subagent 并行调研，各写一份 markdown 放到 `docs/research/`：

- `01-blockchain-wallet-primer.md`：区块链/钱包基础 + 最小 Python 栈 + 2026 可用水龙头
- `02-ai-wallet-landscape.md`：GitHub 上 AI agent 钱包 / MCP server 生态
- `03-agent-wallet-security.md`：AI agent 钱包的威胁模型与对策

要求每份调研必须用 WebSearch/WebFetch 拿当下的官方文档或高星 GitHub，不能用过时信息。大约 20 分钟产出三份。

### 2. 设计

调用 `brainstorming` skill 过了几轮澄清，确定范围：

- 独立运行的 Python 包，内置 agent，不依赖外部 MCP 客户端
- Sepolia 测试网，单热钱包 + 加密 keystore
- 核心不变量：Signer 唯一事务出口 / 策略层用确定性代码不用 prompt / 审计 append-only hash-chain
- ERC-4337 智能账户、HITL webhook 进 roadmap，代码不做

产出 spec `docs/specs/2026-04-20-ai-agent-wallet-design.md`，约 600 行。

设计阶段关键动作：**让 `spec-document-reviewer` subagent 审查，连审三轮。** 三轮各发现一批 blocker：

- 第一轮：`dry_run` 语义和 `Signer.execute` 签名不一致；confirmation token 的生成、TTL、intent 绑定没定义；审计并发锁没交代；policy 聚合和 audit append 之间有竞态
- 第二轮：`prev_status_entry_hash` 字段在描述里出现但 dataclass 没有；`amount_wei` 和 `amount_base` 术语混用；`turn_id` 在确认重提时怎么传没说；token hash 存在 TxRecord 哪个字段没指明
- 第三轮：一些 raw vs hashed token 的落盘约定需要明确化

这些问题如果直接进实现，单测阶段会集中暴露，返工成本高。在 spec 层修只是改几行字。

### 3. 计划

调用 `writing-plans` skill 把 spec 拆成 5 个 chunk、每 chunk 若干原子 task，每 task 按 5 步 TDD（失败测试 → 失败 → 实现 → 通过 → commit）。产出 `docs/plans/2026-04-20-aite-implementation.md`，约 1900 行。

`plan-document-reviewer` 发现一个具体 bug：我在 policy 测试里把 `per_tx_cap` 设成 `0.1 ETH`、`daily_cap` 设成 `0.5 ETH`，但测试里的 intent 金额是 `0.2 ETH`。这个金额会先被 per_tx 检查拦下，根本走不到 daily 路径，所以断言 `DAILY_CAP_EXCEEDED` 永远不会满足。

### 4. 实现

Chunk 1（基础契约 types + errors）串行单线完成。从 Chunk 2 起用 git worktree 分身并行：

```
main
├── worktrees/wallet   ── subagent
├── worktrees/chain    ── subagent
└── worktrees/audit    ── subagent
```

三个 subagent 同时跑，互不冲突；主 agent 等它们全部完成后 octopus merge 到 main，再进入下一轮。

每个 subagent 的 prompt 规格固定：

- 工作目录的绝对路径、起点 commit hash
- 可用模块清单 + 禁止修改的模块
- Commit 消息格式（单行 Conventional Commits，禁止 `Co-Authored-By` / trailer / 多行 body）
- 日志约束（中文 docstring、敏感字段脱敏）
- 质量门禁（pytest 通过数和 ruff 必须 clean）

所有 subagent 每完成一个 task，主 agent 接手合并。

### 5. 审查

关键节点派 `superpowers:code-reviewer` 审查已合并代码。在 Chunks 1-3 之后发现两个真实 blocker：

- **`chain.send_raw` 双 `0x` 前缀**：web3.py v7 返回 `HexBytes`，其 `.hex()` 已含 `0x`；原代码 `"0x" + h.hex()` 会产出 `"0x0xab..."`。单测用普通 `bytes` 模拟，`.hex()` 不带前缀，所以测试 PASS 了 bug 没抓到。修复后加了一个 `HexBytes` 版本的回归测试。
- **`AuditLog._read_last_entry_hash` 只读 4KB 尾部**：如果某条 JSONL 记录超过 4KB（比如 policy.details 字段变复杂、revert 字符串较长），`splitlines()[-1]` 会返回被截断的半行，`json.loads` 抛错或者更糟——拿到错误的 `prev_hash`，整条链断裂。改成按窗口递增读取到包含换行为止。

### 6. 扩展

完工后又做了两轮扩展：

- 加 `LLMProvider` 抽象 + `AnthropicProvider` + `OpenAIProvider`，通过 `AITE_LLM_PROVIDER` 环境变量切换
- 加 `llm_router` 模块读取 `.aite/config.json` 的 providers + router.default，支持自定义 base_url（便于使用 OpenAI 协议的中国云端点）
- 自动检测项目内 `./.aite/` 作为 home 目录，避免全局 `~/.aite` 和项目 config 分家

## 碰到的实际问题

### Sandbox 限制

最开始把 git worktree 建在 `/tmp/aite-*`，结果 subagent 的沙箱限制只允许访问主项目目录的子树，所有三个 subagent 都 `BLOCKED`。换成 `worktrees/` 放项目内（加进 `.gitignore`）解决。

### Subagent 不能 commit

Subagent 的 sandbox 拒绝所有 `git` 操作。后来每个 subagent 的 prompt 里都明写"如果 git 被拒，留未 commit 的文件，主 agent 会接手"。这样 subagent 不会在那里反复尝试 `dangerouslyDisableSandbox`。

### 主密码的交互

`aite chat` 需要解锁 keystore，只能通过 stdin 交互读取密码。这意味着 subagent 无法真实模拟完整 chat 流程的端到端测试，只能用独立脚本（`tmp/e2e_demo.py`）绕开密码提示跑自动化 E2E。

## Memory 偏好

Claude Code 的 memory 系统把几条项目偏好写进去后，每个新 subagent 都自动遵守，不用每次重申：

- Commit 消息单行 Conventional Commits，禁止 `Co-Authored-By`
- 任何 `.md` 文档不 `git add`（除非我明确要求某份文档入库）
- Python 注释和 docstring 用中文，标识符和 commit 消息保持英文
- 关键模块要有结构化日志，敏感字段脱敏
- 项目范围内全自主执行，不中途请示
- 设计按轻量 DDD 分层

## 交付

- 代码：`src/aite/` 17 个 Python 文件
- 测试：`tests/` 共 130+ 条（单元 + 集成 + e2e）
- 设计与规划：`docs/specs/`、`docs/plans/`、`docs/research/`（本地，未入 git）
- 面向面试的文档：`README.md`、`docs/AI协作过程.md`、`docs/产品需求.md`（入 git）
- Git 历史：30+ 单行 Conventional Commits，chunk 边界清晰

## 小结

AI 对这次项目最有价值的贡献是**并行产能**（三个 subagent 同时调研）和**严格执行**（TDD 步骤、spec/code review 不会偷懒）。对面试场景和技术取舍的判断仍然必须由人做——AI 可以列出 2-3 个方向并说清楚取舍，但选哪个、为什么选，需要人类对上下文的理解。
