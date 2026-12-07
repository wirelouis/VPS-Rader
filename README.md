# VPS Radar · VPS 雷达

自托管的 VPS 套餐档案、库存监控与 Telegram 订阅服务。关注历史特价，也能筛选当前可购套餐。轻量 Python + SQLite，运行时不依赖 Redis、Node.js 或浏览器。

[发行版本](https://github.com/wirelouis/VPS-Rader/releases) · [构建与验收](https://github.com/wirelouis/VPS-Rader/actions) · [容器镜像](https://github.com/wirelouis/VPS-Rader/pkgs/container/vps-rader)

## v1.0 的功能与支持范围

- 实时事件流、快照与断线补偿；PPFlight、Akile、CubeCloud、OVH 等独立官方库存适配。
- 58 家目标商家目录、88 条预置档案（含历史特价）；运行时发现更多商品。不是 58 家全量实时库存承诺。
- 地区、线路、币种、账期、价格、历史款与库存筛选；价格/库存变化历史。
- Telegram 私聊单品关注、AND/OR 条件订阅、网页管理、主动测试通知。
- 独立来源健康度、实际覆盖报告、备份、自检和长时间验收工具。

普通发行验收要求 **46 家具名商家**的快速库存基线、6 个核心来源、4 个直连商家诊断、60 秒真实联网采样、离线回归、桌面/移动端浏览器和双架构镜像。完整 58 家快速覆盖仍有独立严格验收；真实 Telegram 与 72 小时长稳需部署者使用自己的环境验证。详见 [SUPPORT.md](SUPPORT.md)。实际库存和价格以商家结算页为准。

## 快速安装（Docker Compose）

在 [Releases](https://github.com/wirelouis/VPS-Rader/releases) 下载对应版本的 `vps-radar-v1.0.0-deploy.tar.gz` 并解压，在解压目录执行：

```sh
cp .env.example .env
# 可选：编辑 .env，设置 TG_BOT_TOKEN、TG_BOT_USERNAME、TG_ALLOWED_CHAT_IDS
docker compose pull
docker compose up -d
docker compose logs -f radar
```

发行部署包的 `compose.yaml` 使用 `ghcr.io/wirelouis/vps-rader:1.0.0`，支持 AMD64 与 ARM64；默认 `127.0.0.1:8080`。远程服务器推荐 SSH 转发 `ssh -L 8080:127.0.0.1:8080 user@server` 或可信 HTTPS 反向代理。若 GHCR 包要求权限，请使用你自己的有 `read:packages` 权限的凭据登录后拉取。不要公开 Bot Token、数据库或配对码。

仓库主分支默认 `compose.yaml` 使用 `ghcr.io/wirelouis/vps-rader:latest`。main 每次完整构建与回归通过后，自动发布 AMD64/ARM64 双架构镜像并更新 latest；保留同一提交的 `preview-<commit SHA>` 标签供回滚，旧正式版本号标签保持不变。失败或已被新提交取代的构建不会更新 latest。不需要本地构建，可在原项目目录保留 `.env`、`data/monitor.json` 及数据卷，执行 `docker compose pull && docker compose up -d --no-build`。可通过 `.env` 中的 `RADAR_IMAGE` 指定其他已发布的镜像。

从源码运行（例如开发调试）：

```sh
git clone https://github.com/wirelouis/VPS-Rader.git
cd VPS-Rader
cp .env.example .env
docker compose -f compose.build.yaml up -d --build
```

在已检出的仓库直接拉发行镜像：`docker compose -f compose.release.yaml up -d`。完整安装、升级、备份、回滚、故障排查见 [INSTALL.md](INSTALL.md)；开发与具体适配器说明见 [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)（保留 v1.0 前历史开发记录）。

## Telegram 与网页

在 Bot 私聊发送 `/start`；默认零订阅。`/search MALIBU` 搜索套餐，`/subscriptions` 查看单品关注，`/web` 获取一次性配对码（5 分钟有效）；网页「订阅管理」可编辑、暂停、删除规则、预览匹配与发送测试通知。`/webstop` 撤销网页授权，`/stop` 清空订阅。

```text
/watch merchant=dmit keyword=MALIBU|CORONA
/watch merchant=ppflight currency=USD cycle=year max_price=50
```

同一字段用 `|` 表示 OR，字段之间 AND。价格条件只匹配可解析的近期报价，不将历史参考价格当作实时价格；不自动换算汇率。支持 `merchant`、`keyword`、`region`、`route`、`kind`、`currency`、`cycle`、`max_price`。可按需修改 `.env` 及 `data/monitor.json` 后重启服务。

## 自检与真实运行验收

```sh
# 无需 Token，不发送消息
python -m unittest discover -v
python tools/benchmark.py
python tools/check-sources.py --events --report verification/live.json
# 已运行服务：严格全 58 家门槛（未达到将非零退出）
python tools/verify-running.py --require-merchants 58 --wait 600 --report verification/acceptance.json
```

`/healthz` 检查 HTTP 存活，`/readyz` 检查有效库存，`/api/version` 返回版本，`/api/summary` 返回库存覆盖与来源健康度。详见 [SUPPORT.md](SUPPORT.md)。库存未知、预售、错误及过期观测不等于缺货。首次观测、主备切换和过期恢复不发补货通知。该保守策略可能漏掉故障期间的短暂补货；不承诺上游采集或 Telegram 传输延迟。可选小时级来源默认关闭，不能触发即时补货提醒。

## 文档

- [安装、升级与运维](INSTALL.md)
- [支持范围与已知限制](SUPPORT.md)
- [版本变更](CHANGELOG.md)
- [安全与隐私](SECURITY.md)
- [历史开发记录](docs/DEVELOPMENT.md)

### 生产部署诊断

网页「数据源 → 导出诊断」可下载当前实例的版本、覆盖率和公开来源失败原因；不含 Token、订阅或聊天 ID。诊断请使用实际部署实例，而不是 GitHub Actions 的网络结果。预览版本 `1.0.1-rc.1` 增加独立商品故障隔离，常规联网验收延长至 5 分钟。正式版标签不覆盖。

### 生产导出整改（P0–P2）

- 以真实库存观测为准，区分仅档案、检查未确认、有效库存过期及源明确暂停。未知不触发补货。
- 新安装默认启用有界 WHMCS PID 补测（每商家每轮默认 4 个，优先一个单品关注、其余轮转）。现有 `.env` 若为 `WHMCS_ENABLED=0`，需手动改为 `1`。新增 AkkoCloud、Gomami、咸鱼云和 GreenCloud 商品详情候选，尚须部署环境验证；不承诺全量覆盖。
- 官方商品详情支持 `/billing/store/` 和 `index.php?rp=`，只匹配唯一精确商品 URL，保留历史档案和已有映射；冲突隔离。
- 地区别名标准化；分类编号与线路分离；已知 BuyVM 软件条目不参与搜索/订阅；显式特价标签分类。原始值保留在导出字段中。
- `/api/status` 的 `delivery.latency` 提供最近最多 200 条真实 Telegram 成功投递的队列到投递、观测到投递 p50/p95/max，旧记录不补造延迟。

生产 CSV 基线：2,628 条、53 家；明确库存 651 条、9 家。新增候选不算实时覆盖。另见 `docs/PRODUCTION-P0-P2.md`。


### 生产环境排查与恢复（1.0.1-rc.2）

2026-12-07 14:20 CST GitHub 联网检查：StockPing 与 KunAI 各 1783/1784 条明确库存，覆盖 39 家；PPFlight 14/14 条。14:25 CST 生产 CSV 的 1776 条 StockPing 档案无来源观测。两者不能互相替代。

- 数据源 → 导出诊断：新增核心接口 HTTP 状态、DNS/超时/TLS 等错误类型、响应 Date/Age、请求延迟、上游商品时间与逐商家失败原因。无 Token、账户、查询参数或原始响应体。
- KunAI 备用事件通道仅在 StockPing 的快照、事件通道和备用商品覆盖均正常时待机；部分商家故障不再导致整个备用通道停用。
- 单个坏事件的身份冲突不再阻塞其他事件或游标。没有放宽明确库存、观测时间、去重或补货规则。
- 若生产仍无库存，运行下列只读诊断（临时数据库，不发送 TG，也不修改生产库），将终端报告或网页导出的诊断 JSON 用于定位原因。

```sh
docker compose exec -T radar python tools/check-sources.py stockping kunai ppflight --http-evidence --events --report /tmp/radar-live.json
docker compose exec -T radar cat /tmp/radar-live.json > radar-live.json
```

### 1.0.1-rc.3

生产校时后实测 47/58 商家、2273/2759 有效库存。SHLII 按维护策略退出，目标调整为 57 家；旧订阅可取消，历史不删除。新版使用单进程优先写入准入、时钟异常告警、PPFlight 临近过期强制重新请求。首页默认有货优先、收藏、筛选条件标签、每页数量、状态卡快捷过滤、从筛选跳转订阅、分组数据源及通知延迟和数据库指标。收藏保存在当前浏览器；不等于 Telegram 关注。现有配置仍保留 WHMCS_ENABLED=0；未验证官方库存不算实时覆盖。

剩余商家：优先官方库存；如只需低频参考，可在允许的数据使用范围内启用 `BUHUOLE_ENABLED=1`（默认仍关闭；新配置仅 VMRack、Nosla、SpartanHost）。低频数据不参与即时补货通知或实时商家覆盖。网页订阅的测试通知返回 Telegram API 确认耗时；此值不同于实际补货延迟。

### 1.0.1-rc.4 · 库存工作台

重新组织桌面筛选侧栏与手机端列表/卡片、快捷地区/线路、价格账期、同币种月均显示与排序、收藏和订阅入口。主题和视图偏好保存在当前浏览器。`/api/activity` 及 dashboard.activity 提供本实例最近 24 小时真实记录的补货/售罄变化（最多显示最近 100 条；不回填第三方历史、不统计首次观测）。原始报价、库存可信度、商品 ID 和通知规则保持不变。无可靠跨币种汇率时不做统一人民币排序；未标准化参考价不参与价格筛选。

移动端将搜索置于筛选之前，常用地区与线路直接可点，其他条件可折叠；明确币种和付款账期的预算预设可直接转为原有条件订阅。

### 1.0.1-rc.5 · 统一商品信息

品牌图标由独立只读工作流从明确商家域名采集，转为本地 PNG，保留来源及 SHA-256；无法获取或疑似通用控制面板图标时显示首字母标记，不冒充官方 Logo。地区旗标来自固定版本 flag-icons（MIT，版权见 `web/flag-icons-LICENSE.txt`）。所有图标由本实例提供，浏览时无需请求外部 CDN。

商品 API 新增只读 `display` 视图：CPU、内存、硬盘及类型、流量、带宽、地区和线路标签。按既有上游 1024 进位约定做展示换算；原始字段仍保留，缺失或冲突时不猜测。线路标签来自目录明确声明，不是实测线路，不把 BGP 等同于三网优化。现有商品身份和库存规则不变。`python tools/audit-presentation.py export.csv` 检查实际导出结构化覆盖。

默认卡片视图按统一的品牌、地区、套餐名、五格配置、线路标签、价格、库存和操作层级布局；桌面列表可切换。全商家快捷栏显示收录数。地区旗标按机房而非品牌国籍；没有可信地区时不猜。长标题最多两行，详情完整保留原始字段。线路订阅仍支持原有文本条件并兼容标准标签拼写，地区条件带入订阅后请确认匹配范围。DediRock 仅作为公开配置格式测试样例，不新增监控覆盖。

资产来源：首轮 57 个注册商家中的 45 个取得官网图标；参考 DediRock 图标单独保存，不增加注册商家。无法取得官网图标时允许使用用户提供 PickMyVPS 网页存档中具有明确商家名称绑定的品牌标识，记录为 `reference`，不能称为官网验证。仍缺图标时首字母回退。CPU、内存最小值筛选只用于浏览，转订阅时明确提示未带入；不默默扩大规则范围。

第二轮补采实际结果：现有注册商家 49/57 个官网图标、25/25 地区旗标，另含非监控示例 DediRock 图标。Bocchi、CloudSilk、DediOne、FlawlessNode、HighEndNetwork、PQS、RadoNet、RFCHOST 尚无可验证的图标文件，显示首字母标记。图标采集失败不影响库存监控；运行时无需外网资源。

### 1.0.1-rc.6 · 库存浏览与连接恢复

库存页面使用地区层级和筛选联动计数；明确有货与总数，不把未验证/过期记录算作缺货。新 `/api/dashboard?view=compact` 省去重复观测和历史报价数组，原 `/api/dashboard` 保持兼容。JSON 按客户端能力 gzip 压缩；并发 dashboard 请求共享极短缓存（最多 1.5 秒，且不能跨库存或报价有效期），取消请求不会误报上游故障。新增快照时间、明确过期时间与诊断 dashboard 耗时。地区标准代码支持国家/城市以及欧洲、其他、未知地区的条件匹配，旧原始字段保持不变。图标继续按可核验的官网或注明出处的参考图标补齐。

首页品牌、地区计数随其他筛选联动，默认展示有货/套餐总数；选择有货/缺货/待确认时展示对应套餐数。国家—城市两级筛选（包括欧洲与其他地区）使用标准地区代码，不把未知地区猜成具体机房。商品只显示有货、缺货、待确认；没有可靠数量字段时不显示“剩余 N 台”。网页使用 25 秒超时、2/5/10/20/30 秒退避重连、网络恢复及重新进入页面时即时刷新；单次超时不清空商品，历史库存仅保留至原始有效期，已过期的状态自动降为待确认。数据源状态和网页连接状态独立显示。

补充核验：GreenCloud 缺失地区的已知系列代号按官网机房目录进行展示归类（如 TX/Dallas、IL2/Chicago、SGDC2/Singapore），不会改写原始字段或猜测 CA 等有歧义的代码。新增 2,800 条合成商品、8 个并发浏览请求的接口压缩与缓存基准测试。图标当前已保存 52/57 家真实品牌标识（其中 FlawlessNode 来自官方公告频道）及 43 个旗标；另对 CloudSilk、PQS、RFCHOST 的官方公告频道图标进行公开只读复核。

最终品牌资产复核：57 家监控商家中，55 家具有来自官网或官方公开频道等可追溯来源的图标，另含 DediRock 示例图标；CloudSilk、PQS、RFCHost 使用官方频道头像。Bocchi 和 HighEndNetwork 尚无可靠可用图片，保留品牌文字占位，不伪造 Logo。地区旗标共 43 个。

### 1.1.0-rc.1 · 公共订阅与商品目录

清理展示文案；无可靠地区、线路不占用卡片空间，未知机房仍在全部套餐中可搜索，不作为独立公开地区。真实其他地区单独分组。三网优化支持 VMISS TRI（[东京](https://app.vmiss.com/store/jp-tokyo-tri?language=chinese)、[洛杉矶](https://app.vmiss.com/store/us-los-angeles-tri?language=chinese)）、[PPFlight LIFT/GLIDE/CN2](https://status.ppflight.com/)及明确的三运营商优化组合；普通 BGP、单一线路、通用营销词不算三网优化。DMIT Pro 按[官网网络系列](https://www.dmit.io/pages/cloud-instance)映射 CN2 GIA，不将所有 DMIT 产品强行归为三网。新增地区候选证据与统一线路匹配，保留原字段与身份。实时目录审计不改生产数据库。

公共 Bot 第一阶段：部署者仍只配置一个 `TG_BOT_TOKEN`；启动通过 getMe 自动识别用户名。`TG_MODE=legacy` 保留既有访问策略，显式 `TG_MODE=public` 开放访问（设置白名单仍会限制），`TG_MODE=private` 仅允许白名单。建议部署 HTTPS 并设置 `RADAR_PUBLIC_URL=https://你的域名`，公开网页连接使用独立的浏览器凭证、Telegram 确认和 HttpOnly 7 日 Cookie；传统配对码作为兼容入口。用户可在 Bot 内选择商家、管理订阅、测试消息，也可在网页使用配置下限和 AND/OR 关键词条件。库存判定和发送前复核仍保持原逻辑。未配置真实 Bot 时仅执行模拟回归，不发送真实通知。

真实目录审计追加：ByteVirt [土耳其](https://bytevirt.com/store/vps-tr-kvm) / [日本](https://bytevirt.com/store/vps-jp-kvm) / [台湾 ISP](https://bytevirt.com/store/tw-isp-vps)、GreenCloud [BudgetKVMCA-2/3](https://greencloudvps.com/billing/store/budget-kvm-sale) 的 Toronto，V.PS Tallinn、HongKong、New-Jersey、机房商品 slug 等实际漏判样本。多地可选或没有可靠地区的套餐不虚构机房。订阅页面商家、地区和线路支持下拉选择及可移除多选标签；单品订阅仍需用户确认；连接请求可在同一浏览器标签页刷新恢复，Telegram 连接凭证不进入 URL。公开 HTTP 端点使用一次性双凭证、频率限制、7 天 HttpOnly 会话；公网部署必须启用 HTTPS。新增多用户与授权回归测试。

### 1.1.0-rc.2 · 线路覆盖口径修订

三网优化表示产品系列面向电信、联通、移动三个网络提供优化接入（可以共享优质回程，也可以各走不同线路），不等于三网各自优化或实际测速保证。三网直连仅描述路由方向，不自动算作三网优化。新增独立快捷筛选；已有三网优化订阅自动使用新口径。`network_profiles.py` 保留按商家、精确产品系列/机房、公开证据来源和证据类型的规则，避免泛化单一线路、普通 BGP 或营销词。证据截至 2026-12-07；第三方测评/目录是分类依据，不是本站实时测量。包括 BWH DC6/DC9/Box/东京/阿姆斯特丹、DMIT Pro 和 LAX EB、VMISS TRI/洛杉矶 9929/CMIN2/CN2、DataWave LAX Premium、VMRack L2/L3、Panstar 指定系列、Zgo LA Optimised、GoMami LAX/JPN Pulse。BWH 具体可选机房不因 E-Commerce 套餐名直接判为优化，未选机房的明确可迁移计划显示“可选三网优化”；已知普通机房排除。DataWave LAX Premium 只确认覆盖，不宣称当前所有节点都走完全相同的三条线路；DMIT HKG EB、DataWave JP Pro 等缺乏充分三网证据暂不扩大归类。库存真值、报价、产品 ID 和订阅数据库不改。实证审计逐商家比较并列出命中规则、未确认机房与各自优化数量。

同一线路描述列出三个精品骨干时，仅归类为三网优化；进一步判定各自优化需要明确的运营商路径分配或对应产品系列证据。BWH SLA 商品优先按其产品系列处理，不因物理机房名称误判为 DC9。补充固定 Box、SakuraBox、Fremont、Dubai 地区识别。

### 1.1.0-rc.3 · 商品字段与筛选一致性

读取实际 StockPing 结构化 CPU、内存、硬盘、流量和端口字段，保留原始描述；缺少账期的原始报价可展示但不参加预算筛选。具体线路与搜索别名分离：CN2 包括 CN2 GIA/GT 与 AS4809，9929 查询包含联通精品相关别名 CUII/CUGVIP/AS10099，CMIN2 查询兼容 CMI2/AS58807；不把 AS4809 自动升级成 GIA。按公开商品系列说明补充 PPFlight LIFT/GLIDE、VMISS LA TRI、DataWave LAX Premium、GoMami FRA/JPN Pulse 和 PanStar 指定系列线路；引用记录在 network_profiles.py，不复制参考站完整价格库。仅在已核验商家域名内去除推广参数，保留商品及机房参数；无可信 SKU 链接时只提供明确的官网入口。目录信息不足且无有效库存的行保留在数据库，不默认展示。实际源仍缺失的字段不得杜撰。

首页筛选同类 OR、跨类 AND；商家、地区、线路支持点击添加、逐项移除与单项清空。地区父级点击子级收窄，其他地区条件保留。所有库存快捷数字由当前筛选数据计算（仅排除库存状态本身）；库存模式与收藏/特价模式互斥，顶部高亮由当前页面与模式统一控制。纯空且待确认的商品默认不展示，可在高级筛选选择“显示资料不完整的套餐”；所有数据库与导出记录保留。详情采用价格/库存、配置与线路、购买和订阅、库存/价格历史，默认隐藏原始技术信息。真实无数据的指标不占空间。新增桌面/移动多选、状态互斥、动态计数与详情回归。


### 可选小时级库存补充（不替代实时监控）

标准镜像不包含浏览器或第三方目录。对于 VMRack、NoSLA 等只有有限公开库存信号的商家，已有补货了只读 API 适配器：其[接口文档与引用许可](https://www.buhuole.com/api-docs)说明可免费通过公开接口读取并带来源引用，其他使用方式并不自动取得授权。仅在符合该许可及原始来源条件的自用部署中，按需在本机 `.env` 设置 `BUHUOLE_ENABLED=1`，通过 `data/monitor.json` 的 `buhuole_merchants` 选择覆盖商家。默认关闭，不附带或再发布第三方数据集。

库存快照每小时发布，读取频率默认十分钟，保留产品 key、来源链接与实际观测时间；过期或未知观测不得当作有货/缺货。补充库存单独标注为低频，不计入实时商家数，也不触发实时 Telegram 补货推送。已存在的商品只在唯一精确官方产品链接且无地区/价格冲突时绑定，未验证的历史档案仍保持独立。可使用 `python tools/probe-supplement-coverage.py` 检查接口当前的可用覆盖，不会发送通知或导出第三方目录。

现有部署的 `VMRACK_ENABLED=0` 会优先于新的默认值；如需要直连采集，请明确设为 `VMRACK_ENABLED=1`。商家页面若返回 403、登录要求或未发布库存信号，仍报告未确认，不绕过限制。


### 当前监控目标：54 家

RackNerd、RFCHOST、PQS 与此前停止监控的 SHLII 不再参与活跃商家统计、库存轮询或通知；升级保留数据库中的历史记录及旧订阅身份，未发送的退休商家通知取消。旧订阅仍可在订阅管理取消。旧版配置包含退休商家时会被忽略，不需要清空数据库。

新增 [星空 VPS 公开 API](https://spacevps.cc/api) 补充来源，针对 EVOXT、LightLayer、LisaHost、VMRack。默认开启（`SPACEVPS_ENABLED=0` 可关闭）。来源允许使用及引用，保留来源链接和数据时间。只接受明确的、时间有效的上游库存，且归为低频补充，不触发即时推送。目录中的 null 只可补充能唯一匹配的既有套餐配置；LisaHost 精确官方 PID 另可作为待直连核验的商品入口，不因目录存在就增加有效库存数量。NoSLA、VMRack 的补货了来源仍按许可选择启用。完整验收须以 54 家真实监控和生产逐项诊断为准。

### 当前监控目标：50 家（取代上方历史记录）

2026-12-07：LisaHost、EVOXT、LightLayer 经多次直连和公开接口核验，尚无稳定且可明确验证的库存来源，按维护策略退出，与此前退出的 RackNerd、RFCHOST、PQS、SHLII 一致。已保存的历史记录与订阅可取消，不参与活跃列表、库存轮询、覆盖统计或补货通知。新版浏览器库存快照使用独立键，避免已退休商家从旧缓存恢复。SpaceVPS 仅保留 VMRack 可选元数据补充，默认关闭。NoSLA、VMRack 仍保留：启用已验证的小时级来源须在自用部署的 .env 中设置 BUHUOLE_ENABLED=1。生产实时覆盖与有效库存覆盖分开报告；可用 `python tools/verify-running.py --require-merchants 50 --allow-low-frequency` 验收包含低频的覆盖率，去掉 --allow-low-frequency 则严格检查实时覆盖。尚未在宿主机完成最终验收。

### 构建与外部库存诊断分离

普通 PR 只执行一套完整离线回归（单元测试、编译、性能、实际 Docker、桌面/移动浏览器）；main 更新再执行一次。外部商家探测改为手动运行 External merchant diagnostics，直接检查不通过仍真实失败并保留报告；不再把第三方页面不可读误当普通构建失败。手动全覆盖验收的目标由旧 57 更新为 50，明确启用许可范围内的小时快照后检查有效观测；实时覆盖仍单独记录。VPSDan 公开页面调查是独立的一次性只读审计，尊重 robots 和访问拒绝，不导入第三方库存目录、不增加生产镜像依赖。

### 商品级诊断 v2

`/api/diagnostics` 导出逐商品 PID、官方链接、来源身份绑定、观测时间/接收时间/TTL、逐来源失败原因、原始配置与解析配置，并按商家、原因、缺失字段汇总。历史档案单独统计（保留总待确认数，不假报库存），旧版数据库没有记录的逐项原因明确标为未知。导出不包含 Telegram 数据、原始网页、账户凭据、自定义接口地址。关闭的已支持来源会显示 `source_disabled`，上游明确离线显示 `offline`。已有 .env 中 WHMCS_ENABLED、VMRACK_ENABLED 或 BUHUOLE_ENABLED 为 0 的部署不会因更新镜像被静默启用；私用部署可按补货了 API 使用说明开启现有开关，不增加实验性开关。新配置来自同一官方 SKU 的 CubeCloud 配置数组、OVH 目录技术字段及 HostDare 商品卡，不把 APAC 流量限制误当不限流量。

DediOne 详情页：仅精确商品 slug 跳转到同一商家、完整套餐名与配置表单相符才判断可订购；不把通用 CTA 认作库存。NoSLA 小时快照使用同一公开组、精确名称、同样 CPU/内存/硬盘和唯一匹配进行绑定，避免重复商品；未验证的补充目录不新增待确认行。现有补充来源的启用许可与真实低频标识不变。

#### 配置参考补全（2026-12-07）
仅对 HostDare 官方商品路径/PID 与名称精确匹配的 22 款套餐，以及 OVH 2027 VPS-1 至 VPS-4 在 SG/AU/YNM 的全速月流量使用官方目录参考；参考值不代表库存，不覆盖已有冲突配置。OVH 旧款及历史套餐未作推断。解析结果附 `reference_url`。SpartanHost 的明确位置式配置和速率单位、DediOne 的 Unmetered Monthly Transfer 通过解析修复。

V.PS 每小时读取官方地点页，仅按订单 ID 更新现有商品的缺失配置；SpartanHost 公开介绍页也按确切 PID/已验证别名补全。既不从介绍页读取库存，也不生成新商品。字段来源保存在 `spec_metadata`，已有配置不一致时跳过。

### 公开资料补全与限量档案
`data/researched-specs.json` 收录人工查证的精确 SKU 与公开出处（不含库存、价格或推广链接）。只补显示字段，不覆盖冲突、不产生库存事件；未查证字段不展示。已知限量/历史款若无 PID、无精确订购入口、无实时来源绑定且从未有库存观测，页面按默认缺货处理。库存 API 保留 unknown，诊断 `pending_total` 保留全部原始未确认数，`pending_actionable` 与 `assumed_out_total` 单独统计；实测库存与补货通知不使用默认缺货。403/429/503 进入跨采集器共享冷却，避免反复请求被拒站点；403 默认冷却至少15分钟，不绕过站点限制。

2026-12-07 库存缺口修复：搬瓦工公开 `/order/catalog.json` 仅用于同 PID 一致硬件配置，缺席的限量 PID 继续查精确购物车；修复 BWH/BuyVM 的明确缺货文本及 SpartanHost 已核实的 PID→slug 跳转。DediOne 加入全部六个官方 VPS 分类、优先补测未确认详情；NoSLA 仅在同组同名且 CPU/内存/盘/带宽/流量与价格无冲突时迁移既有重复 ID，保留历史/订阅。NoSLA 已撤下公开订购入口的旧黑五/特惠五个组以默认缺货显示（非实测库存，有新鲜观测时自动恢复真实状态）。配置参考补入 DataWave 黑五、港台明确标准款、GreenCloud WinPromo、Zouter SLC Lite、Akile DE9929-Lite（流量及速率有冲突不填）、DediOne。未找到明确参考的字段留空。

**2026-12-07 静态配置复核补充：** V.PS 各地点的明确 Cloud KVM / Amsterdam Storage KVM 端口规格、SpartanHost Dallas / Ashburn / Seattle 各官方订购分类的精确产品配置已按记录 ID 写入 `data/researched-specs.json`，保留资料出处、实际字段冲突保护。CMIN2 非对称端口不强行归并成单值；旧地区/旧套餐没有确切同款资料的不填。AkkoCloud、ZoroCloud 的 25 条经官方独立服务器分类确认的非 VPS 记录不参与 VPS 展示和缺配置统计；数据库记录不删除，其他 VPS 不受影响。

### 2026-12-08：补全配置与购买状态分层

论坛、实测博客和公开补货历史只作为精确商品配置参考；原始配置缺失或存在冲突时仍留空。已核对的短期订单页缺货或停售证据放在 `data/reviewed-unavailable.json`，不生成库存观测、补货事件或通知，不计入实时监控覆盖；新鲜实时观测优先。人工复核有截止日期；BWH 已审查的停售 PID 仅在返回健康完整目录且原型号及已知替代身份缺失时续期。403、超时、空白页、登录页及单独 404 不会确认停售。原有归档政策也检查同名已知替代身份。compact 接口传递可购状态，诊断另列待确认、参考缺货及停售，原始 unknown 保留。
补充 VPSME 中纽约/西雅图各四款和东京 Ultra 的历史配置，及 VPS 库存雷达公开的云悠 C.Std.B 四款不限流量证据。所有匹配均限定具体 SKU，不能覆盖原始冲突；断线时参考缺货不算作有效实时库存。

### NoSLA / GreenCloud 待确认专项

GreenCloud 固定优先读取九个已核实的官方 VPS 分类（包括 Budget、Storage、Premium、CN 优化），按明确数量判断库存；旧根目录 PID 链接以同一 PID 改走官方 `/billing/cart.php`。少量已核实的 PID/slug 别名使用原商品 ID。NoSLA 补齐官方在售组入口，套餐卡片库存标记与配置表同域解析；补货了的组链接仅在组、型号、规格一致且唯一时绑定至官方 package-ID 或旧名称哈希记录。DediOne 按维护策略退出监控，目标调整为 50 家。普通订购按钮、验证码、错误及模糊重定向均不是明确库存。参考：GreenCloud 官方分类目录、NoSLA 官方订购页、补货了公开 API 文档。

### 库存观测截止时间与来源衔接

WHMCS PID 补测采用独立商家队列，详情页与 PID 统一按最后有效观测的到期时间、待查商品数及原有请求间隔安排提前补测，保留每批上限、共享并发限制、HTTP 冷却和每商品重试间隔。健康聚合源不会被重复请求；若还有未到期的备用观测，前端接续该来源，而不是先闪为待确认。原始 TTL、库存时间和通知判断不变。真实检查失败或所有观测失效仍为待确认，区分尚未观测、检查未确认、观测已过期；上次明确库存与时间独立保留供参考，不纳入实时库存或通知。旧库自动迁移，不删除历史。DediOne 与其他退休商家一样不再采集、出现在活跃列表或参与覆盖及通知；已有订阅可取消，浏览器快照使用 50 家新范围。

### 2026-12-08：聚合库存优先

StockPing 已覆盖的 39 家商家使用 StockPing 主源、KunAI 现有备用机制；其中 PPFlight 保留独立官方库存 API。搬瓦工和 V.PS 的官方目录仅用于每小时配置补全，不生成库存观测。其他聚合商家不启动官网、详情或 WHMCS 库存直连，旧配置中的重复 PID 队列也自动剔除。启动时清理停用直连来源的当前观测、待确认状态和过时诊断，不删除商品、历史记录、订阅或上次确认库存。仍严格检查原始观测有效期；聚合源缺失或过期时如实显示待确认。11 家非聚合商家继续独立监控，不能将目录读取成功等同于库存验收通过。


### 全商家库存缺口对账

聚合主源仍保持 30 秒快照和 SSE，KunAI 备用机制不变。对已有档案、尚未绑定任一聚合源的精确官方商品地址，新增独立低频补测（每商家 300 秒、每轮至多 6 个页面、沿用原有 HTTP 共享限流及冷却），不抓取整站、不绕过访问限制、不产生即时补货通知。明确库存观测有效期最长 3600 秒，计入低频覆盖；一旦 StockPing/KunAI 出现精确绑定即停止该商品补测。GreenCloud 优先按既有分类合并请求，目录或购买按钮不是有货证明。完整聚合快照周期性对账旧 slug，仅在唯一身份、配置及价格无冲突时迁移；保留订阅、历史、旧链接及原始库存时间。403、无明确信号、上游离线和不确定的替代 PID 保持待确认。Akile 旧订购地址按精确地区/节点/计划 ID 对账。关闭 DISCOVERY_ENABLED 时同时停用此补测，无新增实验开关。


### 商品生命周期（三分类）

商品只使用 `in`（有货）、`out`（缺货）、`archived`（历史停售）三种分类。`out` 包含当前无有效购买证据的商品；`stock_verified` 区分明确库存观测与保守分类，后者不会增加有效监测覆盖、触发售罄/补货事件或生成库存时间。历史停售独立持久化，重新出现有效销售证据时恢复。重复记录合并到唯一商品，旧链接、订阅及历史记录保持可用；已被合并的旧种子不会在重启时重新导入。数据源诊断保留失败原因，不设待核验商品分类。正常的聚合源频率和 SSE 不变。


### 统一时间规范（当前版本优先于以上历史更新记录）

- 库存只使用有货、缺货、历史停售三类。正常商品专属订购入口在没有明确缺货信号时是可购证据；明确零库存优先。没有有效证据的缺货不产生库存观测或事件。
- 以 UTC Unix 整数秒持久化库存、价格、事件、停售及调度时间；延迟及服务器响应时钟头明确使用毫秒。所有面向用户的绝对时间统一为北京时间 UTC+8。
- `stock_checked_at` 为有效库存证据时间，`stock_received_at` 为该证据入库使用的本地接收时间，`stock_changed_at` 为最后一次记录的真实变化时间；`stock_time_basis` 区分商品、商家、上游事件、直连及历史未注明依据。原 `observed` 等字段暂保留兼容。无有效观测的新增时间字段为空，不凭刷新填充。价格检查、归档、快照生成与页面同步各自独立。
- TTL 使用排他截止时间 `observed + ttl + 1`，保持原有整数秒有效区间；快照、备用源接管及 HTTP 缓存不得延长旧观测的有效期。前端通过每次真实仪表盘响应的 `X-Radar-Server-Time-Ms` 校准时钟，使用单调时钟推算；不使用浏览器墙钟判定库存。无服务器时钟的离线重载只保留历史参考，不能把旧库存判为有货。
- 各数据源独立调度，成功周期按开始时间计算下一次执行，失败按实际退避截止时间执行；保留共享 HTTP 限流、队列间隔和 SSE/长轮询。来源诊断输出实际执行记录、完成时间、计划周期及下一次执行时间；商家共享快照明确标注。心跳、长轮询通信与库存采集成功区分，小时级元数据采集不按五分钟周期判断过期。
- 仪表盘后台 12 秒生成快照，浏览器默认 15 秒刷新；相对时间每秒仅更新文案。快照的 `snapshot_at` 与服务器响应时刻独立，旧快照不冒充当前库存。Telegram 补货消息以事件时间为准，发送延迟不改变事件时间。
