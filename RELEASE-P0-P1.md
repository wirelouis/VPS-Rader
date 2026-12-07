# VPS Radar 0.2.0 — P0/P1 开发验收

## 四轮改造

1. P0：SQLite 多源观测层、源 ID 映射、旧库迁移、上游时效、状态归并、通知去重。
2. P0：PPFlight 官方库存 API、StockPing 快照 + SSE + 游标长轮询、WHMCS 已知 PID 检测器、限流与抖动保护。
3. P1：KunAI 备用通道、VMRack 官网定价表适配器、网页监控状态和来源筛选。
4. 回归与交付：28 项离线测试、HTTP 接口集成测试、JS/Python/Shell 语法检查、Compose 健康检查、部署和采样工具、CI。

## 验收边界

- 离线测试：28/28 通过；测试 payload 是构造的 fixture，并非真实上游响应。
- 本地 HTTP 接口：商品、监控状态、首页、CSV 正常返回 200。
- 实际联机检查：PPFlight、StockPing、KunAI、VMRack 全部因本执行环境 DNS 解析失败而未取得响应。真实有效库存覆盖数量仍无法验证。`live-check.txt` 记录失败，不宣称这些源已正式上线。
- WHMCS 和 VMRack 页面检测器默认关闭，待实样校验后启用；VMRack 当前仅覆盖可见且有明确库存信号的公开定价表，非全量接口。
- Docker 命令在此环境不可用，未实际构建镜像；Compose 配置已经更新。TG 仅经过离线发送队列测试，未做真实发送。
- 72 个原始种子档案未修改；未自动合并同名历史优惠，未复制其他网站全量目录。
- 未创建远程仓库、提交、合并或发布镜像。此交付是完整项目源码压缩包。

请优先在正式部署主机运行 `python tools/check-sources.py ppflight stockping kunai vmrack`，需要补充真实响应时运行 `sh tools/probe-sources.sh`。详细配置与升级步骤见 README。
