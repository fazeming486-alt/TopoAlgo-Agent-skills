# Agent 拓扑分解与算法选择指南

电路组合千千万万，**不要为具体芯片型号（如 LT3042、TLV76701、STM32F103 等）编写专用硬编码算法**。本套件通过 **6 个正交结构原语** + `analyze` 自动结构顾问 `topologyAdvice` 覆盖任意未知器件：

## 1. 六大通用算法原语及适用边界

| 算法 | 对应模块 | 适用拓扑边界（不依赖具体型号） | 典型电路 |
| :--- | :--- | :--- | :--- |
| `fanout_ic` | `fanout_zone.py` | **通用主力**：高引脚 IC、`>=8` 脚多功能 LDO/PMIC（含 `SET`/`ILIM`/`PGFB`/`NR`/`SS`/`FB` 等多支路）、排针/连接器、带晶振与多跳 LED 串联外设的主控 | STM32、ESP32、**LT3042**、**TLV76701**、SWD/Type-C 接口 |
| `power_ldo` | `power_ldo.py` | **`<= 6` 脚紧凑型线性稳压器**：仅含 `VIN`/`VOUT`/`GND`/`ADJ`/`EN`/`BYP`，支持左右双 `VOUT` 与 `ADJ` 分压柱 | AMS1117、XC6206、ME6211、LM1117-ADJ |
| `power_train` | `motifs.py` | **集成开关电源（Buck/Boost）**：单芯片含 `SW`/`LX`/`PH` + 储能电感 + `FB` 分压反馈 | DC-DC 降压模块 |
| `half_bridge` | `power_bridge.py` | **分立半桥/驱动功率级**：驱动芯片 + 高低侧两颗开关管（含 Kelvin `SK`）+ 自举二极管/电容 + 输出 LC | EG2104 + 双 GaN/MOSFET 半桥 |
| `series_chain` / `parallel_bank` / `sp_cascade` | `series_parallel.py` | **纯无源串并联网络**：串联限流/分压链、多电容并联阵、或分压+滤波混合梯形网络 | 采样电阻分压+RC滤波、去耦阵列 |
| `inverting` | `structures.py` | **模拟运放闭环**：含反相输入、求和点与并联反馈网络 | 多级反相放大与积分/滤波 |

## 2. Agent 决策标准工作流

1. **先实测未知器件再构图**：
   对库内缺失或仅数字引脚的陌生料号，先执行 `measure` 写入 `parts.json`（只操作隔离草稿页并自动清场）。
2. **用最小语义定义模块，绝不写死坐标**：
   - 在 `circuit.json` 中只写 `rails`、`parts`，以及清晰的模块边界（大系统推荐按功能写 `zones` + `interfaces`：如 `3V3稳压`、`STM32最小系统`、`SWD接口`、`GaN半桥`、`输出采样`）。
   - **同芯片专属外围必须和核心留在同一 `zone`**，并全部使用 `$xxx` 匿名网串联；跨模块/跨页交互信号（如 `PWM_IN`、`HB_SD`、`SWDIO`）使用实名网络并放入 `interfaces`。
   - 当遇到引脚名仅纯数字或非标准命名（例如功率 FET 引脚仅 `'1'..'10'`）时，在 `semantics.<ref>` 补全 `category` 与 `pinRoles`（如 `{D, S, SK, G}`），无需改写 Python 代码。
3. **运行 `analyze` 阅读 `topologyAdvice`**：
   - 检查 `analysis.json` 中的 `topologyAdvice.zoneAdvice` 与 `globalHints`：
     - 确认是否有器件识别为 `unknown`（需补充 `semantics`）或 FET 缺少 `pinRoles`。
     - 确认复杂多脚 LDO（如 10 脚 LT3042）已归入 `fanout_ic` 而非强塞进紧凑型 `power_ldo`；无源晶振与多颗去耦电容是否与核心同区、无 `missing`。
4. **运行 `solve` 检查是否发生意外回退**：
   - 关注返回 JSON 中的 `fallbackWarnings`：若含高引脚 IC 或多功能稳压器意外退化为 `bundle` 或 `signal`，先打开对应 `runs/.../recognition.json` 查看失败细节（如未知网、引脚归属冲突或纸张受限），修正语义或 `zones` 分界，不要默认放行混乱布局。
5. **实绘前检查与视觉闭环**：
   - 多页联合工程务必确保跨页器件位号（Designator）互不重号（`.enet` 按位号汇总，重号会导致串网）。
   - 运行 `apply-live` 后必须核对：`sch gate --json` 五阶段全 `pass`、`bridgeCount == 0`、`orphanCount == 0`、`.enet` 100% 全引脚匹配，并用视觉模型直接查看导出 `PNG` 图确认无重叠文字、无重复绕线后再提交。
