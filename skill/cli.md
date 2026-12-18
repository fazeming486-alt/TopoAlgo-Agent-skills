# easyeda CLI

现场读取前用 `easyeda health` 核对窗口和宿主，再用 `easyeda doc ls --project <uuid>` 确认实际页。原理图操作参考 [live.py](scripts/schematic/live.py) 和 [execute.py](scripts/schematic/execute.py)，按本机 `--help` 复核参数。

- 测量用 `sch list --include-bbox --include-pins --include-wires --include-page-primitives --include-device-identity`。跨页浅列表不能提供完整几何。
- 设计写入使用 `sch place/modify/wire/netflag/no-connect`、`schematic.attribute.move`、`sch frame apply` 和 `sch titleblock`，指定工程和文档。匿名内网使用无名导线树，命名信号在边界桩线上赋名一次。
- 宿主 4.1.128 的 netflag 创建角度与回读角度方向相反。实测 90° 创建后读为 270°，适配层做一次转换。元件 modify 的回读旋转保持原值。
- 验收用 `sch save`、`doc reload`、新 list、`sch check --json`、`sch bridge-check --json`、`sch drc --json`、`sch netlist` 及 `sch export-image`。保存必须返回布尔真值。CLI 返回码为零后仍检查各自结果字段。
- PCB 命令及其他任务参考 [CLI 资产](../assets/easyeda-agent/SKILL.md)。
