# 02 · AI Agent 钱包生态调研（GitHub Landscape）

> 已存在方案的梳理，用于借鉴模式 + 找差异化。2026-04-20。

## 1. AI-Agent 原生的钱包项目（活跃维护）

筛选条件：近 12 个月有 commit，有星标。

| # | 项目 | URL | Stars | 语言 | 一句话 | 可借鉴点 |
|---|---|---|---|---|---|---|
| 1 | **Coinbase AgentKit** | https://github.com/coinbase/agentkit | ~1.2k | TS + Python（双 monorepo） | 框架无关工具包，让任意 AI agent 获得 CDP 托管钱包 + 链上 action providers 目录 | Action-provider 模式（工具是带 schema + `invoke` 的可插拔类）；钱包 provider 抽象（Coinbase/Privy/Viem） |
| 2 | **GOAT SDK** (`goat-sdk/goat`) | https://github.com/goat-sdk/goat | ~980 | TS 主 / Python 次 | "Great Onchain Agent Toolkit"，200+ 链上工具，可插到 Vercel AI / LangChain / LlamaIndex / MCP | 插件注册表 + 框架适配器；核心极小，按需装 |
| 3 | **thirdweb AI** | https://github.com/thirdweb-dev/ai | ~20 | **Python 100%** | Python SDK 把 thirdweb Insight/Engine/Storage/Nebula 暴露给 OpenAI/LangChain/AgentKit/GOAT | 干净的 Python 工具包装；schema-first 工具设计参考 |
| 4 | **Armor Crypto MCP** | https://github.com/armorwallet/armor-crypto-mcp | ~184 | **Python 99%** | Python MCP server，提供钱包分组、DCA、限价单、质押，目前 Solana 为主 | Pythonic MCP server 结构；定时/限价单这种罕见能力参考 |
| 5 | **mcpdotdirect/evm-mcp-server** | https://github.com/mcpdotdirect/evm-mcp-server | ~373 | TS | MCP server，25 个工具覆盖 60+ EVM 链（转账、ERC-20、ENS、签名、multicall） | 工具表分类（Wallet/Network/ENS/Data/Token/Contract/NFT/Signing）是最干净的参考 |
| 6 | **lambdaclass/eth-agent** | https://github.com/lambdaclass/eth-agent | ~10（2026-01 新） | TS | "最简单、最安全"的 AI-agent EVM 库，**内置 spending limits + 人工审批 + session keys** | 最强安全原语集（详见 §4） |
| 7 | **Safe{Core} SDK** | https://github.com/safe-global/safe-core-sdk | 多 k | TS | 智能账户 SDK，ERC-4337 + Safe4337Module，session keys，社交恢复 | ERC-4337 / session-key 语义的参考 |
| 8 | **MetaMask Delegation Toolkit / ERC-7715** | https://github.com/MetaMask/templated-gator-7715 | — | TS | `wallet_grantPermissions` 模板：给 agent 授予带额度+时限的 scoped 权限 | 权限请求 schema（金额上限+时长+目标合约）是可复用的 policy DSL |

（Biconomy `bcnmy/sdk` 也相关但只 TS 且非 agent-specific，略。）

## 2. Ethereum / Crypto MCP Server（当下存在的）

来源：`royyannick/awesome-blockchain-mcps` + 直接仓库核查。

| Server | URL | 语言 | 工具面 |
|---|---|---|---|
| mcpdotdirect/evm-mcp-server | 上表 | **TS** | 25 工具：`get_wallet_address`, `get_balance`, `transfer_native/erc20`, `approve_token_spending`, `read/write_contract`, `sign_message`, `sign_typed_data`, ENS, multicall |
| crazyrabbitLTC/mcp-ethers-server | https://github.com/crazyrabbitLTC/mcp-ethers-server | TS | 40+ 工具；"prepare→sign→send" 分离，密钥不留在 server |
| crazyrabbitLTC/mcp-etherscan-server | https://github.com/crazyrabbitLTC/mcp-etherscan-server | TS | 只读：余额、交易历史、ERC-20 转账、ABI、gas、ENS |
| dcSpark/mcp-cryptowallet-evm | https://github.com/dcSpark/mcp-cryptowallet-evm | TS | 创建/导入、签名、发送、EIP-712 |
| zhangzhongnan928/mcp-evm-signer | https://github.com/zhangzhongnan928/mcp-evm-signer | TS | 密钥管理 + 通过 Infura 部署合约 |
| zhangzhongnan928/mcp-blockchain-server | https://github.com/zhangzhongnan928/mcp-blockchain-server | TS | **只做 tx 预构造**，签名外包给独立 Web DApp（安全姿态好） |
| kukapay/wallet-generator-mcp | https://github.com/kukapay/wallet-generator-mcp | TS | 批量生成 1–100 个 EVM 钱包 |
| **armorwallet/armor-crypto-mcp** | 上表 | **Python** | 钱包、swap、DCA、限价、质押 |
| strangelove-ventures/web3-mcp | https://github.com/strangelove-ventures/web3-mcp | TS | 多链（ETH/SOL/ADA/BTC）余额+交易 |
| tatumio/blockchain-mcp | https://github.com/tatumio/blockchain-mcp | TS | 130+ 链读写 |

**关键观察：** 生态压倒性是 **TypeScript**。只有两个像样的 Python MCP（Armor、部分 thirdweb）。**打磨好的 Python MCP wallet server 本身就是空白位**。

## 3. "AI 原生"钱包的共同设计模式

1. **Prepare → Approve → Sign → Send 四段分离。** 工具返回未签名 tx 对象；签名走另一个人可见步骤。例：`zhangzhongnan928/mcp-blockchain-server`（签名在 DApp 里）、`crazyrabbitLTC/mcp-ethers-server`（prepare/send 分开）。
2. **每工具额度 + 日/时窗限制。** 带结构化错误码（`DAILY_LIMIT_EXCEEDED`）方便 LLM 推理。例：`lambdaclass/eth-agent`（`{perTransaction, perHour, perDay}`，CONSERVATIVE/BALANCED/AGGRESSIVE 预设）；ERC-7715 `wallet_grantPermissions` 规范。
3. **阈值以上触发人工审批。** 异步 `onApprovalRequired(tx)` 回调。例：`lambdaclass/eth-agent`，MetaMask Gator CLI w/ ERC-7715。
4. **Session keys / 委托密钥（ERC-4337 + ERC-7710/7715）。** 短期、scoped 的子密钥，含 maxValue 和 validUntil，让 agent 无法越权。例：Safe{Core} SDK、MetaMask Delegation Toolkit、`lambdaclass/eth-agent` session-manager。
5. **框架无关的工具 schema。** 同一份工具定义通过薄适配器导出到 Anthropic tool-use / OpenAI function-calling / LangChain / MCP。例：AgentKit、GOAT、eth-agent。

（次级：审计日志普遍欠缺 — `L1AD/agent-spending-controls` 曾声称有审计链，但现已 404；**这是一个差异化机会**。）

## 4. 推荐的"北极星"参考：`lambdaclass/eth-agent`

**为什么它是 2 天 Python 实现的最佳对标：**

- **唯一同时具备 4 项安全原语且活跃维护**（v0.2.0，2026-01）：per-tx + 时间窗口额度、人工审批回调、ERC-4337 session keys、框架无关工具 schema。
- 表面极小（4 类 18 个工具：Transfers/Balances/Swaps/Bridges），**两天可完整复刻**；AgentKit、GOAT 过大。
- 错误模型（`ok`/`error` 结果类型 + 结构化错误码）直接可翻译为 Python（`dataclass` / `TypedDict`）。
- 人类可读金额抽象（LLM 看不到 wei 数学）是具体可抄的 UX 点。
- 唯一 caveat：它是 TypeScript。**我们的差异化 = "Python 版本 + 真正的审计日志 + 开箱即用的 MCP server"** — 这是目前没有仓库真正做好的空白。把 eth-agent 的安全模型 + `mcpdotdirect/evm-mcp-server` 的工具分类法结合，就是一个站得住的设计。

## Sources

- [coinbase/agentkit](https://github.com/coinbase/agentkit)
- [goat-sdk/goat](https://github.com/goat-sdk/goat)
- [thirdweb-dev/ai](https://github.com/thirdweb-dev/ai)
- [mcpdotdirect/evm-mcp-server](https://github.com/mcpdotdirect/evm-mcp-server)
- [lambdaclass/eth-agent](https://github.com/lambdaclass/eth-agent)
- [armorwallet/armor-crypto-mcp](https://github.com/armorwallet/armor-crypto-mcp)
- [dcSpark/mcp-cryptowallet-evm](https://github.com/dcSpark/mcp-cryptowallet-evm)
- [crazyrabbitLTC/mcp-ethers-server](https://github.com/crazyrabbitLTC/mcp-ethers-server)
- [royyannick/awesome-blockchain-mcps](https://github.com/royyannick/awesome-blockchain-mcps)
- [safe-global/safe-core-sdk](https://github.com/safe-global/safe-core-sdk)
- [MetaMask/templated-gator-7715](https://github.com/MetaMask/templated-gator-7715)
- [ERC-7715 spec](https://eips.ethereum.org/EIPS/eip-7715)
- [Coinbase Agentic Wallets 发布](https://www.coinbase.com/developer-platform/discover/launches/agentic-wallets)
- [Ancilar: ERC-4337 + EIP-7702 for AI agent wallets](https://www.ancilar.com/knowledge-hub/blogs/ai-agent-wallet-erc-4337-eip-7702)
