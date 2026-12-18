# PCB 门禁

## 硬否决

- P0 机械：板框、安装孔、连接器开口、高度、锁定件不越界。
- P1 安全：隔离带、板边铜距、DRC clearance 零违例。
- P6 制造：零悬空铜、零锐角、零颈缩、焊盘逃逸畅通。

## 高权重，独立复核

- 去耦/自举电容紧贴引脚；热环路最小；SW 面积紧凑。
- 高速/时钟/采样线不跨分割；GND 连续且缝合。
- 散热焊盘、热过孔、散热器空间按手册和工艺核对。
- 禁止 90° 直角走线；功率 FILL 先走、信号后走、地最后打；禁止无脑 autoroute。
- 必须前台抓 Top/Bottom 双面官方 snapshot，后台窗口不算视觉证据。

## 收尾

`pour-rebuild` → `save` → `doc reload` → fresh dump → DRC → check → audit → Gerber CRC。制造文件只写进工程 `output/`。
