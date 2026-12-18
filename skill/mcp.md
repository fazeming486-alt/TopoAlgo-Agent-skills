# jlcmcp 原理图适配

在 `assets/jlcmcp` 运行 `npm run build`、`node --test scripts/test-schematic.mjs`。需要已连接 EDA 的 Run API Gateway。通过 `npm run start:bridge` 启动现有服务，检查 `pcb_bridge_status` 和 `pcb_list_eda_windows`。

[客户端](../assets/jlcmcp/scripts/schematic-client.mjs) 用 stdio 查询工具，按 `eda_document_identity` 的工程和文档 UUID 唯一匹配窗口。MCP windowId 与 CLI windowId 不通用。

- `sch_place_parts` 接收真实库 UUID，回传实例身份和引脚。
- `sch_draw` 的 wire 使用 `net: null` 表示依靠实际接触连通，字符串表示宿主导线网名。power 和 ground 接收真实网名。坐标为 raw，旋转按回读方向表达。
- `sch_move_attribute` 校验父对象、原值、键、可见性和旧位置，只移动已知属性。支持原生导线 Name。CLI 只移动器件和图签属性。
- `sch_refine` 可调整已验证 ID 的线段和标记。批量失败记录已完成项。自动执行器不猜测需要删除的旧图元。
- `eda_document_save`、`eda_document_reload` 可以独立使用。自动验收链固定使用 CLI，避免并发操作。
