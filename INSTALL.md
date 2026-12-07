# 安装、升级与运维

## 安装

需要 Docker Engine 与 Compose v2，以及能访问所选库存来源的网络。下载正式发行部署包、解压，执行 `cp .env.example .env`，按需配置后 `docker compose pull && docker compose up -d`。默认网页 `http://127.0.0.1:8080`。可设置 `.env` 的 `RADAR_PORT` 修改宿主端口；默认保持 `RADAR_BIND=127.0.0.1`。不要直接裸露管理端到公网；使用可信 HTTPS 反向代理、访问控制或 SSH 隧道。反代保留原 Host、限制请求体及连接数。容器以非 root 用户运行，SQLite 数据保存在 Compose 的 `radar-data` 卷；配置文件只读挂载。

## Telegram

1. 用 Telegram 官方 BotFather 创建 Bot，设置 `TG_BOT_TOKEN`、`TG_BOT_USERNAME`（不含 @）。
2. 建议设置 `TG_ALLOWED_CHAT_IDS` 为自己的私聊 ID（逗号分隔），限制可用人员；未填写时允许任意私聊用户。
3. 公网反代部署在 `.env` 配置 `RADAR_PUBLIC_URL=https://你的域名`（实际 HTTPS origin，不带路径），然后 `docker compose up -d`。仅可信局域网 HTTP 部署可明确设置 `RADAR_ALLOW_INSECURE_HTTP=1`。公网不应启用此设置。
4. 在私聊发送 `/start`，网页点击连接 Telegram 或扫码，也可用 `/web` 获取一次性配对码，在网页展开「使用一次性配对码」进行绑定。若按钮不可用，请检查 `/api/telegram` 的 `secure` 字段及 HTTPS 设置。
5. 在 Bot 私聊或网页主动测试。不要把任何 Token、配对码、授权会话和聊天 ID 提交到 GitHub。

## 从旧版本升级

保留原 Compose 项目名、原 `.env`、原 `data/monitor.json` 的自定义配置和原 `radar-data` 卷。不要执行 `docker compose down -v`。先在线备份，再更新镜像或源码。旧配置缺失的新变量采用默认值；旧库存必须重新建立可信基线。原档案、订阅和事件迁移保留；过时的待发通知可能取消以防误报。

```sh
docker compose exec -T radar python tools/backup-db.py /state/radar-preupgrade.db
docker compose cp radar:/state/radar-preupgrade.db ./radar-preupgrade.db
chmod 600 ./radar-preupgrade.db
# 发行包：在同一项目目录将 compose.yaml 的 image 改为已发布版本
# 主分支默认 compose.yaml 拉取 latest（main 最近一次完整回归通过且已发布的镜像）
# 需要源码构建时使用 -f compose.build.yaml；正式发行包保留固定版本标签
# 可在 .env 中通过 RADAR_IMAGE 指定已发布镜像
docker compose pull
docker compose up -d --no-build
curl -fsS http://127.0.0.1:8080/api/version
```

备份包含私聊和订阅信息，请私密保存。回滚前停服务，保留当前数据库的备份；使用旧版镜像时恢复升级前配套 SQLite 备份，不直接使用可能已迁移的库。恢复时仅在容器停止后用备份替换数据卷中的 `radar.db`，移走旧 `radar.db-wal`、`radar.db-shm`，保持文件归属容器 UID 10001。恢复后确认订阅及 `/api/version`，重新等待库存基线。勿复制运行中的 SQLite 主文件来替代在线备份。

## 真实投递自检

```sh
docker compose exec -T radar python tools/verify-telegram.py
# Bot 私聊已发送 /start，明确填写你自己的私聊 ID 后才发送一条标记为测试的消息。
docker compose exec -T radar python tools/verify-telegram.py --send-test --chat-id YOUR_PRIVATE_CHAT_ID
```

自检通过隔离临时数据库创建模拟补货，经 outbox 发送测试消息，不修改生产订阅。`getMe` 仅验证认证；实际送达需要 `--send-test`。Telegram API 接收确认不代表用户已阅读。

## 连续运行验收

在部署机器（安装 Python 3.10+）使用发行源码中的工具，保持网络、程序和报告文件持续存在。

```sh
python tools/soak.py --hours 72 --minimum-merchants 46 --fraction 0.99 --report verification/soak-72h.jsonl
# 如需按完整目标验收，使用 --minimum-merchants 50
```

72 小时是部署后的运行验收，不是版本发行时已经完成的测试。检查工具的退出状态和报告最后一行；中途中断不算完成。不要上传包含私人信息的生产日志或数据库。

## 故障排查

| 现象 | 处理 |
| --- | --- |
| 页面正常但没有库存 | 查看 `/readyz`、监控状态和 `/api/summary`，核查 DNS、来源健康和观测时效。 |
| 商家缺少有效库存证据 | 按缺货归类，但不代表真实售罄。查看来源诊断及 [SUPPORT](SUPPORT.md)。 |
| Bot 已返回配对码，网页无法连接 | 核对 HTTPS 地址与 `RADAR_PUBLIC_URL`；`/api/telegram` 的 `secure` 应为 true。 |
| 通知未到 | 检查 Bot Token、私聊授权、订阅规则、来源切换/库存时效，运行投递自检。 |
| 镜像拉取 401/403 | 核查 GHCR 包访问权限；需要时用自己有只读权限的凭据登录。也可从发行源码构建。 |
| 构建失败 | 查看 Build and regression；实验商家诊断失败不等于 Docker 构建失败。 |
| SQLite 权限错误 | 检查数据卷可写，文件属于容器 UID 10001；恢复备份前停止容器。 |

`docker compose logs --tail 100 radar` 查看近期日志；注意错误日志可能包含本地环境信息，分享前检查。来源配置和自定义公开 JSON 的格式见 [开发记录](docs/DEVELOPMENT.md)，不支持自动登录、绕过访问限制或自动购买。
