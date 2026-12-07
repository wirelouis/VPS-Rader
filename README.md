# VPS Radar · VPS 雷达

轻量自托管 VPS 套餐目录、库存监测和 Telegram 订阅服务。Python + SQLite，无需 Redis 或 Node.js。仅 VMRack 的公开定价页使用隔离的 Chromium 渲染。

[版本发布](https://github.com/wirelouis/VPS-Rader/releases) · [构建验收](https://github.com/wirelouis/VPS-Rader/actions) · [容器镜像](https://github.com/wirelouis/VPS-Rader/pkgs/container/vps-rader)

## 当前功能

- StockPing 主源、KunAI 备用源、官方 API 和有界官网补测；支持 SSE、快照及事件补偿。
- 商品统一为有货、缺货两类。历史停售也归入缺货，继续监控已知的有效商品地址。当前无有效购买证据时归入缺货，但不计为真实售罄或有效库存观测。
- DMIT 特价 PID 独立轮询，聚合源备用；目标 90 秒，实际周期受请求间隔和商家退避限制。VMRack 逐一核查公开定价页筛选组合，不使用需要登录的订购 API。
- 重复商品按已核实身份合并，保留历史、关注和旧链接。停售档案可重新恢复。
- 统一地区、线路、配置、币种、账期及关键词 AND/OR 查询，支持导出当前筛选结果。
- 网页和 Telegram 单品关注、条件订阅、通知测试、库存和价格历史。
- 全站北京时间、库存证据时间、页面同步、真实调度时间分别展示。

当前商家范围由 `data/merchants.json` 生成，见 [SUPPORT.md](SUPPORT.md) 和运行时 `/api/contract`。注册范围不等于有效实时库存覆盖；商家或上游服务可能随时变化。

## Docker Compose 安装与更新

从 [Releases](https://github.com/wirelouis/VPS-Rader/releases) 获取与版本对应的部署包，或者使用仓库的 Compose 文件。

```sh
cp .env.example .env
# 修改 .env 中所需的 Telegram / 部署设置
docker compose pull
docker compose up -d --no-build
docker compose logs -f radar
```

保留原有 `.env`、`data/monitor.json` 和数据库卷。仓库及镜像名称保持原样：`ghcr.io/wirelouis/vps-rader`。主分支使用 latest；正式发行及回滚使用已验证的具体标签。升级前备份，详见 [OPERATIONS.md](OPERATIONS.md)。

默认仅绑定本地地址。使用可信 HTTPS 反向代理时将 `RADAR_PUBLIC_URL` 设置为实际访问的 HTTPS origin。不要公开 Bot Token、数据库备份、会话或配对凭据。

## 使用

在商品页面设置地区、线路、价格等条件。关键词空格分隔表示 AND，竖线分隔表示 OR。库存、收藏、来源是浏览条件，不会自动变成补货订阅条件。订阅只匹配实际有效报价并在真实库存事件时触发。

诊断页面展示连接状态、有效观测覆盖和各来源实际调度情况；`/api/diagnostics` 可导出不含账号凭据的公开数据诊断。商品分类完整率与有效库存覆盖率不同。实际购买仍以商家结算页面为准。

## 验收与文档

普通 PR 执行离线单元测试、编译、性能基准、Docker、桌面及移动端浏览器回归。真实外部库存采集与生产长稳单独验收；不能以 CI 成功代替生产库存证明。

[架构规范](ARCHITECTURE.md) · [API 契约](API.md) · [支持范围](SUPPORT.md) · [运行维护](OPERATIONS.md) · [变更记录](CHANGELOG.md)
