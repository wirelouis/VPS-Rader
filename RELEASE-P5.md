# v0.5.0 — P5 联网诊断与 GitHub 交接

本版继承 v0.4.0 的商品数据、订阅与监控引擎。目标是让真实联网验证不再依赖本地受限环境，而不是把尚未联调的商家标记成监控成功。

- 修复 CI 仅在首次推送触发的问题：核心接口、覆盖验收及商家适配器按相关源码变更自动运行，也可手动执行。
- 核心来源（PPFlight、StockPing、KunAI、OVH、VMRack）独立矩阵，20 家官网目录/详情适配器独立矩阵，失败不会取消其他商家的结果。
- `tools/check-sources.py --http-evidence` 生成受限的公开响应结构、库存及时间字段样例、HTTP 状态、耗时、错误类别；不保存原始响应、Cookie 或查询参数值。该证据用于定位契约不匹配，不代表库存观测成功。
- 实际运行覆盖验收逐次落盘，包含最终状态、最高同时有效覆盖、缺失商家和来源健康度；提前中断时保留部分结果，但不标记完成。
- 新增 6 项离线测试，总计 70 项通过。语法检查通过。

保留 58 家目标与 84 条预置档案，原始数据未变。当前容器无法解析 GitHub 与核心库存接口域名，真实库存、58 家覆盖、Docker 镜像、真实 Telegram 通知及浏览器验收仍需 GitHub Actions 或正常联网服务器运行验证。新诊断工具未更改任何供应商库存语义；未获得真实数据前不放宽时效或商品身份判定。

## GitHub

目标：`wirelouis/VPS-Rader`，`main`。仓库公开，禁止提交真实 `.env`、Bot Token、SQLite 状态文件或用户订阅。导入后查看 Actions 的 Build and regression、Live source diagnostics、Merchant adapter diagnostics、Live inventory acceptance。各作业的 artifacts 保存报告。严格 58 家覆盖门槛不应降低以获得绿色标记。
