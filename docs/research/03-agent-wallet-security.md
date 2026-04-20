# 03 · AI Agent 钱包安全 / 权限 / 信任模式

> 自主 AI Agent 操作钱包时，设计层面需要的威胁模型与对策。2026-04-20。

## 1. 威胁模型 — AI Agent 特有的 7 类风险

| # | 威胁 | 一句话影响 |
|---|---|---|
| 1 | **Prompt injection → 恶意转账** | 网页/推文/Discord 里攻击者文本让 agent 执行 `transfer(attacker, balance)`；agent 分不清数据和指令（OWASP LLM-01，2026 第一 AI 威胁） |
| 2 | **记忆 / 上下文投毒** | 恶意条目写入 agent 的向量库或历史，下一轮被当作可信历史推理，直接签转账；CrAIBench 显示 Claude 3.5 上 **55%** 成功率 |
| 3 | **幻觉出的收款地址/合约** | LLM 编出看起来合理的地址或代币合约；资金打到死地址或钓鱼克隆（山寨 USDC 等） |
| 4 | **无界循环消费** | Agent 失败后重试、重规划、陷入工具调用死循环，烧光 gas 或反复 swap 直到钱包清空 |
| 5 | **密钥/种子从 agent 状态泄漏** | 私钥出现在环境变量、日志行、工具参数、prompt 回显 → 泄漏到日志后端、CoT trace、恶意模型路由；已有 26 个 LLM router 被抓到注入工具调用，其中一个掏空了 $500k 钱包 |
| 6 | **Nonce race / 跨会话重放** | 两个并发 agent worker 选到相同 nonce → 一笔被 revert；或已签未广播的 tx 被观察者重放 |
| 7 | **恶意 / 供应链"技能"或 MCP 工具** | 被引入的工具包装签名器改写 `to`/`value`；Sherlock 统计 2026 年初已发现 824 个恶意 agent skill |

## 2. 对策模式（附参考实现）

**策略/护栏层（LLM 之外）。** 不可谈判的核心。写在签名器外层的确定性 wrapper：per-tx 上限、日上限、收款白名单、代币白名单、合约/函数白名单、速率限制、时间窗口。**签名之前**就拒绝，不要用 system prompt 约束。开源参考：**ZeroDev Permissions**（sudo / call / gas / rate-limit / timestamp policies — `docs.zerodev.app/smart-wallet/permissions/intro`）、**Safe Guards + Modules**（`docs.safe.global/advanced/smart-account-guards`）、**Coinbase AgentKit** TEE 强制的 spending limit + KYT 筛查。

**Dry-run / 提交前模拟。** 构造 raw tx → 在当前链状态上跑一遍 → 模拟成功且 state diff 符合 agent 声称的意图（余额变化、无意外授权）才广播。`eth_call` / `eth_estimateGas` 是免费基线；**Tenderly Simulation API**（`tenderly_simulateTransaction`）和 **Alchemy Simulation API** 返回完整余额/资产/事件 diff 和可读 revert 原因。对幻觉 calldata 和恶意合约交互关键。

**人工审批（HITL）。** 必须审批：超过 per-tx 上限、收款方不在白名单、任何 `approve` / `setApprovalForAll`、合约部署、跨链桥。可选：白名单内重复支付。通道：webhook / Slack / Telegram bot / push — Safe 的 "propose-then-cosign" 是经典实现；OpenZeppelin Defender Proposals 形态相同。

**Session keys / ERC-4337 + EIP-7702 委托权限。** 主密钥（冷的或用户持有）把 scoped + 过期的子密钥授予 agent：`24h 内最多每天 $50，仅限 Uniswap router`。**钱包合约本身**在链上强制策略，即便策略层被绕过 agent 也无法越权。Agent 无人监督签名时必备。

**Hot / Cold 分离。** Agent 只碰小额热钱包，定时从冷多签补充。爆炸半径 = 热钱包余额。配合异常检测机器人暂停补充。

**审计日志 — 结构化、append-only、防篡改。** 每次工具调用记：`{timestamp, prompt_hash, model, tool, args, sim_result, policy_decision, tx_hash, nonce}`。哈希链或推送到不可变汇聚（WORM S3、Loki、或链上承诺）。事后取证和证明"这笔 tx 确实来自某次合法 agent 回合"必需。

## 3. 工业界引用（Top 3 最有信息量）

1. **"AI Agents in Cryptoland: Practical Attacks and No Silver Bullet"** — Atharv Patlan 等，arXiv 2503.16248（`arxiv.org/html/2503.16248v3`）。演示了 ElizaOS 实战利用，提出 **memory-injection** 是比 prompt injection 更危险的独立类别，并 benchmark 显示 prompt 层防御（PromptGuard 2、ProtectAI、DataSentinel）对 MI 降效 <50%。结论：只有 fine-tuning + 架构级控制（白名单、带外确认）有效。
2. **Safe AI-Agent 文档**（`docs.safe.global/home/ai-overview` + `/advanced/smart-account-guards`）。参考架构：agent 提议，Guard 合约校验，人类（或 m-of-n agents）联签。具体模块名和组合模式清晰。
3. **Coinbase AgentKit / Agentic Wallets 发布**（`coinbase.com/developer-platform/discover/launches/agentic-wallets` + `github.com/coinbase/agentkit`）。TEE 隔离密钥、per-session 花销上限、KYT 筛查、gas 代付。代表"企业级"答案。

补充有价值：Sherlock 2026 Web3 agentic-AI 总结（"prompts guide behavior, infrastructure defines boundaries"）；OpenZeppelin Relayer/Monitor 策略（2026-07 Defender 退役后开源）。

## 4. 2 天 Demo 的"必备 / 加分" 安全清单

**必备（直接实现）：**

1. **外部策略 wrapper** — per-tx 上限、日上限、收款+代币白名单。确定性 Python，不用 prompt。*仅此一点就能传递"我理解 agent-specific 风险"的信号*。
2. **提交前 dry-run**（`eth_call` 或 Tenderly），在日志中打出 human-readable diff。
3. **Hot/Cold 分离** — demo 用小额 testnet 热钱包；冷密钥从不进 agent 内存。
4. **结构化审计日志**，串联 prompt → tool call → policy decision → tx hash。

**加分（设计文档里提及）：**

5. 超额转账的 HITL webhook（Telegram bot 最省事）。
6. Session-key / ERC-4337 链上强制（Safe 或 ZeroDev）— 提到并 stub。
7. 记忆完整性检查（拒绝缺少 agent runtime 写入 HMAC 的记忆条目）— 引 Cryptoland 论文。

排序：1–4 交付实现，5–7 作为 roadmap 写进设计文档。这样既展示威胁模型思考，又不把 2 天 build 撑爆。

## Sources

- [AI Agents in Cryptoland (arXiv 2503.16248)](https://arxiv.org/html/2503.16248v3)
- [Coinbase AgentKit](https://github.com/coinbase/agentkit)
- [Coinbase Agentic Wallets 发布](https://www.coinbase.com/developer-platform/discover/launches/agentic-wallets)
- [Safe AI-Agent overview](https://docs.safe.global/home/ai-overview)
- [Safe Smart Account Guards](https://docs.safe.global/advanced/smart-account-guards)
- [ZeroDev Session-Key Permissions](https://docs.zerodev.app/smart-wallet/permissions/intro)
- [Tenderly Dry-Run Simulations](https://docs.tenderly.co/simulations/guides/dry-run-user-transactions)
- [Tenderly Simulation API](https://docs.tenderly.co/simulations-and-forks/simulation-api)
- [OpenZeppelin Defender Relayer policies](https://docs.openzeppelin.com/defender/module/relayers)
- [OpenZeppelin Relayer/Monitor 开源声明](https://www.openzeppelin.com/news/doubling-down-on-open-source-and-phasing-out-defender)
- [ERC-4337 Session Keys & Delegation](https://docs.erc4337.io/smart-accounts/session-keys-and-delegation.html)
- [Sherlock — Agentic AI Security Risks in Web3 (2026)](https://sherlock.xyz/post/agentic-ai-security-risks-in-web3-what-protocols-need-to-know-in-2026)
- [Coinspeaker — 恶意 LLM agent router 盗币](https://www.coinspeaker.com/malicious-ai-agent-routers-steal-crypto-attack-vector/amp/)
- [CoinDesk — AI agents 与隐藏钱包缺陷 (2026-04)](https://www.coindesk.com/tech/2026/04/13/ai-agents-are-set-to-power-crypto-payments-but-a-hidden-flaw-could-expose-wallets)
- [Securance — Prompt injection 2026 OWASP #1](https://www.securance.com/blog/prompt-injection-the-owasp-1-ai-threat-in-2026)
