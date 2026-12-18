# 嘉立创实绘前预演与回读对账

当前入口为试验功能，支持单核心页的接口保护、串联电阻、局部上拉、RC 和供电分组。分部件选择、未解析短接、不同原点纸张和多核心图面仍需单独适配。它只读已有输入和本地回执，在新的目录生成结果。不会连接编辑器、替用户放件或保存。

## 离线入口

在独立包中从解压目录运行。完整仓库可将 $r 改为 project/auto-r/release。Python 3.11 以上，无第三方运行依赖。每次指定新输出目录。

```powershell
$r = 'sample'
$e = 'skill/scripts/schematic/rehearse.py'
python -B $e "$r/input" --out selected --pages card debug --properties "$r/properties.json" --frames "$r/frames.json"
python -B $e "$r/input" --out whole --properties "$r/properties.json" --frames "$r/frames.json"
```

保留全板逐脚表、所有页面核心与 parts.json。选页只用 --pages。删除未画页定义会触发重新分配，推测落入其它页的多脚核心在本入口会被拦截。已有完整输入可直接调用，不再运行 new。纸张按 5 raw 网格生成，保持实测脚位。不能独立吸附每个脚。

- result.json 的 simulated 表示模拟导线名称投影通过。还要检查 offline、pending、boundary、failed 和 warnings。partial_pass 只覆盖选定范围。每页 search.json 保留尝试结果。
- index.html 可以逐网跟踪。report/check.json 与 check.md 列出引脚、线岛、直接连接组、匿名分区和风险。硬检查仍以原生回读为最终依据。
- 每页 native-plan.json 列出身份版本、器件锚点、方向、每个针脚、NC 和几何段。wireSegments 中只有带 net 字段的线段分配原生网名。匿名网保持实线，禁止将 $ 索引写成显示网名。导线合并后宿主可能改变分段、接点与文字位置。
- properties.json 为可选显示依据。按版本键、器件 UUID 和供应商编号核对品名，Value 为空时，可从明确的电阻品名补充显示。displayOnly 不能作为修改原生器件参数的指令。
- frames.json 为可选图框映射，按页 ID 保存 sch sheet-geometry 的 result 对象。读取 sheet.bbox、可用时的 sheet.innerBBox 和 keepouts[].hard。自动整体平移，不缩放。示例只使用历史 A4 模板占位，缺少 A3 实测内框。图中的示意图签不是原生图签。没有实测输入不能宣称已确认可放下。

## 验证 Agent 在嘉立创中的执行顺序

现场任务由用户另行安排。当前工具只提供预演和离线核验。以下操作由现场执行器串行完成。不要把 native-plan.json 直接喂给已有单页 apply。

1. **确认目标**。在授权的新板组中先验证 5 件调试页。使用 easyeda health、doc ls 确认窗口、工程、板组和文档 UUID。读目标页原始对象，保护既有内容。所有后续变更按工程和文档 UUID 定向。导出整页原生 SVG，用 sch sheet-geometry --from-svg 取得内框和图签，核对导出回执、文件摘要和页面身份。替换预演图框后重算。
2. **只放件，先不布线**。用已验证的库设备 UUID 和 library UUID 选中确切器件版本。禁止将实例、符号或封装 UUID 当库设备 UUID。相同料号的版本需核对器件、封装和物理脚表。按 sch place 或等价 typed action 放件，保留 primitiveId 和每批回执。先处理连接器，再放串联与保护器件。
3. **回读并修正**。用 sch list 取得真实锚点、方向、单元名、逐脚坐标、bbox、原生属性和线段。用下方 --receipts 比较。错件、脚位偏移或属性不一致时先核实版本并补测，重算受影响的局部结构。用原生可见文字字框重新放置位号、值和注释，核对未确认归属。一旦已布线，不要直接移动器件。
4. **按电气支路布线**。调试页依次确认 TX、RX、保护公共回流和连接器地。命名线段按 sch wire --net 的语义写入，使用同一线岛上的真实 Name。几何覆盖、网名、逐脚网络和接点必须同时满足。每个分支后回读，发现自动合并、超时或部分成功时，停止后续写入，比较现状后仅补缺失部分。标记 NC 前确认脚未接线。交叉处不可擅自拆线生成端点。
5. **保存再验**。确认每页返回布尔 saved=true，重新加载并取得全新页面回执、原生导图、可见文字字框和同板组制造网表。复核 115 个 NC、7 个匿名网分区和跨页 GND。保留 DRC、重开证据、原生图及目视意见。现有离线检查不会认证保存或证明回执新鲜度。

## 回执输入

将每次采集放在独立新目录。目录内的 binding.json 由验证 Agent 依据授权目标和预演 result.json 的 source 填写。放件与布线完成后分开采集。

```json
{
  "source":"本次预演的全板输入摘要",
  "project":"授权工程 UUID",
  "window":"本次窗口 ID",
  "pages":{"debug":"调试页 UUID","card":"卡页 UUID","emmc":"存储页 UUID"}
}
```

预期路径为 after-place/debug/list.json 和 after-reload/debug/list.json 等。list.json 要保留整个 CLI JSON 回执，包含 context、windowId 和 result。开启 include-device-identity、include-pins、include-bbox、include-wires、include-page-primitives。布线后另需 after-reload/board.enet，范围限该独立板组。

```powershell
python -B $e "$r/input" --out measured --pages debug --frames frames-live.json --properties "$r/properties.json" --receipts after-place
python -B $e "$r/input" --out compared --frames frames-live.json --properties "$r/properties.json" --receipts after-reload --wired
```

--receipts 检查尚未布线且尚未设置 NC 的放件快照。measurementDiff 非空时返回 replan。--wired 检查整板，要求所有页和制造网表。检查身份、实际几何、NC、可见网名、端子分区和原生线段双向覆盖。仅支持本预演使用的纯导线 Name 表达，暂不接受额外的 netflag、netport 或短接符号。receipts_match 仅说明所提供的文件相符。始终保留 liveVerified=false 和 writeEnabled=false。