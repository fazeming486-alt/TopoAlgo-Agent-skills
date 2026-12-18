# 工具选择

[实绘前预演](rehearsal.md)可单独生成 5 raw 图面、导线命名计划和 NC 清单，也可读取已采集的嘉立创放件快照、布线后页面与制造网表。试验入口不写现场，未接入通用多页 apply。

[整机离线模式](board.md) 使用仓库 Python CLI。通过 import-parts 读取原生采集目录或独立测量包，analyze 建立分配，solve 计算全板或选页，check --report 生成独立逐脚对账。发行包关闭现场入口。多页输入目前只支持离线交付，原生实放能力、短接和文字尺寸另行核实。

## 已绑定的现场工程

[自动求解器](scripts/schematic/automatic.py) 和兼容配方都输出 `drawing.json`。CLI 与 MCP 通过 [execute.py](scripts/schematic/execute.py) 使用同一组目标坐标和实线。两个通道调用的是同一宿主，验收依据是独立回读和冻结目标的比较。

| 阶段 | 支持方式 |
|---|---|
| 库解析、测量、移动、NC、分区、图签 | CLI typed 命令 |
| 空白页放件、原生属性移动、导线和标记 | CLI 或 MCP |
| 保存、重开、全页与局部导图、制造网表、DRC | 当前执行器使用 CLI |
| 规划和测试 | Python 标准库，可离线运行 |

v3 实验使用原生 CLI 1.19.0 和专业版 4.1.128。板组使用逐页 list、整组 netlist、两次独立的几何和制造引脚比较。导出按文件签名区分 PNG 和 ZIP，保留层级图像包内的每张图。参考采集、原生分区导图、器件 Value 补齐和层级对账均使用 CLI。CLI 列出了已导入工程的 cbb-project-place，尚未验证从空白页创建完整层级的闭环。不要把命令存在当成现场通过。

MCP Bridge 在 C、D 写入前无可用连接。[探测日志](../project/auto-d/evidence/1213-040621-578012/001-mcp.stderr) 与 [协议测试](../project/auto-d/evidence/mcp-tests.txt) 分开保存。新型端口通过 CLI 实测，暂用 --transport cli 执行含原生端口的计划。

默认 `--transport auto` 在写入前查询 MCP 的能力和唯一窗口。不具备条件时选 CLI。`--transport cli` 固定 CLI。`--transport mcp` 强制使用 MCP 支持的写入动作，仍需 CLI 回读和执行表中其他步骤。写入后不自动切换通道重放。

2026-12-12 在嘉立创专业版 4.1.128、CLI 1.19.0 验证了“试验”P1。[MCP 查询](../project/trial/evidence/1212-134820-795490/001-mcp.json)返回 73 个工具、0 个网关窗口。MCP 的新增动作通过本地协议模拟，未作现场写入认证。第二阶段两次自动探测时 Bridge Server 不可用，按能力选择了 CLI。没有改变 PCB 工具的验收状态。

## v4 实测边界

E、F 采用 CLI 1.19.0。镜像状态、输入端口的实际箭头方向和 Name 文字均由现场回读核对。重复读异常时先重新确认绑定，写入异常后重新读取差异。严格检查可用 `python -B skill/scripts/schematic/strict_drc.py project/auto-f/pa`，返回码 1 时保留原始告警。

现有 MCP 的 sch_place_parts 增加可选 subPartName 与镜像参数，协议测试覆盖同封装多单元及单元回读。三次[本地探测](../project/auto-e/evidence/bridge-18.log)均未匹配到网关窗口。CLI 能看到工程，标准放件命令仍未暴露明确的分部件选择字段。多单元现场放置尚未验证。原符号可优先尝试只读 `easyeda lib symbol export-source`，读取失败时勿按外框猜测复合符号内部的可通行区域。

## v5 现场范围

- [H](../project/auto-h/README.md) 实测 CLI 选区 SVG、MCP sch_draw 差量布线、CLI 保存重开。外框内出线会触发 CLI 的矩形几何保护，当前执行器对这类区域要求 MCP。已绘完的页面可直接 verify，需重开时使用 apply --finalize。保留 CLI 检查和原生严格 DRC 两份独立结果。
- [I](../project/auto-i/README.md) 实测 sch_place_parts 在同一次调用中传入两个相同 ref、不同 subPartName 的单元，移动用 CLI 按 primitiveId 执行。以物理位号、唯一 ID、库单元名和每个脚号验证。超时后先查库存，缺少同封装的一部分时停止自动追加。
- 桥接服务可由 `node assets/jlcmcp/scripts/bridge-server.mjs` 启动。本次使用临时本机服务，已在实测结束时停止。让目标窗口的 API 网关连接该服务，确认只匹配指定项目与文档，再执行 `--transport mcp`。默认 auto 无匹配时仅在 CLI 具备相应能力的阶段回退。
- 试验 I 的默认 DRC 返回 passed=true，同时有 4 条警告。按 `python -B skill/scripts/schematic/strict_drc.py project/auto-i/dual` 得到非零退出码，核对 strict-drc.json 中的 locations。
