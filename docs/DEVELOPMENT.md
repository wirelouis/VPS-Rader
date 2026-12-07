> **历史开发记录（v1.0 前）**。以下内容保留用于追溯，当前部署与支持范围以根目录 README、SUPPORT 和 CHANGELOG 为准。

# VPS 雷达 / VPS Radar

轻量自托管 VPS 商品档案与补货订阅服务。Python 标准库 + SQLite，无额外运行时依赖。

当前为 **P6–P11 开发预览版（尚未正式发行）**。目标商家 58 家，预置档案 88 条。档案数量、上游宣称覆盖与实际实时库存覆盖分别统计。

真实 GitHub 验收已确认 StockPing、KunAI、PPFlight、OVH 核心接口，以及 CloudCone、DigitalVirt、MatrixIDC 部分商品库存；上一版完整运行达到 45/58 家、2,155 条有效库存记录（7 家具备直连库存），58 家目标仍未通过。VMRack 匿名套餐搜索返回登录要求，不能将公开机房资源池库存视为特价套餐库存，实验适配器仍关闭。实时事件流实际补货帧、真实 Telegram 投递与 72 小时长稳测试仍待验证。详见 Actions 和本轮回归报告。

## GitHub 联网验收

普通推送运行 Docker Compose、回归、浏览器检查、5 个核心源（含新增 Akile）、4 个官方适配器（含 HostDare）及 45 家具名实时基线；新增 60 秒真实网络采样，不能替代 72 小时验收；`workflow_dispatch` 手动运行来源/商家诊断时执行完整实验矩阵，手动运行 `Live inventory acceptance` 时仍必须同时达到 58 家快速库存覆盖。低频快照不计入该门槛。诊断失败保持失败，不将未实现的实验接口混入正常构建。独立商家门槛为至少一条有效直连库存观测。Actions 中下载各来源的 JSON 报告及容器日志。`python tools/check-sources.py stockping --events --http-evidence --report verification/stockping.json` 可生成公开响应字段形状和错误分类，避免提交原始响应或凭据。

## 快速启动 / 原项目升级

全新安装：

```sh
cp .env.example .env
# 可选：填写 TG_BOT_TOKEN、TG_BOT_USERNAME
# 可选：按需修改 data/monitor.json
docker compose -f compose.build.yaml up -d --build
docker compose logs -f radar
```

升级已有 Compose 部署：先备份原 SQLite 数据和 `.env`，在**同一 Compose 项目目录**覆盖代码文件，保留原 `.env`、原项目名和 `radar-data` 卷，不要执行 `docker compose down -v`。新增环境变量未填写时使用默认值。再执行 `docker compose -f compose.build.yaml up -d --build`。迁移保留商品档案、订阅和历史事件；旧版未经验证的缓存库存归为待核实，旧版尚未发送的通知清除，避免升级误报。配置文件 `data/monitor.json` 被只读挂载；修改后重启服务。

网页默认只绑定 `127.0.0.1:8080`，通过 SSH 转发或自己的 HTTPS 反向代理访问。套餐库无需绑定；订阅管理需要在 Telegram 私聊发送 `/web` 获得一次性配对码，有效期 5 分钟。绑定后的网页会话有效期 24 小时，可编辑、暂停、删除、预览条件订阅、关注单品及主动发送测试通知；`/webstop` 撤销网页授权。可设置 `TG_ALLOWED_CHAT_IDS` 限制 Bot 和网页访问。不要公开 `.env`、SQLite 数据库或 Bot Token。`/healthz` 只表示 HTTP 服务存活，不能证明库存源正常。`/readyz` 在没有有效实时库存时返回 503，至少有一项有效库存时返回 200；全覆盖验收另外执行 `tools/verify-running.py`。库存状态看 `/api/status` 或网页「监控状态」。

## P2：商家发现、档案与库存覆盖

- `data/merchants.json` 是完整目标商家表；`data/sources.json` 是外部参考目录，后者不自动导入未授权的第三方批量数据。
- 新增 9 家 WHMCS 类官方目录发现（RackNerd、PQS、BuyVM、SpartanHost、HostDare、RFCHOST、CubeCloud、DediOne、LisaHost），只从公开页面提取明确 PID 和对应商品卡片的明确库存信号。当前为通用规则，HostDare 11 个公开目录页已独立验证 71 条明确库存观测；页面无有效标识或只显示购买按钮时返回未知。
- OVH 使用官方公开目录和 datacenter API，按法国站型号、机房、Linux/Windows、存储变体分别建档。MatrixIDC 使用官方公开对比表的明确库存列。两者均已通过此前真实联网诊断。
- CloudCone、SHLII 启动具体商品详情检查；CloudCone 仅识别明确库存数量或售罄，SHLII 仅识别已知商品地址的明确售罄，不能单凭购买按钮判定恢复有货。DigitalVirt 新增官方 PID 与商品详情地址映射，收录 4 条档案；Akile 已新增独立的官方 JSON 商店适配；EVOXT、Nosla、LightLayer 仍以官方目录发现为主；仍需提供实际公开接口/HTML 样本才能形成完整独立库存监控。EVOXT 的认证 API 未接入。
- VMRack 的实验性定价表解析器仍默认关闭（`VMRACK_ENABLED=0`），待真实响应验证后开启。旧版已知 PID WHMCS 购物车探测也仍默认关闭，避免与目录扫描重复请求。
- 发现服务默认启用，单商家默认 300 秒一轮、每请求至少间隔 10 秒、每轮最多 12 页，全局并发 4；库存缺失和 HTTP 失败不自动变成缺货。`DISCOVERY_ENABLED=0` 可关闭新官方目录发现；`data/monitor.json` 中 `disabled_merchants` 可以停止对应目录、详情及自定义 JSON 工作者。OVH 等其他主适配器各自使用环境变量开关。修改配置后需重启。
- `custom_json` 默认空列表。新增商家公开 JSON 适配可配置 `id`、`merchant`、`url`、`rows_path`、`id_field`、`name_field`、`state_field`、`states` 和 `timestamp_field`，或经核实后设置 `direct_freshness: true`。默认只接受显式映射的状态，须使用已登记 HTTPS 主机，不能猜测接口字段；不需要登录凭据。绑定使用来源前缀和稳定上游标识。不要填写未验证的接口或将未经授权的数据源加入自动监控。
- `GET /api/merchants` 返回档案覆盖、有效库存覆盖、直连覆盖；`GET /api/history?id=商品ID` 返回最近 100 条库存变化和 100 条来源报价变化。报价按来源保留历史，旧参考价不会写成观察到的实时价格。网页支持商家、商品类型、库存来源、地区、线路、报价币种、账期、价格过滤和历史详情。尚未进行大规模商品库性能测试，列表仍在客户端筛选分页。

## P3：Telegram 条件订阅与通知健康度

`/watch merchant=dmit keyword=MALIBU|CORONA`：同一条件内 `|` 表示 OR；不同字段之间 AND。

`/watch merchant=ppflight currency=USD cycle=year max_price=50`：优先匹配当前库存来源的近期可解析报价；官方接口不含价格时，可使用同一商品 ID 的其他近期有效来源报价（通知注明来源）。参考价、目录报价、未知价格和不同币种/账期不参与通知价格匹配。不换算货币。

支持 `merchant`、`keyword`、`region`、`kind`、`route`、`currency`、`cycle`、`max_price`；含空格的值使用引号。`/rules` 查看并点击取消，`/unwatch 编号` 删除，`/subscriptions` 管理单品订阅，`/stop` 清空所有订阅。默认零订阅，单品与条件订阅命中同一事件只发一次。通知有效期默认 120 秒，发送前重新检查订阅、库存和报价。Telegram 429 尊重退避，永久错误停止重试，网页显示队列聚合计数，不暴露 chat ID。

## P0 / P1 实现

| 数据源 | 默认 | 实现 | 实际联调状态 |
| --- | --- | --- | --- |
| Akile | 开启 | 官方公开商店 API，地区/节点/套餐独立标识，明确库存数量及预售标志 | 已针对真实合同修复；空节点不推断库存 |
| PPFlight | 开启 | 官方公共库存 API，严格 schema、PID、UTC 时间、销售开关、ETag、304、429/503 退避 | 已通过真实联网快照诊断 |
| StockPing | 开启 | 商家健康与商品快照，SSE、事件长轮询、持久化游标、补偿、去重 | 快照及 SSE 握手通过；实际补货帧仍待验收 |
| KunAI | 开启 | 备用快照；主源快照异常时尝试备用事件流 | 快照及握手通过；与 StockPing 共用商品 ID，不能独立交叉验证 |
| WHMCS | 关闭 | 已有官方购买链接的已知 PID，低频轮询及明确库存信号识别 | 实验性；真实有货、缺货、验证码、停售页面均需验证 |
| VMRack | 关闭 | 官网公开定价表，区分型号、区域和账期；仅识别明确库存标记 | 实验性；真实 HTML 结构及有货信号未验证，公开页面未必覆盖全量商品 |

### 可选低频补充来源

`BUHUOLE_ENABLED=1` 可启用补货了的公开只读目录和小时级快照，默认关闭，仅在符合来源使用条件的私人部署中启用。默认观察 VMRack、Akile、BuyVM、Nosla、SpartanHost；每 600 秒检查，商品观测最长有效 90 分钟，保留原始 key、来源和观测时间。它不发送即时补货通知、不计入实时/直连覆盖、不会把参考价当成近期报价。项目未打包该站的商品目录，数据不默认再发布。

### 状态策略

- 每个商品/来源分别保存库存状态、上游观测时间、本地接收时间、TTL、来源 ID；网络异常不等同缺货，过期状态不再显示实时库存。
- Akile、PPFlight、OVH、VMRack 的有效官方观测优先；新官方目录 / 详情与已配置 JSON 其次；StockPing、KunAI、旧 WHMCS 作为后续来源。PPFlight 明确的暂不可用或暂停销售状态不会被较低优先级的「有货」覆盖。
- 首次观测、过期恢复、主备切换不生成补货。只在同一当前有效来源发生已确认的缺货→有货变化时通知。这是为减少误报而选择的保守策略，可能漏掉恰好发生在故障或切换期间的短暂补货。
- StockPing/KunAI 需要可信上游观测时间及商家健康证据，不能将本地 HTTP 接收时间当作上游采集时间。字段不匹配时可保留可识别商品档案，但不发送通知；检测到分页或 ID 冲突时拒绝将不完整目录当成完整快照。
- SSE 和长轮询事件按来源持久化；初次启动从历史游标追赶但不回放历史补货；已有游标断线恢复时只接受仍在 TTL 内的事件。SSE 在有效快照后独立连接，不阻塞于历史游标追赶；长轮询同时负责补偿和游标恢复。长轮询与 SSE 使用语义去重。未验证字段的事件不会触发通知。
- Panstar 默认要求两次不同时间的同状态观测，间隔至少 20 秒，用于减少已知短时抖动；通过 `CONFIRM_MERCHANTS`、`CONFIRM_GAP` 调整。其他正常商家不增加此确认等待。所有商品默认 20 秒重复补货冷却。
- Telegram 队列持久化，发送前检查订阅、最新库存状态和事件时效，失效通知跳过；429 退避、永久错误不反复重试。网络断开后的 Telegram 发送仍可能发生极少量重复（外部发送已成功但本地未提交的故障窗口）。
- 历史套餐档案不会自动删除；参考价格/规格保留，不代表当前结算价格。KunAI 的推广链接不直接发布；有已知官方购物车的商家仅生成对应直接链接。

### 商品映射

72 个原始种子档案完整保留；新增官方参考档案后总计 88 条（原有 84 条未覆盖，新增 4 条有出处的档案），其中 43 条有 PID。相同商家的明确 PID 用于关联；没有 PID 的历史优惠不能按名称猜测绑定。`data/monitor.json` 的 `bindings` 可手工建立**经核验**的映射。例如（仅是格式示范，63 并未核实为 LIFT S2）：

```json
{
  "whmcs_merchants": ["bwh", "dmit", "greencloud"],
  "bindings": {
    "ppflight:63": "ppflight:archive:lift-s2"
  }
}
```

不要直接采用示例映射。配置键为 `来源名:上游标识`。PPFlight 上游标识为 PID；StockPing/KunAI 为 `规范商家:原始商品 ID`（如 `stockping:dmit:dmit:186`）；WHMCS 为 `商家:PID`；VMRack 为 `型号|区域|原始价格及账期`。配置目标必须存在且属于同一商家。若之前已经创建了单独的实时商品档案，修改绑定不会自动迁移其订阅；重新核对并订阅正确的历史档案。源 ID 映射保存在 SQLite `source_ids`。公开隐藏套餐、续费特价、已停售商品可能没有可用监控入口，保留待核实。

### 环境配置

参考 `.env.example`。StockPing/KunAI/PPFlight/Akile 可独立禁用；Akile 使用 `AKILE_ENABLED=1`、`AKILE_INTERVAL=60`（最少 30 秒）；`SSE_ENABLED=0` 使用长轮询。`POLL_INTERVAL` 默认 30 秒，`KUNAI_INTERVAL` 60 秒，`OBSERVATION_TTL` 默认 120 秒（每个来源的有效期同时考虑其自身轮询间隔）。PPFlight 不低于官方建议 30 秒。WHMCS 和 VMRack 均需在真实样本验证、确认允许轮询后才设置 `WHMCS_ENABLED=1` / `VMRACK_ENABLED=1`；WHMCS 仅 GET 已知官方商品配置页，不扫描 PID、登录、提交订单或绕过验证码。独立官网请求共享商家级限流，遇到限流遵守 Retry-After。可在配置中缩小商家范围。

## 自检与联调

```sh
python -m unittest discover -v
# 不写入生产数据库，不发送 TG；需要公网正常的服务器和 Python 3.10+
python tools/check-sources.py --events --report verification/live.json
# 对已运行的服务检查 58 家同时具有有效库存
python tools/verify-running.py --require-merchants 58 --wait 600 --report verification/acceptance.json
# 收集实际响应及 HTTP 状态，便于定位 schema 问题
sh tools/probe-sources.sh
```

自检用临时数据库，显示有效库存数量；`check-sources.py` 指定 `whmcs` 时会针对多个已知商品执行低频 GET，可能耗时较长。探针采样只访问公开路径，SSE 抓取 12 秒超时属正常。分享采样压缩包前自行检查内容，不应包含登录凭据。若真实 API 使用未覆盖的字段或分页协议，需依据实际响应修改适配器，不应放宽时效校验来制造「有货」结果。

网页 `/api/products`、`/api/status`、`/api/events`、`/api/export.csv`；Bot `/start` 默认零订阅、`/search MALIBU`、`/subscriptions`、`/stop`。`/api/status` 具有逐来源状态、最近成功时间、有效覆盖数和待核实档案数。网页通过 `/api/dashboard` 每 15 秒一次刷新，失败时隐藏过期库存及近期报价；支持多词搜索、库存/历史快捷筛选、同币种同账期价格排序及移动端商品卡片；Telegram 队列每秒检查，端到端实际延迟取决于上游、网络与 TG API，不承诺秒级。

### 数据库备份

升级前可在运行中的容器使用 SQLite 在线备份（包含已提交 WAL 事务），避免直接复制活跃数据库文件：

```sh
docker compose exec -T radar python tools/backup-db.py /state/radar-preupgrade.db
docker compose cp radar:/state/radar-preupgrade.db ./radar-preupgrade.db
chmod 600 ./radar-preupgrade.db
```

备份文件含订阅用户 ID 和运行状态，需私密保存，绝不上传公开仓库。脚本拒绝覆盖已有文件。恢复时须先停止服务，备份现存数据库，并在同一卷中用已核验的备份替换数据库，清理旧 WAL/SHM 后再启动；不要直接覆盖运行中的数据库。真实生产恢复演练和生产环境验收仍待完成。

### 长时间验收与预览镜像

在部署机器上对已运行服务执行（进程应持续运行，报告不会自动覆盖）：

```sh
python tools/soak.py --hours 72 --minimum-merchants 58 --fraction 0.99 --report verification/soak-72h.jsonl
```

这是库存覆盖的 72 小时验收工具，不代表已完成 72 小时运行，也不验证 Telegram 实际发送。GitHub Actions 的 `Build and publish preview image` 在 main 的推送构建及回归通过后自动构建 AMD64/ARM64 预览镜像，也支持手动触发。使用完整提交哈希的 GHCR 标签，不创建 `latest` 或正式发行标签。镜像是否可拉取以实际工作流及包访问权限为准。Compose 默认继续从源码构建，并限制权限、根文件系统写入及日志大小。

### 直接部署已验证的预览镜像

如果使用镜像而非本机编译，保留项目目录、`.env`、`data/monitor.json` 和原卷。以下为已成功构建并推送的不可变预览标签示例；升级时在 Actions 中确认目标提交的镜像发布成功后替换标签。若 GHCR 包需要权限，请自行配置只读登录凭据。

```sh
export RADAR_IMAGE=ghcr.io/wirelouis/vps-rader:preview-b637e6ed98533ccc0f88ff300a2fdc854ca8aca0
docker compose -f compose.yaml -f compose.image.yaml pull radar
docker compose -f compose.yaml -f compose.image.yaml up -d --no-build
```

### 真实 Telegram 投递验收

在已配置 Bot Token 的部署机器运行。只检查 `getMe` 时不发送消息。要验证真实投递，先在 Bot 私聊发送 `/start`，然后将下方变量替换为自己的已允许私聊 ID。显式测试使用临时 SQLite 库创建一条模拟补货，经真实 outbox 发送醒目标为测试的消息，不修改生产订阅或真实库存；API 确认送达不代表用户已阅读。不要将凭据或聊天 ID 上传到 GitHub。

```sh
docker compose exec -T radar python tools/verify-telegram.py
# Explicitly send one synthetic test notification:
docker compose exec -T radar python tools/verify-telegram.py --send-test --chat-id "$RADAR_TEST_CHAT_ID"
```

真实凭据、私聊接收及 72 小时实际运行需要部署环境；本仓库测试使用隔离模拟传输，不声称真实 Telegram 已验证。长稳工具支持 `--require-merchant-ids akile,hostdare`，同时检查指定商家和数量。`/api/summary` 不返回商品列表，供持续监测使用。

## 参考与边界

- Akile 官方 API：<https://api.akile.io/swagger/ui/index.html>；商店：<https://akile.ai/zh-cn/shop/server>（已核对价格为人民币分、周期 1/12；当前每个套餐保留一个可过滤报价，月付优先、年付次之，其他周期不猜测）。
- PPFlight 官方 FAQ：<https://www.ppflight.com/faq-page.html>
- StockPing API 发布帖：<https://www.nodeseek.com/post-1088748-1>
- KunAI API 说明：<https://ai.ikunl.net/v1>
- VMRack 官方定价页：<https://www.vmrack.net/zh-CN/pricing>
- Panstar 抖动排查：<https://www.nodeseek.com/post-1102224-1>

未复制第三方完整目录、未绕过访问限制。进一步对外发布需确认第三方数据再发布许可、真实接口契约、实际购买链接和运行稳定性。P4 首要验收目标是获得真实来源样本、明确库存信号及独立覆盖；尚未通过该门槛。

### P6 联网合同修复

2026-12-07 GitHub 公网探针实际返回 39 家、1,784 个聚合商品，StockPing 与 KunAI 的商品 ID、商家和名称完全一致。修复九个商家别名，使用结构化 `price.amount/currency/cycle`、`spec_text` 和 `last_checked`；仅同一来源 ID 与商家/名称相符时共用商品。旧数据库保留商品主键和订阅。OVH 法国站只请求实际型号代码（含 Local Zone），不把价格折扣、附加项当成商品。地域推断仅为检索提示，带有 `region_inferred` 标记；上游声明延迟不等于秒级库存。详细的正式回归结果以 GitHub Actions 为准。
