# TopoAlgo-Agent-skills

基于自动布局布线算法的原理图 Agent Skills。Agent 从逐脚连接和器件几何理解电路，决定功能分区、器件朝向以及哪些连接用实线、哪些用网标；算法处理具体坐标、走线和连通性检查。嘉立创 EDA 专业版的原生绘图复用现有 CLI / MCP，原生写入前须绑定获授权的测试页。

这是基于既有原型整理的公开资产快照。仓库包含 Skill、Python 绘图引擎、内置示例，以及 ESP32-P4 紧凑原理图的离线输入。不包含内部开发记录、原始参考工程、私有 EDA 工程或第三方扩展安装包。

- [Skill 入口](skill/SKILL.md)
- [拓扑与构图意图](skill/design-intent.md)
- [CLI 接入](skill/cli.md)
- [输入格式](skill/start.md)

## 离线运行

Python 3.11 或以上。以下 PowerShell 命令不连接嘉立创。建议复制已附的输入后再运行，避免把生成文件混入样例目录。

```powershell
$entry = 'skill/scripts/schematic'
$demo = Join-Path ([System.IO.Path]::GetTempPath()) ('topoalgo-' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $demo | Out-Null
Copy-Item project/p4-compact-32x/*.json $demo
python -B $entry solve $demo
python -B $entry check $demo --report
```

预期出现 `offline_pass`。P4 案例应核对 270 个引脚和 37 个网络；图面以输出中的 `review` 路径为准。内置示例可用 `new <新目录> --example filter`、`control` 或 `bank` 生成，然后运行 `solve` 和 `check`。部分开发用测试依赖未公开的参考工程；发布版以这些可独立运行的示例验收。

离线通过不代表整页在嘉立创通过原生验证，也不代表实物验证或可生产。
