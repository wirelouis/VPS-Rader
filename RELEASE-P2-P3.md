# VPS Radar 0.3.0 — P2/P3 release

## 商家覆盖与实现边界

原计划 59 个名称含一个非商家：HostMaid 是补货机器人。现在注册表覆盖全部 58 家真实目标商家，HostMaid 在外部参考列表中保留。39 家是 StockPing/KunAI 已公布的覆盖名单，不是独立实时验证结果。其余 19 家包含原先实验性的 VMRack。新增实际商家 18 家，不把机器人计入覆盖率。

| 路径 | 新增/补齐商家 | 默认行为 |
| --- | --- | --- |
| 公开目录 / WHMCS 类商品卡片 | RackNerd、PQS、BuyVM、SpartanHost、HostDare、RFCHOST、CubeCloud、DediOne、LisaHost | 实验性公开页面发现，只接受明确商品 ID 与库存信号；不依赖结账按钮 |
| 官方公开 API | OVH | 开启，法国站型号、机房、系统和存储变体 |
| 官方库存表 | MatrixIDC | 开启，要求明确表头和对应库存列 |
| 公开详情页 | CloudCone、SHLII | 开启，CloudCone 识别明确有货/缺货；SHLII 目前只确认明确售罄 |
| 官方入口 / 商品发现 | Akile、DigitalVirt、EVOXT、Nosla、LightLayer | 开启入口发现；需独立接口/HTML 样本补全实时库存能力 |
| 公开定价页 | VMRack | 实验性解析器保留，默认关闭 |

原有搬瓦工、DMIT、GreenCloud 也启用公开目录发现。PPFlight 维持官方接口。其他 35 家仍以聚合源为入口。

## P2 已实现

- 统一 58 家注册表、官方主机白名单、单商家独立工作线程、并发限制、限速退避、稳定身份提取。
- 80 条预置档案，原始 72 条数据逐字节保留；新增 DigitalVirt 4 条、CloudCone 2 条、Akile 1 条、SHLII 1 条。新增条目是公开参考资料，所有库存初始为未知。8 家有本地档案，0 家真实实时库存已验证。SHLII 条目仅以公开套餐及计划 ID 标识，不虚构套餐名。
- 来源报价历史与库存事件历史；商家覆盖接口与页面；地区、线路、来源、币种、账期、报价筛选；未知价格不与价格条件匹配。
- 自定义公开 JSON 适配框架（需配置真实公开 schema 后使用），默认无启用规则。

## P3 已实现

- Telegram AND/OR 条件订阅、私聊管理、单品订阅去重；条件订阅价格以获胜库存来源的近期报价为依据。
- 保留队列持久化，新增发送、取消、过期、永久错误的分类统计；429 退避和重试，通知有效期默认 120 秒。外部 Telegram 已接收而本地还未提交的故障窗口仍可能重复发消息。
- 所有配置默认零订阅；用户订阅、历史商品和库存事件保留，报价历史不从旧参考价伪造。数据库迁移可重复执行。

## 检查结果

- 48 个离线测试通过（原 28 个回归测试 + 20 个新测试，原商品数量断言适配新增 8 条参考档案）。测试数据是本地构造 fixture，不是现场接口响应。
- Python/JavaScript 语法检查、本地 HTTP 产品、状态、商家、历史、CSV 端点通过。
- Dockerfile/Compose/CI 依赖路径已更新；当前没有 Docker CLI，未实际构建/运行镜像。Chromium headless 尝试超时，未完成端到端浏览器验收；不能将 JS 语法测试当作视觉验收。
- StockPing、PPFlight、OVH、RackNerd、MatrixIDC 等域名在当前环境 DNS 失败；未确认实际接口响应、商家 HTML 模板、真实库存或 Telegram 收发。详见 verification/live-check-p2-p3.txt。
- 新直连 parser 是保守实现，仍可能漏识别售罄无链接或客户端渲染的套餐。价格历史只记录运行后识别到的报价；不保证完整历史、税费或结算价。只在同一有效来源从缺货变为有货时提醒，首次观测不发。监控已收录商家与监控所有商品不是同一件事。
- 未上传 GitHub，未发布镜像。当前交付源码包。

## 联调命令

```sh
cp .env.example .env # 仅新部署，已有部署保留原 .env 和卷
# 已有部署建议先停服务并备份数据库
# Docker build 之后：
docker compose up -d --build
docker compose exec radar python tools/check-sources.py ppflight stockping kunai ovh official:racknerd official:matrixidc details:cloudcone details:shlii
# 可逐家运行，避免一次扫描很多官网
curl -fsS http://127.0.0.1:8080/api/merchants
```

真实自检使用临时 DB，不写生产库存、不调用 Telegram。可用 `python tools/coverage.py /state/radar.db` 查看只读覆盖报告。

官方入口及接口依据：`data/merchants.json`、`data/official-seed.json` 中各商品原始 URL，OVH 开发文档 https://developers.us.ovhcloud.com/reference/bare-metal-cloud/vps/catalog/ ，HostMaid https://t.me/hostmaid_bot 。无第三方目录批量复制。
