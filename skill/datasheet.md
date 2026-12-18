# 手册取证门禁

- 锁定完整 MPN、后缀、封装变体、文档版本与总页数。
- 逐脚建表：pinNumber、pinName、ioType、absMaxV、operatingRange、externalRequirement。
- 区分 `nc`（允许悬空）、`dnc`（必须悬空）、`required_ext`（必须外围）。
- 分离各电源域；标出内部稳压输出，禁止外部反灌。
- 提取必配外围与公式，注明页码和适用条件。
- 提取 PCB 硬约束：高 di/dt 环路、Kelvin 对、敏感节点、散热焊盘、地分割。
- 冲突与未决项写入工程 `decision.md`，标 `S2_REQUIRED` 或 `UNKNOWN`，不替负责人裁决。
