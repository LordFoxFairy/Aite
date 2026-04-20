# 01 · Blockchain / Wallet 入门速成 + 最小 Python 技术栈

> 给零区块链基础的 Python 开发者。2026-04-20 调研整理。

## 1. 平实语言入门

**以太坊钱包（Ethereum wallet）。** 钱包不是文件也不是账户，本质就是一个**私钥**（256 位随机数）。由私钥确定性推导出**公钥**，再从公钥推导出 20 字节**地址**（`0xAbC...123`）。地址公开，私钥保密，私钥是花地址上资金的唯一凭据。"创建钱包" = 生成 32 个随机字节。

**测试网 vs 主网，为什么用 Sepolia。** 主网是真钱，测试网是平行网络，ETH 由水龙头免费发。**Sepolia**（链 ID `11155111`）是 2026 年推荐的通用测试网，稳定便宜，水龙头支持最好。Holesky 已退役，Hoodi 是验证者测试专用。Agent demo 用 Sepolia。

**交易（Transaction）。** 一条签名消息："从地址 A 向地址 B 发 X wei（或带 data 调合约）"。字段：`to`, `value`, `data`, `nonce`, `chainId`, gas 字段。

**Gas。** 计算资源的价格。EIP-1559 之后设两个字段：`maxFeePerGas`（你愿意付的上限）和 `maxPriorityFeePerGas`（给验证者的小费）。总成本 ≈ `gas_used × effective_gas_price`。Sepolia 上 gas 虽然免费（无美元价值），仍需要测试 ETH 支付。

**Nonce。** 发送方的自增计数器，从 0 开始，每发一笔 +1。用于防重放和定序。5 号没上链前发 6 号，6 号会在内存池等到 5 号先确认。

**代码中"签名交易"的含义。** 构造交易 dict → RLP 编码 → keccak256 哈希 → 用私钥做 ECDSA(secp256k1) 签名 `(v, r, s)`。`eth-account` 一行搞定：`Account.sign_transaction(tx_dict, private_key)` 返回 `SignedTransaction`，其 `.raw_transaction` 就是通过 `eth_sendRawTransaction` 广播的 hex。私钥从不发给节点。

## 2. 最小 Python 技术栈（2026 年当下）

**推荐：`web3.py` v7 + `eth-account`。** web3.py 7.15.0（2026-04-02）为当前稳定版，v8 处于 beta；eth-account 0.13.7 作为依赖随装。两者组合仍是标准方案，无替代。

```bash
python -m venv .venv && source .venv/bin/activate
pip install "web3>=7,<8" python-dotenv
```

**约 20 行可运行示例**（v7 改为 snake_case：`signed.raw_transaction`，不是 `rawTransaction`）：

```python
from web3 import Web3
from eth_account import Account

w3 = Web3(Web3.HTTPProvider("https://ethereum-sepolia-rpc.publicnode.com"))
assert w3.is_connected()

acct = Account.create()  # 生成新账户
print("address:", acct.address, "pk:", acct.key.hex())
# 去水龙头领测试 ETH 到 acct.address 后：

bal = w3.eth.get_balance(acct.address)
tx = {
    "to": "0x0000000000000000000000000000000000000000",
    "value": w3.to_wei(0.0001, "ether"),
    "nonce": w3.eth.get_transaction_count(acct.address),
    "chainId": 11155111,
    "maxFeePerGas": w3.to_wei(30, "gwei"),
    "maxPriorityFeePerGas": w3.to_wei(2, "gwei"),
    "gas": 21000,
    "type": 2,
}
signed = Account.sign_transaction(tx, acct.key)
tx_hash = w3.eth.send_raw_transaction(signed.raw_transaction)
print(w3.eth.wait_for_transaction_receipt(tx_hash))
```

**Sepolia 可用水龙头（2026-04）：**

- [Google Cloud Web3 Faucet](https://cloud.google.com/application/web3/faucet/ethereum/sepolia) — Gmail 登录，最快。
- [Alchemy Faucet](https://www.alchemy.com/faucets/ethereum-sepolia) — 免费注册，0.05 ETH/天。
- [QuickNode Faucet](https://faucet.quicknode.com/ethereum/sepolia) — 12h 一次。
- [Chainlink Faucet](https://faucets.chain.link/sepolia) — WalletConnect。
- [PoW Faucet (pk910)](https://sepolia-faucet.pk910.de) — 浏览器算力挖矿，无 KYC，最慢但最稳。

## 3. 起步清单（fresh venv → 首笔 testnet tx）

1. `python -m venv .venv && source .venv/bin/activate`
2. `pip install "web3>=7,<8" python-dotenv`
3. 选 RPC：起步用 PublicNode `https://ethereum-sepolia-rpc.publicnode.com`（无 key，有限速）；遇 429 再换 [Alchemy 免费档](https://www.alchemy.com/chain-connect/endpoints/rpc-sepolia-sepolia)（`https://eth-sepolia.g.alchemy.com/v2/KEY`，300M CU/月）。
4. `Account.create()` 生成账户，打印 address+pk，存到 `.env`（永不提交到 git）。
5. Google Cloud 或 Alchemy faucet 领测试 ETH。
6. `w3.eth.get_balance(addr)` 确认余额 > 0。
7. 构造 tx dict → `Account.sign_transaction` → `send_raw_transaction`。
8. 到 [sepolia.etherscan.io](https://sepolia.etherscan.io) 上查链上记录。

## 4. 新手会踩的坑（Top 5）

1. **`rawTransaction` vs `raw_transaction`。** StackOverflow 上大量 v6 之前的 camelCase 示例；v7 全面改成 snake_case（`get_transaction_count`, `to_wei`, `send_raw_transaction`, `signed.raw_transaction`）。查 [v7 migration guide](https://web3py.readthedocs.io/en/stable/migration.html)。
2. **忘记 `chainId`。** 不加会被拒，主网情况下签名可被跨链重放。Sepolia 必须 `11155111`。
3. **Nonce 脱节。** `get_transaction_count(addr)` 默认返回**已上链**数量；连续发多笔时传 `"pending"`，否则第二笔会和第一笔撞 nonce。
4. **Gas 估算。** 纯 ETH 转账永远是 21000。合约调用用 `estimate_gas` 并加 20% 余量。
5. **单位：wei / ether / hex。** 金额单位 wei（1 ETH = 10^18 wei），Python int 处理。用 `w3.to_wei(0.01, "ether")` 和 `w3.from_wei(bal, "ether")`。JSON-RPC 层返回 hex 字符串，web3.py 多数帮你规范化了。私钥 hex 串要当 AWS root key 处置，从不打印、从不进日志、从不入 git。

## Sources

- [web3.py 7.15.0 docs (Accounts)](https://web3py.readthedocs.io/en/stable/web3.eth.account.html)
- [web3.py v7 Migration Guide](https://web3py.readthedocs.io/en/stable/migration.html)
- [web3.py v7 Release Announcement](https://snakecharmers.ethereum.org/web3-py-v7-release-announcement/)
- [web3.py on PyPI](https://pypi.org/project/web3/)
- [eth-account on PyPI](https://pypi.org/project/eth-account/)
- [QuickNode EIP-1559 Python guide](https://www.quicknode.com/guides/ethereum-development/transactions/how-to-send-transactions-on-ethereum-using-python)
- [MetaMask/Infura Python EIP-1559 tutorial](https://support.metamask.io/develop/building-with-infura/python/how-to-send-eip1559-transactions)
- [eth-clients/sepolia](https://github.com/eth-clients/sepolia)
- [Alchemy Sepolia Faucet](https://www.alchemy.com/faucets/ethereum-sepolia)
- [Google Cloud Sepolia Faucet](https://cloud.google.com/application/web3/faucet/ethereum/sepolia)
- [Chainlink Faucets](https://faucets.chain.link/sepolia)
- [QuickNode Sepolia Faucet](https://faucet.quicknode.com/ethereum/sepolia)
- [Ghost blog: Top 5 Sepolia faucets 2026](https://blog.ghostchain.io/top-5-ethereum-sepolia-faucets/)
- [dRPC Sepolia endpoints](https://drpc.org/chainlist/ethereum-sepolia-rpc)
- [PublicNode Sepolia RPC](https://ethereum-sepolia-rpc.publicnode.com/)
