# 整机离线绘图

只需 Python 3.11 或以上。发行包根目录和离线工作目录可分开，工作目录必须可写。下面的路径示例按 PowerShell 编写。保留发行包根目录为当前目录。

```powershell
$e = 'skill/scripts/schematic'
$w = '../我的整机'
python -B $e new $w --board
# 有陌生器件时，传入独立测量包或原生采集目录
python -B $e import-parts $w --from '../measurements/parts.json'
python -B $e parts C7426 --workspace $w
# 用本次全板逐脚表和各页核心完整替换 $w/circuit.json
python -B $e analyze $w
python -B $e solve $w
python -B $e check $w --report
```

已有工作目录时跳过 new。工作目录内的 parts.json 由程序维护。目录里不能有现场绑定用的 board.json 或 design.json。先运行 analyze 检查缺失器件、单元及供电域。遇到 WORKSPACE_IO 时查看具体路径，在可写目录重试同一份输入，无需提高系统权限。

## 输入

```json
{
  "title": "两页控制接口",
  "rails": ["VCC","GND"],
  "parts": {"R1": ["C25804","VCC","EN"], "C1": ["C30926","EN","GND"]},
  "pages": [
    {"id": "ctrl", "title": "控制", "cores": ["R1"]},
    {"id": "port", "title": "接口", "cores": ["C1"]}
  ]
}
```

- 每页给出唯一的英文、数字、下划线或短横线 ID、标题和至少一个核心符号。核心可以是接口、控制芯片、某个符号单元或独立功能的关键元件。不要列全页外围。求解器会分配剩余器件。只含说明的页面无需声明。
- 多单元器件在 parts 中只出现一次，列出全部物理脚。用 parts 查询 unitMap。U20@6 表示卡片上 index 为 6 的单元，可能与原生后缀不同。U20.1C12 表示物理引脚。单单元器件只写位号。禁止把同一单元放在两页。
- 连接写法见 [逐脚表](start.md)。实名网络在全板生效。匿名网络以 $ 开头，每个独立分区用唯一 ID，不可拆页。明确 NC 写 !NC，明确留空写 !OPEN。不得用器件 Value 或供应商字段的 NC 推断引脚状态。各供电域分别列入 rails，最后一项为默认回流，多回流可另填 returns 数组。
- 可选 owners 例如 {"C1":"U7.7"}。未提及的器件直接省略。归属须与真实连接相符。推测项在图面显示为橙色，点击位号查看候选。若自动分页有疑点，优先补充核心或明确外围对应的实际物理脚。
- 默认 paper 为 auto，逐页尝试横向 A4 和 A3。可在根或单页指定 A4 或 A3。只重算部分页面可用 solve $w --pages ctrl port。每次求解创建独立结果，选页运行不合并旧页。开发用 scope 可限定符号范围，必须包含完整匿名网络。全板验收时省略 scope。
- pages 选择整机求解入口。单页详尽反馈意图、hints、zones、flow 走原有单页入口。整机模式目前主要面向控制器、存储器、接口、供电阵列与匿名网支路。复杂模拟电路的可读性仍需要审阅。

## 器件证据

import-parts 可读带摘要的 schematic.parts/1 文件，也可读原生采集目录。原生目录使用每页的 list.json 或 supplement/page-*.json，包含嘉立创设备身份、符号、外框、引脚和线段，建议同时提供全板 board.enet 做独立核验。没有板级制造数据时不能确认完整封装覆盖。原生导入会额外生成 electrical.json，只复制其中的 parts 与 shorts 到输入，另行指定供电域和功能核心。独立测量包只导入器件。

同一供应商料号可能对应多个版本。查询结果里的 code 是输入所需的准确键。使用导入生成的 dev- 键，不要改回相似料号。器件库不携带来源工程的布局。import.json 列出身份冲突与导入情况。supplement.json 给出待补测项目和原生实放核对请求。missing.json 仅在缺少器件时生成，以本次 analyze 为准。

## 验收与移交

1. 读取 result.json 的 status 和 inventory。offline_pass 表示所声明整机的全部页面通过离线检查。partial_pass 仅允许移交已通过范围，必须附上 pending、failed、boundary、excludedSymbols 和未验证的短接关系。不支持重建的原生短接符号保留两侧原名与限制，不能据此签发整机通过。blocked 时查看 problem 或每页 search.json。保留最近一次成功运行及失败证据。
2. check --report 重新计算实体端子接触，生成 report/check.md 和 report/check.json。pinComparison 为逐脚结果。physicalIslands 是实际导线岛，requiredGroups 是可重叠的直连要求，electricalNets 为全网，crossPageLinks 为跨页网络。跨范围未画端子见 boundary。匿名网名仅作为分区索引。
3. 比较两轮请保留两个工作目录，运行 check $w --report --compare '../第一轮'。检查电气、身份、参数、几何及归属各项差异。视觉警告不阻断已通过的范围。没有图像能力时，直接交付结构化报告并注明未人工目视。
4. 在工作目录打开 review 指向的自包含网页，点网络或位号跨页查找，查看外围、候选和交叉。运行目录下的每个页 ID 都有独立图面和诊断。图纸使用实测引脚与本体，图形细节与文字为近似。
5. 移交 circuit.json、parts.json、supplement.json、报告和审图页。多页工程不直接 bind 到现场。实放、文字补测、原生回读、保存重开和 DRC 均需独立完成。
