# 证据契约

## 状态标签

| 标签 | 含义 | 最低证据 |
|---|---|---|
| `observed` | 从官方接口读到的事实 | 原始 JSON/截图 + 时间戳 |
| `locally-verified` | 离线脚本或计算结果 | 脚本输出 + 输入哈希 |
| `closed-loop` | 实板写入后回读一致 | 写入回执 + fresh readback + `saved:true` + reload 后回读 |
| `signed-off` | 负责人已确认 | 明确书面确认，注明范围 |

## PASS 判据

一条 PASS 必须包含：结论、状态标签、证据相对路径、生成时间。缺一项不算 PASS。

## 失败处理

失败、超时、部分成功、未知一律保留原文，标 `blocked` 或 `UNKNOWN`。禁止改写原始观测来让结果好看。
