# 原理图绘图引擎

[Skill 调用入口](../../SKILL.md) · [意图规范](../../intent.md) · [绘图判据](../../schematic.md) · [实验记录](../../../dev/v4.md)

| 任务 | 实现 |
|---|---|
| 结构理解与阅读 | [语义](semantics.py)、[拓扑分析](discovery.py)、[图面评价](readability.py)、[回归](test_autonomy.py) |
| 独立工程 | [入口](offline.py)、[测量库](catalogue.py)、[逐脚表](circuit.py)、[自动识别](recognize.py)、[离线图](sheet_preview.py) |
| 角色、级联和分区 | [automatic](automatic.py)、[structures](structures.py)、[partition](partition.py) |
| 电气分解与物理身份 | [anatomy](anatomy.py)、[identity](identity.py)、[board](board.py) |
| 分立功放、双绕组及反馈 | [discrete](discrete.py)、[coupled](coupled.py)、[inverting](inverting.py) |
| 密集扇出和冷启动 | [flow](flow.py)、[transfer](transfer.py)、[atlas](atlas.py) |
| 正交连接及接点 | [orthogonal](orthogonal.py)、[close_net](close_net.py)、[audit](audit.py) |
| 实测几何和视觉回读 | [geometry](geometry.py)、[visual](visual.py)、[execute](execute.py) |

在仓库根目录运行。plan 会更新指定工程的本地规划输出，复核归档版本可使用下列空目录重算测试。

```powershell
python -B -m unittest discover -s skill/scripts/schematic -p 'test_*.py'
$env:PYTHONPATH='skill/scripts/schematic'
python -B project/compare-v4.py
python -B project/restudy.py
```

现场绘图使用 observe、plan、preview、apply、verify。冷启动研究和导图复核不直接调用现场写入。
