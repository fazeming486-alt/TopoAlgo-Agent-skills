# 从电路意图绘制原理图

[双联调节与双运放](../project/compare-v5.html) · [v5 复现](../dev/v5.md) · [E / F 原生对照](../project/compare-v4.html) · [盲测 G](../project/auto-g/README.md) · [C / D 原生对照](../project/compare-v3.html) · [三图对照](../project/compare.html) · [参考案例](../project/_reference/index.html) · [几何与拓扑检查](schematic.md) · [工具选择](toolchain.md)

## 离线入口

在仓库根目录使用 Python 3.11 以上版本。以下操作只更新本地规划文件，不连接 EDA。

```powershell
$w = 'project/auto-a'
$engine = 'skill/scripts/schematic'
python -B $engine plan $w --mode auto
python -B $engine preview $w
python -B $engine apply $w --dry-run
```

- 自动模式的基础输入为 [design.json](../project/auto-a/design.json)、[intent.json](../project/auto-a/intent.json) 和 evidence 中的 design.sha256、measured.json、metrics.json、sheet.json。带外框内端子的页面加选区 SVG、导出回执、几何证据及校验清单。全页重算无需旧图、旧导线及项目脚本。
- `plan --candidate 1` 选择候选编号。用 `plan --zone buck` 固定其他区与既有边界，局部重算需当前 drawing.json。选中的计划会覆盖本地输出。重排已有现场图前先归档上一份 drawing.json。
- [candidates.json](../project/auto-a/output/candidates.json) 记录局部失败、结构、物理约束、排序依据和选中原因。candidate-N.svg 为几何预览。实际外观见每次保存重开后的原生 PNG。
- dry-run 依据最后一次验收回读或测量快照报告差异。现场动作会重新读取。带 intent.json 的工程默认使用自动模式。旧 [trial](../project/trial/README.md) 的 `--mode recipe` 会执行本地配方，只用于受信任的旧工程。

## 新页面

1. 复制[模板](../project/_template)。按 `easyeda health`、`easyeda doc ls --project <uuid>` 确认工程与页面。用 `easyeda doc open <pageUuid> --project <uuid>` 激活目标。相同页名必须用 UUID 区分。用 `easyeda sch sheet-geometry --json` 取得图框和硬禁入区。
2. 绑定 connectivity 1.4 的库身份、引脚号、网、NC 和明确留空状态。将实际图纸范围、角色到器件 ID 的对应、接口、供电网络和接地网络写入 design.json。rails 最后一项为公共回流。冻结原始字节 SHA-256 到 evidence/design.sha256。参考[第二张图的电气组装](../project/auto-b/scripts/source.py)。
3. 按[意图说明](intent.md)写 intent.json。只给出电路角色与连接意图。可选 title.json 只含图签字段，保留宿主图签位置。
4. 空白页执行 `python -B $engine apply $w --stage-only`，实放器件并采集几何、文字和图纸。已有实测数据可直接进入离线入口。[测量排布](scripts/schematic/staging.py) 根据引脚数、实测图框和硬禁入区计算暂存位置，每批最多 12 件。超出容量时需按功能分配页面。
5. 按离线入口比较候选。确认目标 UUID 和差异后再执行现场步骤。原图、A、B 都绑定了各自的页面，复制输入时应换成新页面的身份。

```powershell
python -B $engine observe $w
python -B $engine apply $w --transport auto --details
python -B $engine verify $w
```

observe 记录当前现场。apply 增量放置、打 NC、安排属性、分区布线、保存、重开和核对。details 逐区重开及导图。verify 独立读取引脚、图形、制造网表并执行宿主检查。严格校验保留宿主失败，详见 [B 的告警](../project/auto-b/README.md)。

## 多级结构与板组

在 [意图规范](intent.md) 选择功能级、路径、回路和供电域。参考 [C 的运放与配置](../project/auto-c/right/intent.json) 和 [D 的两路驱动](../project/auto-d/intent.json)。全板根目录含 board.json，每个子目录对应一页，见 [两页清单](../project/auto-c/board.json)。离线重算可直接使用板组根目录。

```powershell
python -B $engine plan project/auto-c
python -B $engine apply project/auto-c --dry-run
python -B $engine apply project/auto-d --dry-run
```

现场用 apply 指定目标板组并带 --details。多页模式先检查全组输入，逐页保存，最后逐页 --finalize 重开并用制造网表核对全组。--finalize 也可对已完成放置和布线的单页重新验收。单独运行 `python -B skill/scripts/schematic/strict_drc.py <目标目录>` 会在目标工程切页，保留每页严格模式的原始响应和定位结果。

## 结构研究与独立迁移

已实测的分立链和双绕组例子见 [E](../project/auto-e/left/intent.json) 和 [F](../project/auto-f/pa/intent.json)。使用 `plan` 生成候选，现场对比可见网名、真实端子和匿名分区。等效件用 [witness](scripts/schematic/anatomy.py) 核对原端子到实绘端子的双射。

新样本只有引脚与归一化几何时，可先运行 [transfer](scripts/schematic/transfer.py)。按 [冷启动输入规范](intent.md) 设定回流、接口与外围归属。首次结果独立留档，再用 [atlas](scripts/schematic/atlas.py) 组合完整功能、检查跨页分区。预估尺寸的结果仅用于研究，现场绘制仍使用新页面的测量值与冻结目标。

```powershell
$env:PYTHONPATH='skill/scripts/schematic'
python -B project/opa_v4.py
python -B project/restudy.py
python -B project/compare-v4.py
```

分别查看 [反馈边界](../project/auto-f/opa-offline/cascades/report.json)、[整页和跨页结果](../project/auto-g/composed/sheets/report.json) 和 [原生对照](../project/compare-v4.html)。运行 restudy 只重算首次测试之后的方案。不可将未闭合的局部单独写为完整电路。

## 局部恢复

- 中断后先 observe。已生成的线段按覆盖长度扣除，每个区完成后核对真实线岛。不能用重放整页来处理一次调用超时。
- `apply --reconcile-flags` 只替换能在同页创建回执中找到、现场身份和位置仍匹配、附近有对应新标记的电源或地标记。
- `apply --replace-from <旧drawing.json>` 先验证旧图逐脚和几何。仅当变动区的原导线与标记均有本工程当前页的 CLI 创建回执时，按 ID 移除这些图元并回读，保留器件和其余分区。已有功能框的边界改变时停止，不自动拆框。清理中断要先读回，已完成移除的页面用普通 apply 续写。
- 保存重开后检查 output/verify.json、netlist.enet、整图和局部图。验收包含电路与视觉两个层面，未覆盖 PCB 和硬件功能。

## 复合符号与多级反馈

- [同封装的多单元](scripts/schematic/unit_view.py) 用 [I 的 design.json](../project/auto-i/dual/design.json) 与 [intent.json](../project/auto-i/dual/intent.json) 演示。新空页测量用 `apply <目录> --stage-only --transport mcp`。位号、单元、引脚核对后执行 plan、apply --dry-run。已有位置和导线的页面不要重新放件。
- [tapped](scripts/schematic/tapped.py) 用实际端子识别两组滑臂、串联支路、旁路和可选开关。外框内出线需要[选区证据](intent.md)及支持 sch_draw 的 MCP 窗口。离线复核用 `python -B skill/scripts/schematic apply project/auto-h --dry-run`。
- [同页级联](scripts/schematic/stitch.py) 接收局部解和级次，跨区匿名网按实线合并，保留跨区电源分组理由。调用示例见 [join_f](../project/join_f.py)。页面生成后用 [review_f](../project/review_f.py) 生成矢量对照。此路径仍为离线研究。
