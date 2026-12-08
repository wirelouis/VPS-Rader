# API 契约

公共 JSON 接口不返回 Bot Token、会话密钥或完整私有接口地址。应用版本由 /api/version 提供；数据契约版本与数据库版本独立。

| 接口 | 含义 |
| --- | --- |
| /api/version | 应用、契约及数据库版本 |
| /api/contract | 公共商家、来源、状态、查询与文案定义 |
| /api/dashboard?view=compact | 浏览器库存快照、覆盖、活动、时间契约和商品别名 |
| /api/products | 完整商品数据及 normalized 标准结构 |
| /api/product?id=... | 商品详情，支持已核实的旧商品别名 |
| /api/summary | 同一时刻的库存及商家汇总 |
| /api/merchants | 商家支持与实际覆盖 |
| /api/diagnostics | 公共运行诊断及商品证据 |
| /api/history?id=... | 单品价格及库存变化历史 |
| /api/export.csv | 全部商品导出；网页导出当前筛选快照 |
| /api/activity | 最近库存事件 |

状态仅有 in/out；停售记录保留在 archived_at/archive_reason 等生命周期字段和 /api/history 的 sales_lifecycle 中，并非第三类商品。stock_verified 表示是否存在有效库存证据。stock_checked_at、stock_received_at、stock_changed_at、stock_expires_at、price_checked_at、archived_at、snapshot_at 为 Unix 秒。无可验证的新增时间字段为 null；部分旧字段保留 0 以兼容旧客户端。响应头 X-Radar-Server-Time-Ms 为当前服务器毫秒时间，不是库存时间。

标准化配置保留原始单位与旧数值。normalized 的新资源、网络方向及价格结构不根据不完整资料猜测。价格过滤使用币种、账期及当前有效报价；参考价不触发条件通知。

订阅条件：merchant、region、route、kind、keyword、keyword_all、min_cpu、min_ram、min_disk、min_traffic、min_bandwidth、currency、cycle、max_price。价格上限须同时提供币种和账期。订阅修改必须通过已授权会话；公开契约不包含私人订阅。

商家 inventory_coverage = fresh / products（无商品时为 null），products = in_stock + out_of_stock；fallback_out 为缺少有效证据的缺货子集。operation_state 描述采集任务运行情况，和覆盖率分开统计。last_stock_checked_at 表示最近有效库存观测。

### 私有账户接口

`POST /api/subscriptions` 使用同源 HttpOnly Cookie；`session` 返回会话与通知健康，`touch` 记录实际使用，`devices` 列出当前账号设备，`revoke_device` 撤销指定设备，`logout` 与 `logout_all` 撤销会话但保留订阅；`favorite`、`unfavorite`、`merge_favorites` 修改当前账号收藏。`list` 返回规则、单品关注和收藏。配对使用 `/api/connect` 的 create/status/cancel 或 `/api/session` 的一次性配对码，长期/临时会话共用凭据。响应不得包含原始会话 Token；短时连接 proof 与会话凭据独立。有效旧 Bearer 凭据仅用于兼容迁移。

`POST /api/session` 支持分组的 12 字符一次性配对码（忽略大小写、空格和连字符）及未过期的旧版长码；错误尝试受限（429）。`/api/connect` create 返回独立 request/proof 和 Telegram 深链接、二维码矩阵与有效期，不再返回数字挑战；Bot 授权后原浏览器才能领取会话，拒绝或过期均返回 expired。二维码不含 proof。

商品、紧凑 dashboard、normalized 数据及 CSV 返回 `is_special`（布尔值）和可选 `promotion_evidence`（rule、basis、value、url、decision）。`kind` 保留原始兼容分类及历史款语义；旧 `kind=special` 订阅改为按 `is_special` 匹配，历史特价仍可匹配 `historical`。`regular/unclassified` 筛选排除已确认特价。商家统计分别报告 special、special_verified、special_reference、special_unobserved。分类迁移不产生库存观测。

`products[].inventory_observation` 为 `verified` / `reference` / `unobserved` / `archive_only`（库存证据类型，不是额外库存状态）。`coverage.promotion_counts`、`coverage.enabled_promotion_counts` 和各商家 `promotion_counts` 使用同一口径。原 `special_unobserved` 包含 `archive_only`；诊断报告提供有限线索与规则版本。订阅规则仍以 `is_special` 为准，不将当前观测类别转换成永久订阅条件。

历史特价首次恢复有效有货时，精确商品订阅可生成独立内部通知事件 `monitor_resumed`；该事件只表示发现当前有效有货，不是 `restock`，不计入库存变化历史或 24 小时补货统计。当前库存仍由原有两态及观测证据规则计算。旧商品身份通过 `product_aliases` 兼容，不需重新订阅。

网页同源请求携带可选 `X-Radar-Device`（64 位十六进制随机浏览器标识），数据库仅保存散列。其作用仅为成功授权后的账号内精确设备复用；不可替代 Cookie、配对码或二维码 proof。已授权操作可带 `expected_device`，设备不一致返回 409；`session` 的 `active: true` 允许按小时滚动续期，普通只读验证不续期。临时失败返回 503 而不撤销会话；无效旧请求不清除可能已更新的 Cookie。

`GET /api/telegram` 返回独立 `pair`（配对码可用）和 `connect`（二维码授权可用）能力；`/api/connect` cancel 返回 `state`（cancelled、expired 或 claimed），已领取的会话不因取消请求而被撤销。
