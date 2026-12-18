---
name: schematic-harness
description: 由逐脚连接和功能意图生成嘉立创 EDA 原理图，支持多页整机、分部件、陌生器件导入、离线规划、几何与网络检查、授权页面的测量和实绘回读。适用于原理图开发与审阅。
---

# 从电路到原理图

单页方案可用 [拓扑理解与 Agent 构图](design-intent.md)。先阅读 `analyze` 生成的 `topology`，再按实际脚位和支路用 `designIntent` 分配功能区相对位置、方向和必须连续的实体导线，最后用 `check --report` 核对。
同页相邻区可用 `sections` 合并标题，按端子对用 `links` 指定跨区实线。优先安排前后级和主通路，分散的电源及远端信号可保留网名。核对 `agentReview.links` 与 `agentReview.local`。
新建整页分组时优先使用 `designIntent.compact`。网名引线沿真实脚距直出，后接串入件的符号、位号或数值放不下时才局部展开。先让相连的器件靠拢、对齐，避免为了拉开网名而增加折角。

在仓库或发行包根目录使用 Python 3.11 以上，无需安装第三方 Python 库。单独取得此文件夹时，把下方路径改为该文件夹下的 scripts/schematic。新电路从逐脚表开始，无需阅读求解器源码或加载其他工程。

**多页整机、陌生器件或测量包** 先读 [整机操作说明](board.md)。用 new --board 创建空白工作底稿，import-parts 离线导入，给出每页核心符号。核对时用 check --report，部分通过须明确范围。

单页电路可直接使用下面的入口。

```powershell
$e = 'skill/scripts/schematic'
$w = 'project/my-design'
python -B $e new $w --example filter
python -B $e parts C7426
# 将 $w/circuit.json 完整替换为本次电路
python -B $e analyze $w
python -B $e solve $w
python -B $e check $w --report
# 陌生器件实时测量（仅写空白暂存页）与已授权页面实绘闭环：
# python -B $e measure $w --project <proj> --doc <blank_doc> [--parts C8734,C186697,...]
# python -B $e apply-live $w --project <proj> --doc <target_doc> [--apply-frames] [--mark-open-nc]
```

- **陌生器件与显式角色（方案 B）**。不认识或脚名仅有数字（如 `'1'..'10'`）的器件先用 `measure` 在空白暂存页测量写入 `$w/parts.json`，并在 `circuit.json` 的 `semantics.<ref>` 中声明 `category`、`style`（`fanout` / `topology` / `auto`）与 `pinRoles` / `pins`；分区支持混合选择 `fanout_ic`（MCU 扇出）、`half_bridge`（驱动+GaN/MOS 半桥）及 `series_chain` / `parallel_bank`（串联、并联与串并联阶梯网络，并在 `check --report` 输出 `seriesChains` / `parallelGroups` 核对）。

- **只做开发或规划**。到 check 为止。以上命令不会访问 EDA。已有 circuit.json 时跳过 new。返回码 2 时按 problem.at、message、fix 修正输入。不要用旧成功图替代失败结果。
- **选择示例**。按需选 bank、filter、control、supply、sensors、interface 或 mixed。新建目录只会得到示例，示例通过不能作为用户电路的验收结果。
- **描述电路**。在 [circuit.json 规范](start.md) 中查器件号、脚表格式、功能分组、NC、供电归属和如何增加新器件。两端器件按物理脚 1、2 顺序。多单元器件按一个物理封装填写所有引脚。没有证据的引脚保留待确认，不能猜成 NC。
- **先看结构**。analyze 不排版。打开 analysis.json 看分区、反馈和未确定的外围。solve 自动执行分析，可以跳过单独的 analyze。橙色“推测归属”允许交接，报告里逐项列出，保留警告。确认后用 owners 明确到物理脚，公共滤波用 hints.shared。
- **检查图面**。读取工作目录 result.json（如出现 `fallbackWarnings` 说明高引脚/专用拓扑意外退化为通用 A*，先查明原因勿直接放行）。打开 review 指向的本地网页，点选网络核对物理脚。也可使用 preview 和 sheet 的 SVG，放大检查可见网名、同网母线、反馈返回、局部去耦和阅读顺序。run 下的 recognition.json 有选法与失败原因。离线图形和文字为近似，不能据此宣称原生验证通过。
- **补充意图与拓扑判断**。优先只填 rails 与 parts，再读 `analyze` 返回的 `topologyAdvice` 判断应选算法（详见 [Agent 拓扑分解与算法选择指南](algorithms.md)）。需要时再填 [hints](start.md#功能提示)、interfaces、semantics 或 zones。保持真实器件、网络和完整反馈，不在意图里提供坐标或折点。
- **现场工程与实绘验收**。仅在用户安排实绘且明确授权的页面执行，严禁重号跨页；实绘后必须通过 `sch gate`、`bridgeCount==0`、`.enet` 全脚匹配及 PNG 视觉审图。更多入口见 [算法与拓扑指南](algorithms.md)、[导航索引](INDEX.md) 和 [工具能力](toolchain.md)。
