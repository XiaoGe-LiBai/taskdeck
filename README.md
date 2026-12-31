# 托管鸭 · TaskDeck v2

[![CI](https://github.com/XiaoGe-LiBai/taskdeck/actions/workflows/ci.yml/badge.svg)](https://github.com/XiaoGe-LiBai/taskdeck/actions/workflows/ci.yml)
[![Docker](https://github.com/XiaoGe-LiBai/taskdeck/actions/workflows/docker-publish.yml/badge.svg)](https://github.com/XiaoGe-LiBai/taskdeck/pkgs/container/taskdeck)
[![License: MIT](https://img.shields.io/badge/License-MIT-18181B.svg)](./LICENSE)

面向小圈子朋友的轻量级**自助上车与账号托管平台** + 极简运营后台。

基于 **FastAPI + SQLite (WAL) + React 19 + TypeScript + Tailwind CSS v4** 单容器架构，支持对接 **应用宝（YYB 扫码）**、**青龙面板（OpenAPI / `config.sh` / `task`）** 与 **呆呆面板（原生 `task_before` / `task_after`）**。

> **设计边界**：专注让朋友「选活动 → 勾选账号 → 一键报名 → 实时看状态」在 3 次点击内完成；**绝不做成通用青龙运维面板**（不包含在线代码编辑器、脚本/订阅/依赖管理、系统终端或复杂 Cron 编辑器）。

---

## 核心特性

- **朋友自助端（仅保留：登录 / 总览 / 积分 / 活动 / 我的）**
  - 邮箱主身份、6 位数字邮箱验证码注册与自助找回密码、邀请码 / 邮箱白名单 / 域名黑白名单准入。
  - **日常签到 + 惊喜签到**（独立幂等，支持负分池与余额不负兜底）、**幸运翻牌**（VIP 次数与冷却加成）、**卡密兑换**（`XG-` 前缀、HMAC 哈希存储、防暴力兑换限流）。
  - **会员与车位体系**：统一 `MEMBER (VIP0)` / `PRO (VIP1)` / `SUPREME (VIP2)`，1 绑定账号 = 1 车位；VIP 到期自动回落，保留已有绑定但禁新增。
  - **极速上车闭环**：支持多账号勾选报名、已报名随时「管理参与账号」、取消自动退分、解绑副号顺延主号、运行中任务防并发冲突锁。
  - **实时体验**：SSE 实时状态流（自动跟随 / 暂停 / 断流重连 + REST 兜底）、亮 / 暗 / 跟随系统无闪烁切换、全站克制动效并尊重 `prefers-reduced-motion`。
- **运营管理后台（仅管理员可见）**
  - `Ctrl+K` 命令面板、`g+字母` 快捷跳转、运行中任务浮窗、失败桌面通知与敏感标识按需掩码。
  - 多实例节点管理（青龙 / 呆呆 / 应用宝）：HKDF 加密存储与掩码展示、SSRF 拦截、一键并发巡检、节点引用保护。
  - 积分经济与运维快照（7 日发放/消耗/净增、全站存量、未兑卡密、DB 大小与备份状态）、全量操作审计日志与统一脱敏。
  - 每日 `03:30 (Asia/Shanghai)` 自动 SQLite 在线热备份（成对备份 `.runtime_secret`，默认保留 7 份）与过期运维日志清理。

---

## Docker 快速部署

镜像托管于 GitHub Container Registry（支持 `linux/amd64` 与 `linux/arm64`）：

```text
ghcr.io/xiaoge-libai/taskdeck:latest
```

### 方式一：`docker run` 一键启动

```bash
docker run -d \
  --name taskdeck-v2 \
  --restart unless-stopped \
  -p 13002:8100 \
  -v taskdeck_v2_data:/app/data \
  -e TZ=Asia/Shanghai \
  -e TASKDECK_ADMIN_EMAIL=admin@example.com \
  -e TASKDECK_ADMIN_PASSWORD='请替换为10位以上强密码' \
  -e TASKDECK_TRUST_PROXY_HEADERS=false \
  -e FORWARDED_ALLOW_IPS=127.0.0.1 \
  ghcr.io/xiaoge-libai/taskdeck:latest
```

启动后访问：`http://<服务器IP>:13002`

> **提示**：
> - `TASKDECK_ADMIN_EMAIL` 与 `TASKDECK_ADMIN_PASSWORD` 仅在数据库尚无管理员时用于首次初始化；创建完成后可随时在后台修改，或使用 CLI 手动创建管理员：
>   ```bash
>   docker exec -it taskdeck-v2 python -m app.create_admin --email admin@example.com --password '你的强密码'
>   ```
> - 首次启动请检查就绪状态：`curl http://127.0.0.1:13002/api/ready`

### 方式二：Docker Compose（推荐）

创建 `docker-compose.yml`：

```yaml
services:
  taskdeck-v2:
    image: ghcr.io/xiaoge-libai/taskdeck:latest
    container_name: taskdeck-v2
    restart: unless-stopped
    mem_limit: 512m
    cpus: "1.5"
    ports:
      # 建议绑定 127.0.0.1 配合宿主机 Nginx 反代；若局域网直连可改为 "13002:8100"
      - "127.0.0.1:13002:8100"
    volumes:
      - taskdeck_v2_data:/app/data
    environment:
      TZ: Asia/Shanghai
      TASKDECK_APP_ENV: production
      TASKDECK_DATA_DIR: /app/data
      TASKDECK_DATABASE_URL: sqlite:////app/data/taskdeck.db
      TASKDECK_ADMIN_EMAIL: admin@example.com
      TASKDECK_ADMIN_PASSWORD: "请替换为10位以上强密码"
      # 启用 HTTPS 反代后请设为 true
      TASKDECK_COOKIE_SECURE: "false"
      TASKDECK_TRUST_PROXY_HEADERS: "true"
      FORWARDED_ALLOW_IPS: "*"
      TASKDECK_ENABLE_SCHEDULER: "true"
    healthcheck:
      test:
        [
          "CMD",
          "python",
          "-c",
          "import sys, urllib.request; r = urllib.request.urlopen('http://127.0.0.1:8100/api/ready', timeout=3); sys.exit(0 if r.status == 200 else 1)",
        ]
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 20s
    logging:
      driver: json-file
      options:
        max-size: "10m"
        max-file: "3"

volumes:
  taskdeck_v2_data:
```

启动与升级：

```bash
# 启动
docker compose up -d

# 查看日志
docker compose logs -f taskdeck-v2

# 拉取最新镜像并平滑升级（不会丢失 /app/data 卷数据）
docker compose pull && docker compose up -d
```

### 方式三：从源码本地构建镜像

```bash
git clone https://github.com/XiaoGe-LiBai/taskdeck.git
cd taskdeck
docker compose -f docker-compose.v2.yml up -d --build
```

---

## 核心环境变量

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `TASKDECK_ADMIN_EMAIL` | `admin@taskdeck.local` | 首次空库初始化管理员邮箱 |
| `TASKDECK_ADMIN_PASSWORD` | 空 | 首次空库初始化管理员密码（建议 ≥10 位强密码） |
| `TASKDECK_SECRET_KEY` | 空（自动生成） | 留空时自动生成并持久化到 `/app/data/.runtime_secret`（`0600`） |
| `TASKDECK_COOKIE_SECURE` | `false` | 经 HTTPS 反向代理对外服务时务必设为 `true` |
| `TASKDECK_TRUST_PROXY_HEADERS` | `true` | 宿主机 Nginx 反代时设为 `true`；公网/局域网直连端口时设为 `false` |
| `FORWARDED_ALLOW_IPS` | `*` | Uvicorn 信任的代理来源 IP |
| `TASKDECK_ENABLE_SCHEDULER` | `true` | 启用内置 APScheduler（VIP 到期清理、每日 03:30 备份与日志清理） |
| `TASKDECK_DATABASE_URL` | `sqlite:////app/data/taskdeck.db` | 数据库连接串（默认 SQLite WAL 单 worker） |

> **安全提醒**：容器内访问宿主机或局域网中的青龙面板 / 呆呆面板 / 应用宝服务时，请填写宿主机的实际局域网 IP 或 Docker 桥接网关地址，`127.0.0.1` 仅指向容器自身。

---

## HTTPS 反向代理（Nginx + SSE）

仓库已提供开箱即用的模板：[deploy/nginx-sse.conf](./deploy/nginx-sse.conf)，包含：

- 仅对 `/api/runtime/events`、`/api/activities/events`、`/api/activities/yyb-qr/*/events` 三条 SSE 流关闭 `proxy_buffering` 与 `gzip` 并延长 `proxy_read_timeout 3600s`；
- 普通 API 与静态资源保持正常缓冲；
- 内置 `Strict-Transport-Security`、`X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY` 安全响应头。

---

## 数据持久化、备份与恢复

必须持久化整个 `/app/data` 目录（容器运行用户为非 root `10001:10001`）：

- `taskdeck.db`（及 `-wal` / `-shm`）：全部用户、积分流水、卡密哈希、活动配置与审计日志。
- `.runtime_secret`：自动生成的系统主密钥，用于加密上游面板凭据与卡密 HMAC 校验。
- `backups/td_YYYYMMDD_HHMMSS/`：每日 `03:30` 自动生成的 SQLite 热备份（成对包含 `taskdeck.db` 与 `.runtime_secret`，默认滚动保留 7 份）。

> **重要**：迁移或恢复时必须将 `taskdeck.db` 与 `.runtime_secret` **成对恢复**，切勿删除 `.runtime_secret`，否则历史卡密与已加密的节点凭据将无法解密。

---

## 本地开发与发布门禁

### 后端（Python 3.10+）

```bash
cd backend
pip install -r requirements-dev.txt
alembic upgrade head
uvicorn app.main:app --reload --port 8100
```

### 前端（Node.js 20+）

```bash
cd frontend
npm ci
npm run dev
```

### 一键发布前校验（6 道门禁）

```powershell
# Alembic 单头 & 零漂移校验 + OpenAPI 导出 + 全量 pytest + TS SDK 生成 + 前端构建 + npm audit
powershell -ExecutionPolicy Bypass -File scripts\verify_release.ps1
```

---

## 开源协议

本项目基于 [MIT License](./LICENSE) 开源。
