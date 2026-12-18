# 自动绘图意图

[现场 A](../project/auto-a/intent.json) · [现场 B](../project/auto-b/intent.json) · [局部生成](scripts/schematic/motifs.py) · [整页求解](scripts/schematic/automatic.py)

`zones` 中每个键对应 design.json 里的一个功能区。顺序表示阅读偏好。用角色名及物理脚号引用器件，标题只用于显示。不得填写器件或图框坐标、旋转、走线路径点或间距。

| 字段 | 含义 |
|---|---|
| title、core | 功能名及有序核心角色 |
| mainPath | 供电输入网络、核心、串联器件、输出网络。多端连接器可仅给供电网络 |
| parallelGroups | 按相同两端网络给出并联组，端点由连接表核对 |
| feedback | sense 指采样脚，upper 为并联上臂角色，lower 为下臂角色列表 |
| owners | 外围角色到所属核心的物理脚，例如 `"DECOUP":"DISPLAY.10"` |
| channels | 同构支路，按核心物理脚序求排列 |
| switch | device、supplySeries、controlSeries、pullDown 表达低侧开关、负载限流、控制串联和下拉角色 |

## v3 结构组合

用 [C](../project/auto-c/right/intent.json) 或 [D](../project/auto-d/intent.json) 的字段形状描述电路。以下字段均由代码校验。几何出自真实器件。区域可独立选择传统结构或 stages。

| 字段 | 约定 |
|---|---|
| zones.*.stages | 信号级用 signal 与 members 表示。紧耦合器件可同级，多级按阅读顺序。fanout、amplifier、pulls 分别负责核心出线、闭环放大和共享上拉 |
| zones.*.paths | 角色或角色.脚号的序列。每对相邻端点必须同网且有实际线岛相连。多条公共网时用引脚号消歧 |
| zones.*.loops | 同级放大用 output、sense、reference 和 parallel。跨级串联返回用 output、sense 和从输出向反馈端排序的 via。支持一至多颗两端元件 |
| paths、symmetryGroups | 根节点的区间阅读顺序和对应分区。默认按区内角色展开顺序比较。显式配对可给出 zones、mode、pairs，拓扑差异保留在各自连接表中 |
| railDomains、interfaces | 每个供电域由 supply、returnNet 组成。域可共回流。区域声明只能引用全局声明。interfaces 列出允许的具名接口 |
| instances | 可选符号 ID 映射。每项给出 path、physical、unit。用 [index_symbols](scripts/schematic/identity.py) 检查物理焊盘和符号冲突。对层级模块做只读解析与对账。同页分部件实放还需在 design.json 绑定实际库单元 |

```json
{
  "title": "Signal chain",
  "core": ["IN", "MID", "OUT"],
  "stages": [
    {"kind":"signal","members":["IN"]},
    {"kind":"signal","members":["MID"]},
    {"kind":"signal","members":["OUT"]}
  ],
  "paths": [["IN.2","MID.1"],["MID.2","OUT.1"]],
  "loops": [{"output":"OUT.2","sense":"IN.1","via":["FB1","FB2"]}]
}
```

上面是单个区的意图片段。普通 signal 级联可在区内指定 `"direction":"reverse"` 反向阅读，列序和实际引脚朝向同步求解。根节点可用 `"symmetryGroups":[{"zones":["left","right"],"mode":"mirror","pairs":[["AMP","AMP"],["FB1","FB2"]]}]` 指定镜像对应，也可用 repeat。每组首对为锚点，明确配对的器件比较相对位置和方向，映射覆盖两区全部器件时还比较实际线段形状。FB1 和 FB2 需在 roles 和连接表中存在。返回线按实际跨度分层，重叠区间错开。功能区内部要求实线，跨区接口按实际网名关联。遇到未覆盖的组合先查看 candidates.json 的局部错误与包围范围。

## 可执行画法

| 结构 | 入口 |
|---|---|
| 输入合流、上下回流和重复信号对 | receptacle |
| 单级变换、滤波、反馈和使能 | power_train |
| 核心供电、复位、启动和边缘信号展开 | controller |
| 双核心总线、上拉、独立去耦 | coupled |
| 触点阵列与上拉 | fan_bank |
| 单负载与三端低侧驱动 | low_side_load |
| 纯并联、共享两端及独立中点 | [branch_families、place_branches](scripts/schematic/layout.py) |

纯支路区设置 `core` 为空数组。引擎会检查该区是否可完整分解成同端点负载或带独立中点的两器件支路，无法唯一归类时给出诊断。遇到无法匹配的结构须新增基于角色与拓扑的求解方法，不能在意图中填坐标兜底。

[几何](scripts/schematic/geometry.py) 对每一实测符号生成四种正交姿态，使用文字宽高、引脚、出线和标记占位安排属性。[布线](scripts/schematic/orthogonal.py) 使用 5 raw 网格与保留原端点的方向搜索。局部结构优先使用母线和直接路径，复杂分支采用 A*。禁止把出线困难替换为可见标签。

每区目前尝试四组离散参数，去重并保留不超过 12 个合法结果。整页束宽 24，最多输出 6 个预览，优先保留三种分区顺序。带 stages 的页面按实际禁入区和已放功能区边界尝试排布，页边距 20 raw，框间距 10 raw。五区以上只搜索阅读顺序和面积优先顺序。传统模式保留行式排版与 25 raw 页边距。失败报告列出被阻挡的局部及所需空间，有限搜索失败不代表数学上无解。

## 分立结构和反相级联

| 入口 | 意图与检查 |
|---|---|
| [discrete](scripts/schematic/discrete.py) | 组合 series、differential、bias、driver、followers、termination、return。按实际管脚和共发射极识别支路，回路从取样位置返回。[示例](../project/auto-e/left/intent.json) |
| [coupled](scripts/schematic/coupled.py) | 在阶段给出 core、coupled、supply 和 returnNet。按实际绕组端子确定旋转和镜像，保留每个输出的自举、滤波与端接。[示例](../project/auto-f/pa/intent.json) |
| [inverting](scripts/schematic/inverting.py) | detect 只配对明确的 OUT、IN−、IN+ 同通道及跨接的双端器件。每级给出 core、inputs 串联顺序和 branches 输出支路，按级提供 loops。串接两侧必须同网。[示例](../project/opa_v4.py) |
| [bundle](scripts/schematic/flow.py) | 密集接口先沿真实引脚出线，再按邻接和引脚顺序选择支路方向与间距。共端点的供电支路优先试用母线。 |

## 冷启动输入规范

[标准化输入示例](../project/auto-g/composed/terminal-model.json)包括 model、instances、symbols、sizes。用唯一的符号 ID 区分同一器件的不同单元。符号位置和方向归零，保留局部本体范围、引脚偏移和方向，文字仅留宽高。电气目标仍区分接网、NC 和明确留空。新目录执行 `python -B skill/scripts/schematic/transfer.py <目录>`，读入 terminal-model.json。

- `model.intent.roles` 初始为空。`rails` 包含所有供电和地，`returns` 列出彼此独立的回流名称，默认公共回流在 rails 的末尾。信号和电源集合不应重叠。
- `interfaces` 仅列真实有名信号，允许在这里划分两个功能。匿名节点必须保留完整实线。`associations` 是应在同一区域求解的器件 ID 组。指定了 `pinOwners` 的专属外围随目标引脚归组。
- `local-study.json` 中 selectedPolicy 缺省时取 intent。bank、alternate、fan 分别代表母线、扩展出线和按引脚排序的单列候选。winner 对应同一策略的变体。只有通过检查的计划才有 planDigest。重算后忽略不在本次成功清单中的旧文件。
- 对每个模块选一个成员 ID 作为索引，按功能将其列入页面。调用 `atlas.compose(folder, pages, sheet, keepouts)`，见 [五页示例](../project/sheets_g.py)。每个模块只分配一次。独立检查按物理接触重建网络，拒绝悬空线岛、匿名网改名、跨域合并和重复端子。

## 现场符号绑定

[实例 I](../project/auto-i/dual/design.json) 的 connectivity 对每个符号给出唯一 id、ref 和本单元的脚表。design.json 顶层 instances 用这些 ref 当键。以下示例为实测库名，其他器件须重新解析。

```json
{
  "U1__1": {"physical": "U1", "unit": "NE5532DR.2"},
  "U1__2": {"physical": "U1", "unit": "NE5532DR.3"}
}
```

按 `lib by-lcsc` → `lib device get` → `lib symbol get` 核对器件和 subPartNames。源图显示 U1.1 不保证库单元名以 .1 结尾。放件后检查每组真实脚号、名称和共享 ID。一个物理封装的单元必须在同一页一次放齐。当前不向分部件发出仅以位号定位的 NC 操作。

[双联控制意图](../project/auto-h/access/intent.json) 在 stage 声明 kind=tapped、core、members、supply、returnNet。实测页面在布线前用 `easyeda sch export-image --ids <逗号分隔的图元ID> --format svg --out <evidence/enclosures.svg> --project <UUID>` 导出选区，保存原始 JSON 回执为 enclosures-receipt.json。确认回执文档与 measured.json 一致，用 [extract_enclosures.scan](../project/extract_enclosures.py) 传入测量回执、证据目录、"enclosures"、目标位号列表、trial=True，生成 enclosures.json 和 artwork.json。该提取器只接受可证明的一层矩形外框、折线图形和直线端子。遇到其他图形先扩展解析和负例。
