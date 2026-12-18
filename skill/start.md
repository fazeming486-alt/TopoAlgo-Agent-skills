# 新电路最短路径

多页和陌生器件见 [整机操作说明](board.md)。工作目录可在解压目录之外，确保有写权限。new 的模板由真实逐脚表整体替换。A4 默认横向。owners 中的 U7.7 表示物理脚 7，未确认项直接省略。双运放同一封装只用一套物理脚号。独立电源域保持各自网名。check --report 自动生成逐脚、网络与线岛表，另带 --compare 旧工作目录可对比两轮。

**只需要 Python 标准库与本 Skill 目录**。以下示例在仓库根目录执行。新建时选择一个空目录。已有 circuit.json 时可从 solve 开始。

```powershell
$e = 'skill/scripts/schematic'
$w = 'project/my-design'
python -B $e new $w --example bank
python -B $e parts 10k
python -B $e parts C7426
python -B $e solve $w
python -B $e check $w
```

new 复制一份输入表。示例仅用于验证画法，不保证实际电路性能。先换成自己的逐脚表，再运行 solve。无需写绘图函数。示例按需要选一个即可。

| --example | 适合参考 |
|---|---|
| [bank](examples/bank.json) | 只填两脚元件和上下母线 |
| [filter](examples/filter.json) | 同一颗双运放、两级反馈、共用偏置和独立 RC 中点 |
| [control](examples/control.json) | 双联电位器、内部端子和开关读出 |
| [supply](examples/supply.json) | 完整降压和返回路径，使用 zones 保持电源区完整 |
| [sensors](examples/sensors.json) | 两个核心的总线与专属去耦，用 owners 指明供电脚 |
| [interface](examples/interface.json) | 非数字脚号、NC、重复端子和上拉 |
| [mixed](examples/mixed.json) | 七区组合和 A3 图纸。只指定电源区与两个电容的归属 |

result.json 中的路径均相对于工作目录。打开 review 指向的网页，点选网络查看引脚。切换整张图纸复核边界。网页无法打开时，直接查看 preview 和 sheet 两张 SVG。PowerShell 中可这样定位审图页。

```powershell
$r = Get-Content "$w/result.json" -Raw -Encoding UTF8 | ConvertFrom-Json
if ($r.status -eq 'offline_pass') { Join-Path $w $r.review }
```

## 逐脚表

```json
{
  "title": "两路控制",
  "rails": ["VCC", "GND"],
  "parts": {
    "R4": ["C25804", "VCC", "EN1"],
    "R5": ["C25804", "VCC", "EN2"],
    "C8": ["C30926", "EN1", "GND"],
    "C9": ["C30926", "EN2", "GND"]
  }
}
```

| 字段 | 写法 |
|---|---|
| paper | 可选，默认 A4。可填 A3。只影响离线纸面和标题栏 |
| rails | 供电与回流名称，最后一项为公共回流。多个回流域另列 returns 数组 |
| parts | 键为物理位号。值为 [料号, {"脚号":"网络"}]，物理脚恰好为 1 和 2 时可用 [料号, 1 脚网络, 2 脚网络] |
| 多单元 | 输入一个 U3，列出所有物理脚。程序按实测库单元拆分。同页 NE5532DR 见 filter |
| 网名 | 大小写敏感。内部匿名连接用 $ 开头的唯一名称，至少两个端子。!NC 表示已明确的 NC，!OPEN 表示明确留空。缺脚会报错 |
| zones | 可选，按功能划分。值为位号数组，或含 parts 和 flow 的对象。未列的器件按端子关系归组 |
| interfaces | 可选，允许跨区的实名信号数组。电源写在 rails。匿名网、专属外围不可跨区 |
| owners | 可选，如 {"C1":"U1.8"}，用物理脚号。约束同区与归属，确有必要时再选择专用策略 |

程序随附以公共料号检索的实测几何。[器件快照](assets/parts.json)只保存库身份、参数、相对引脚、本体和文字尺寸。用 parts 加物料号查看 pinNames。只在脚号和参数符合目标时选用。自有器件可从包含冻结 design.json 和原生 evidence/measured.json、metrics.json 的独立测量页导入。

```powershell
python -B $e learn $w --from <已完成测量的页面目录>
python -B $e parts --workspace $w <查询词>
```

learn 将新增器件存至工作目录 parts.json。没有实测几何的器件须先取得来源，未核实和无料号的记录不能直接移植。用新库重新 solve。不要借用旧工程的导线、符号坐标或网络关系。

## 功能提示

第一次可以只提供 rails 与 parts。analyze 读取当前逐脚表，写出工作目录的 analysis.json，不放置器件。solve 会重新分析并保留本次输入和分析副本。旧 run 的分析只适用于对应输入。

需要补充信息时可在顶层填写 hints，例如给 filter 示例加以下对象。每个键都可省略。

```json
{
  "hints": {
    "inputs": ["AIN"],
    "outputs": ["AOUT"],
    "shared": ["C20", "C21", "C22"],
    "channels": [["R20", "C23"], ["R21", "C24"]],
    "framing": "mixed"
  }
}
```

- inputs、outputs 使用实名信号网，辅助确定阅读路径。过多端点会要求跨组路径也存在。互相独立的通道用 channels 约束功能归属，同一内层数组里的器件保持同组。不同数组仍允许共用母线。
- shared 列出两端在供电域内的公共滤波电容。确认过的去耦在顶层 owners 中指定。framing 可选 boxed、open 或 mixed，默认 mixed。open 仍保留功能标题和内部分区边界。
- analysis.json 的 components 是引脚职责，structures 包含结构匹配，loops 是局部反馈，ownership 记录外围依据，paths 和 flow 记录能识别的主路径或端点关系。inferred 列出推测项，missing 为暂不能确定的归属。引脚语义来自库名称和端子关系，不能据此补齐未知的网络。
- 归属状态 confirmed 为输入明确指定，topology 为局部拓扑唯一，inferred 为存在多种合理选项，unresolved 表示没有充分证据。推测结果允许交接。审图页点击器件旁橙色标记，查看候选脚及选择理由。推测和未指定的归属不作为 PCB 约束。
- 审图页可对比候选、选取单个回路、查交叉和线岛，或高亮自动分区。只有复核通过的候选可供选择。比较时以原输入端子和真实导线为准，说明存在的分离、警告和未解决问题。

## 调用边界

- 同端点或独立中点的并联支路、共端上拉或下拉、双联调节、具有多路求和、串并联反馈或单个可唯一识别外返支路的反相级联，可由拓扑识别。其余结构尝试信号级联和按引脚展开。不能识别的反馈关系会给出错误。识别成功仍需结合功能审图。
- 一条有方向的链可写 `"zones":{"输入滤波":{"parts":["R1","R2","C1"],"flow":["R1",["R2","C1"]]}}`。同一级用数组。flow 必须覆盖所有成员。电气连接仍以逐脚表为准。
- 专用控制器、降压、分立互补输出等复杂拓扑可按 [意图规范](intent.md) 在分区内给出 policy 对象，对应 intent.json 的一个 zone，title 取自分区名。需要别名时给 roles 映射，值覆盖所有符号 ID。分部件的求解 ID 例如 U3__1、U3__2。policy 和 flow 二选一。
- 默认图纸使用 A4 和标题栏。A4 找不到可行解时，若目标允许可选 A3 重算。固定图幅时先划分完整电路和真实跨页接口。多页、层级、原生文档恢复使用 [进阶流程](advanced.md)。未实现对任意拓扑的全自动布局。

## 复核与定位

solve 每次创建独立 runs 子目录，包含输入副本 circuit.json、design.json、intent.json、recognition.json 与 output 下的 drawing.json、candidates.json、review.html、schematic.svg、sheet.svg。可选 `solve $w --candidate 1`。候选号从 0 开始，保留数量见 feasible。若输入修改、上轮失败或输出被改写，check 会拒绝旧结果。核对原始脚表、网络分区和预览后才能交接，单独的预览不代表通过。

| 返回码 | 行动 |
|---|---|
| 0 | 查看 status、inventory、preview。offline_pass 仅表示离线通过 |
| 1 | parts 未找到匹配的记录 |
| 2 | 按 problem.at 和 fix 修正输入，参考 attempts。不要通过更名或改变归属掩盖问题 |

## 交给实绘 Agent

只需传递 Skill 及工作目录的 circuit.json 和可选的 parts.json。接收者先离线 solve、check，再确认用户授权的目标工程和独立空白页。bind **只生成新目录**，不接入编辑器，也不复制离线坐标。

```powershell
$t = 'project/my-design-live'
python -B $e bind $w --project <项目UUID> --doc <目标页UUID> --out $t
```

选用 A3 时须用 --sheet，其他非标准图纸也可用 --sheet 指向该页 sch sheet-geometry --json 的原始回执。实放前还会与真实图框对比。交接时携带 analysis.json 的推测依据。重算后的 drawing.json 中 notes 记录图面标记、归属与范围。原生说明文字和无框区标题须由实绘 Agent 在编辑器中核实，必要时补绘，禁止丢弃推测警告。按 handoff.json 指定的通道执行 [测量与实绘](advanced.md#新页面)。有 needsSelection 时按 [外框内引脚约束](intent.md#现场符号绑定)实测并提取新选区。新页面测量通过后再用 plan 和 apply --dry-run 复核差量。现场需单独保存、关闭、重开、读取原生图与制造网表，并保留严格 DRC 原始状态。
