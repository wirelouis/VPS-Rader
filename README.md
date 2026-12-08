# VPS Radar · VPS 雷达

轻量自托管 VPS 套餐目录、库存监测和 Telegram 订阅服务。Python + SQLite，无需 Redis、Node.js 或运行时浏览器。VMRack 直接解析公开 Nuxt 结构化商品数据。

[版本发布](https://github.com/wirelouis/VPS-Rader/releases) · [构建验收](https://github.com/wirelouis/VPS-Rader/actions) · [容器镜像](https://github.com/wirelouis/VPS-Rader/pkgs/container/vps-rader)

## 当前功能

- StockPing 主源、KunAI 备用源、官方 API 和有界官网补测；支持 SSE、快照及事件补偿。
- 商品统一为有货、缺货两类。历史停售也归入缺货，继续监控已知的有效商品地址。当前无有效购买证据时归入缺货，但不计为真实售罄或有效库存观测。
- DMIT 保留 15 款特价档案：PID 209 使用 StockPing/KunAI；其他特价款由大鸟库存（Qixi）、VPS叮每 300 秒同步公开页。禁止请求 DMIT 官方库存页；PID 仅用于身份和购买链接。精确匹配且有有效上游观测时间的数据优先；缺少可靠时间的明确库存作为第三方参考，首次仅建立基线，缺货转有货发送标明参考性质的提醒，不能计入有效观测覆盖率。PID 220 暂无可靠来源，保留历史。VMRack 读取商家公开 Nuxt SKU 库存信息，不使用需要登录的订购 API。
- 重复商品按已核实身份合并，保留历史、关注和旧链接。停售档案可重新恢复。
- 统一地区、线路、配置、币种、账期及关键词 AND/OR 查询，支持导出当前筛选结果。
- 网页和 Telegram 单品关注、条件订阅、通知测试、库存和价格历史。
- Telegram 支持 `/web` 获取 12 位一次性配对码直接连接，或扫描本地二维码后在 Bot 中授权（无需核对数字）；两种方式共用 HttpOnly 会话；默认记住设备（90 天不活动过期），可选 24 小时临时会话，最多 10 台网页设备。账号收藏跨设备同步，访客收藏仅存在当前浏览器，可主动导入。退出网页设备不取消补货订阅。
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

### 账户连接与升级

新版本 schema 5 自动备份旧数据库，保留未过期网页会话、订阅与商品档案。旧浏览器 sessionStorage 中仍有效的凭据会在首次成功验证后迁移到 Cookie，旧凭据随后清除；已过期或丢失的连接需要重新配对。长期会话仅在实际前台使用或授权操作时滚动续期。Bot 健康、投递结果和网页会话分别展示。更换为另一个已验证 Bot ID 时，旧会话撤销，历史订阅保留，但需要用户与新 Bot 建立授权后才重新投递。公网配对请使用可信 HTTPS，设置 `RADAR_PUBLIC_URL`；`RADAR_ALLOW_INSECURE_HTTP=1` 仅供可信局域网明确选择，不能用于公开部署。

第三方库存可用性以实时验收为准；站点仅返回目录、无时间戳、请求失败或已过期时不会提升有效库存覆盖率。

- 特价识别使用独立 `is_special` 属性，保留内部 `kind`、生命周期和库存策略；规则优先使用明确促销分组、经核实的商家规则和商品标题。普通低价、优惠码或下架不构成特价。分类证据随商品持久化，历史补录不产生有效库存或补货事件。

- 聚合源优先：已收录商品只在本地标注特价，沿用原库存和通知；GreenCloud、SaltyFish、AkkoCloud、Gomami、v.ps 和 ByteVirt 无收益的定向补测已停用，v.ps 原目录元数据及搬瓦工已验证补测保留。FlawlessNode 历史活动页不再作为常驻任务。独立 PID 对应的历史档案安全合并；旧活动价格不成为现行报价。历史事件回填最多8页、连续3次失败停止，不重复执行。

### 特价覆盖与长期发现

有效库存、第三方参考、暂无有效观测、仅历史档案属于库存证据分类，并非额外库存状态。网页仍使用有货/缺货；没有有效来源的订阅仅保存意愿。新商品在原采集链路自动分类，诊断报告提供有限促销线索，不增加前端核验任务。停用直连只有在获得新的精确商品身份和合规库存证据后，经定向维护验收才允许恢复；不因周期到达而重复访问拒绝站点。固定快照与实时网络分别验收。历史活动价、已过期事件不作为当前库存或报价。

固定回归输入 `verification/promotion-baseline.json.gz` 是真实公开目录审计归档，SHA-256 固定于 `data/promotion-baseline.json`；仅测试使用，不载入运行数据库。全源审计同时输出新增/失去有效观测的商品 ID、直连尝试变化和现有来源身份复核线索。暂停来源的再评估仅在审计中进行本地比较，拒绝访问的来源不会自动恢复。
