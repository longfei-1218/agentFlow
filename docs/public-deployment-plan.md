# AgentFlow Studio 公网部署方案（个人开发者 / 中国大陆 / Docker）

> 整理日期：2026-11-27
> 适用范围：自己 + 少数开放用户；预期“同时使用不超过 100 个”。
> 本方案基于仓库现状调研，**尚未改动任何代码或服务器**。文中 Dockerfile / compose / nginx 配置均为待新增内容的草案，复制使用时请把 `你的域名` 等占位符替换掉。

---

## 0. 先说结论

1. **最小可上线资源**：一台大陆轻量服务器 + 一个域名 + 免费 SSL 证书。ICP 备案免费但必须做，约 7–23 个工作日，是主要时间成本。
2. **两档预算**：
   - 省钱档 2核2G：首年常见 ¥68–99，续费标准价约 ¥459–510/年（少数活动支持同价续费 ¥99/年）。
   - 稳妥档 2核4G：首年活动价约 ¥188–379，续费标准价约 ¥663–1020/年（活动锁价可做到 ¥199/年、3 年 ¥528）。
   - 域名 .com 首年按结算页活动价，标准注册价自 2026-11-01 起已上调（阿里云约 ¥90 首年 / ¥99 续费）；.cn 首年约 ¥1–29、续费约 ¥39–49。
   - SSL 用 Let's Encrypt + certbot，**¥0**，自动续期。
3. **Docker 化重点**：后端容器化（uvicorn **单 worker**），前端 `npm run build` 后由 nginx 托管，nginx 反代 `/api` 并特殊配置 SSE。数据全部挂一个命名卷，**全新空库**，不拷贝本地 `data/agentflow.db`。
4. **硬门槛**：项目当前 **零鉴权**，技术设计文档明确写“不要直接暴露到公网”。鉴权完成前只能内网/SSH 隧道验证，**不要开放公网域名访问**。这是你自己标注“上线前补充”的事项，方案里把它列为阻断项并给出最小兜底方案。
5. **容量口径**：这里的“100 个同时用户”按 **100 个注册用户、峰值十来条 Agent 运行并发** 来理解。若真是 100 人同一时刻各跑一条 LangGraph 工作流，当前单进程 + SQLite + 进程内事件总线扛不住，见第 2 节。

---

## 1. 第一问：需要购买什么资源

### 1.1 必备清单

| 资源 | 作用 | 是否必须 | 费用口径 |
|---|---|---|---|
| 中国大陆轻量应用服务器（Ubuntu 24.04 LTS） | 跑 Docker、nginx、SQLite 数据卷 | 必须 | 见下表 |
| 域名（.com 或 .cn） | 真实访问入口、备案主体 | 必须 | 首年活动价，续费约 ¥39–99/年 |
| ICP 备案 | 大陆服务器绑域名访问的法定要求 | 必须 | 云厂商代办**免费**，耗时 7–23 工作日 |
| SSL 证书 | HTTPS | 必须 | Let's Encrypt **免费**，90 天自动续期 |
| 公安联网备案 | 备案成功起 30 日内办理 | 必须 | 免费，线上办理 |
| 对象存储 / CDN / 独立数据库 / 监控 | 图片附件、加速、 PostgreSQL、Prometheus | 暂不需要 | 后续有需要再加 |

> 备案前置条件：域名完成实名认证且满 3 个自然日；服务器为大陆节点且剩余时长 ≥ 3 个月；账号实名、域名所有者、备案主体三者信息一致；个人备案一个订单只能备 1 个网站 1 个域名。

### 1.2 服务器两档价格对比（2026-11 活动价，以购买页结算为准）

| 档位 | 代表配置 | 首年活动价 | 常规/续费价 | 适合 |
|---|---|---|---|---|
| **2核2G 省钱档** | 腾讯云轻量 2核2G / 4M / 50G SSD / 300GB 月流量 | ¥99/年（买 1 送 3；新老同享同价续费） | 刊例约 ¥510/年 | 先跑通、个人自用、预算优先 |
| | 阿里云轻量 2核2G / 40G ESSD / 200M 峰值不限流量 | ¥38 秒杀 / ¥68 新客 | 续费约 ¥459/年 | 同上，秒杀需抢，续费不锁价 |
| | 阿里云 ECS e 实例 2核2G / 3M / 40G | ¥99/年 | 活动页写续费 ¥99/年（限次，需核实） | 想要固定带宽、可长期持有 |
| **2核4G 稳妥档（推荐）** | 腾讯云轻量 2核4G / 5M / 60G / 500GB | ¥188/年（个人专享，买 1 送 3） | 刊例约 ¥663–1020/年 | Docker 构建不卡，推荐起步 |
| | 腾讯云轻量 2核4G / 6M / 70G / 600GB | ¥199/年；3 年 ¥528（折 ¥176/年） | 同价续费活动约 ¥199/年 | 想锁价、长期运行 |
| | 阿里云轻量 2核4G / 50G ESSD / 200M 峰值 | ¥199 抢购 / ¥379 新客 | 按常规价 | 不怕流量波动 |

**我的建议**：如果预算敲得定，直接 **2核4G（¥188–199 首年）**。理由不是业务吃资源，而是 `npm ci && npm run build` + pip 安装 + Docker 构建在 2G 机器上容易 OOM；2核2G 也能跑，但要先加 2GB swap 兜底。

### 1.3 域名与证书

- 注册商建议和服务器同一家（腾讯云 DNSPod / 阿里云万网），备案和解析都省事。
- `.com` 2026-11-01 起国内厂商调价：阿里云标准注册约 ¥90/年、续费 ¥99/年（新用户活动价另算）；`.cn` 首年常有 ¥1–29 活动，续费约 ¥39–49。不要买 `.top/.xyz` 这类首年 ¥1 但续费翻倍的后缀。
- 域名先建“信息模板/实名认证”，审核通过后再注册，否则域名会一直卡在“注册中”。
- SSL 优先 **Let's Encrypt + certbot**：自动签发、自动续期、支持自动部署到 nginx。云厂商免费 DV 证书也行，但只有 90 天且要每 3 个月手工下载上传，不适合你这种单人运维。

### 1.4 首年 / 次年起总账（估算）

| 项目 | 2核2G 档 | 2核4G 档 |
|---|---|---|
| 服务器首年 | ¥38–99 | ¥188–379 |
| 域名首年 | ¥1–90 | ¥1–90 |
| SSL | ¥0 | ¥0 |
| 备案 | ¥0 | ¥0 |
| **首年合计** | **约 ¥40–190** | **约 ¥190–470** |
| **次年起（按标准价）** | **约 ¥500–560/年** | **约 ¥700–1110/年** |

> LLM API 费用另算。DeepSeek 按 token 计费，和服务器完全无关；务必在网关侧设月度额度上限，并在应用层做限流（见第 3 节）。

### 1.5 购买顺序

1. 注册云账号 → 实名认证。
2. 买服务器（大陆节点、Ubuntu 24.04、时长 ≥ 3 个月，安全组只开 22/80/443）。
3. 建域名信息模板 → 实名认证 → 买域名（建议一次买 2–3 年）。
4. 域名实名通过后等 3 天 → 提交 ICP 备案（人脸核验、初审 1–2 工作日、短信核验 24h 内完成、管局 ≤20 工作日）。
5. 备案期间：在服务器上先把 Docker 环境、后端健康检查、本地 nginx 用 IP / SSH 隧道验证好，不对外开域名。

### 1.6 域名用纯数字 / 字母数字组合，有区别吗？

**技术上没有任何区别**，但体验、备案实操和长期使用上有差别：

| 维度 | 纯数字（如 `123456.com`） | 字母数字组合（如 `agentflow2026.com`） | 纯字母/拼音（如 `agentflow.com`） |
|---|---|---|---|
| DNS / HTTPS / Docker / nginx 配置 | 完全一样 | 完全一样 | 完全一样 |
| 注册价与续费价 | 由**后缀**决定，与前缀字符无关 | 同左 | 同左 |
| ICP 备案资格 | 只要后缀可备案就能提交，规则上不禁止纯数字 | 可备案 | 可备案 |
| 备案实操 | 纯数字前缀容易被误认成 IP，部分审核员会要求说明；建议避免 | 推荐 | 推荐 |
| 记忆与口播 | 差，无含义，容易输错 | 较好，有标识 + 少量数字区分 | 最好，有拼音/英文含义 |
| 手机输入 | 最快（不用切键盘） | 一般 | 一般 |
| 品牌与信任 | 几乎无品牌潜力，随机数字串像临时站 | 有一定品牌感 | 最佳 |
| 搜索相关性 | 基本没有 | 关键词有轻微加成 | 关键词有轻微加成 |
| 二手溢价 | 短数字/顺子/生日号在域名交易平台可能溢价 | 无 | 通用词可能被抢注 |

几个容易踩的坑：

- **备案卡的是“网站名称”，不是域名前缀**：个人备案的网站名称不能纯数字、纯英文、含特殊符号，也不能带“中国/中华/国家/论坛/商城/新闻”等词；部分地区要求写成“XX 的个人博客/个人主页”。域名本身是纯数字不影响这条规则。
- **便宜不等于数字**：首年 ¥1 的通常是 `.top/.xyz` 这类新后缀，不是数字前缀；而 `.top/.xyz` 在多省备案会被重点严查、驳回率高。别为了省钱选不可备案后缀。
- **注册前查历史**：数字/过期域名先 `site:你的域名` 搜一下，确认没被收录过违规内容、没被墙、没有垃圾邮件黑历史，否则信誉分低。
- **避免连字符和下划线**：`my-agent-flow.com` 口播时会被写成 `myagentflow.com`，流量流失；下划线在域名里本来就不合法。

**给你的建议**：给 AgentFlow 这种长期个人项目，选 **6–12 字符的字母为主、可带少量数字**，例如 `agentflow2026.com` / `agentflow-lab.cn`；优先 `.com`，其次 `.cn`；不要纯数字，不要连字符。

---

## 2. 容量：100 个“同时用户”要先对齐口径

仓库现状决定了并发上限：

- 后端 `app/services/event_bus.py` 的订阅队列、`app/services/run_manager.py` 的运行表都是**进程内内存**，多 worker 会丢事件。
- `app/database.py` 是单连接 + 写锁，SQLite 只保护单进程内并发；多进程会争抢写锁。
- SSE 长连接会长时间占用连接；一次 Agent 运行最多 8 次 LLM 调用（`MAX_STEPS=8`），延迟以秒计。

因此：

| 场景 | 结论 |
|---|---|
| 100 个注册用户，偶尔打开页面，峰值十来条运行 | 2核4G + 单 worker 完全够 |
| 100 人同时各触发一条工作流 | 单进程会排队/超时，且 LLM 费用瞬间放大；需升 4核8G、加应用内限流与队列，长期要换 PostgreSQL + 共享事件总线（Redis） |
| 少数人 + 恶意刷接口 | 鉴权 + nginx 限流 + LLM 额度上限三件套必做 |

**方案按第一种场景设计。** 如果你说的 100 是第二种，告诉我，我改成带队列和限流的架构方案。

---

## 3. 上线前阻断项（做不完就别开公网）

1. **鉴权（你标注自行补充）**
   - 文档 `docs/agent-orchestrator-tech-design.md:171` 明确：“本地单用户，无鉴权；不要直接暴露到公网。”
   - 后端全站无 auth 中间件；任何人访问到就能建 Agent、跑流程、花你的 DeepSeek 额度，还可能通过工具/MCP 执行本机命令。
   - 最小兜底（改 nginx 即可、不动后端）：在 `location /` 和 `location /api/` 都加：
     ```nginx
     auth_basic "AgentFlow";
     auth_basic_user_file /etc/nginx/.htpasswd;
     ```
     生成密码文件：`sudo htpasswd -c /etc/nginx/.htpasswd yourname`（需 `apt install apache2-utils`）。
   - 若要给多人分发账号、可吊销、可审计，再考虑应用内登录 + Token；那是另一个工作量。
   - **注意**：Basic Auth 只是门铃，不是完整安全体系；它不改变“后端无鉴权”的事实，所以端口绝不能越过 nginx 暴露。

2. **端口暴露**：后端容器只绑 `127.0.0.1:8000`，安全组只开 22/80/443；SSH 改密钥登录、禁用密码。

3. **数据全新空库**：不要拷贝本地 `data/agentflow.db`。它里面存着：
   - 两条 MCP 记录的 Windows 绝对路径（`E:\...\.venv\Scripts\python.exe`），挂进 Linux 容器必然 `MCP_SPAWN_FAILED`；
   - 明文 DeepSeek API Key（存在 `settings` 表，且 **DB 优先级高于环境变量**，`.env` 里的 Key 会被它盖掉）。
   - 新库在服务器上从零初始化；MCP 要在容器内重新注册，`AGENTFLOW_DOC_ROOTS` 填容器内路径。

4. **Key 注入策略**：新库里没有 `llm` 记录时，`LLM_API_KEY` 环境变量生效；一旦有人在设置页点保存，Key 就写进 SQLite 并永久优先。建议：Key 只放 `deploy/agentflow.env`（`chmod 600`，不进 git），不要在 UI 里保存；数据卷按密钥载体对待，备份文件同样加密/限权。

5. **额度与限流**：DeepSeek 控制台设月度预算上限；nginx 加 `limit_req_zone`（例如每 IP 2 r/s，突发 10）；前端 `MAX_STEPS` 保持默认 8，别调大。

---

## 4. 第二问：Docker 容器化具体还要做哪些

### 4.1 目标架构

```
浏览器 ──HTTPS──> 宿主机 nginx(80/443)
                    ├─ /            → /var/www/agentflow/dist（Vite 静态产物）
                    ├─ /api/        → 127.0.0.1:8000（backend 容器，1 worker）
                    └─ SSE          → proxy_buffering off，长超时
                 backend 容器 ──命名卷──> data/（db / checkpoints / artifacts / resources）
                 certbot（宿主机）──自动续期──> nginx 证书目录
```

选择“后端容器 + 宿主机 nginx”而不是“全容器 + certbot 容器”，是为了少维护一个证书容器，且 nginx 配置排障最直观。如果你坚持全容器化，把同样的 nginx.conf 放进一个 nginx 容器、certbot 用 webroot 挂共享卷即可。

### 4.2 需要新增的文件（当前仓库一个都没有）

| 文件 | 作用 |
|---|---|
| `agentflow-backend/Dockerfile` | 后端镜像 |
| `agentflow-backend/.dockerignore` | 排除 `data/`、`.venv/`、`__pycache__`、日志 |
| `docker-compose.yml` | 编排后端 + 数据卷 |
| `deploy/agentflow.env` | 环境变量与 Key（chmod 600，加入 `.gitignore`） |
| `deploy/nginx-agentflow.conf` | 静态托管 + `/api` 反代 + SSE + 可选 Basic Auth |
| `deploy/backup.sh` | SQLite 在线备份 + 保留策略 |
| `agentflow-frontend/Dockerfile`（可选） | 多阶段构建前端，产出静态文件 |

### 4.3 后端 Dockerfile 草案

```dockerfile
FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app/agentflow-backend

# code_meta.py 会调用 git 取 commit；curl 供 healthcheck 使用
RUN apt-get update && apt-get install -y --no-install-recommends git curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY resources ./resources
RUN mkdir -p data && useradd -m -u 10001 app && chown -R app:app /app
USER app

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
```

几个来自仓库的现状约束：

- 不要改成 3.10（2026-10 已停止安全维护）；`requirements.txt` 里为 3.10 锁的组合在 3.11 可继续用，构建后跑一次 `pytest` 确认。
- `--workers 1` 是硬要求，原因见第 2 节。
- `app/main.py:88` 会尝试挂载 `agentflow-backend/web/dist`，但真实产物在 `agentflow-frontend/dist`，`web/` 目录不存在，所以镜像里不用管它，由 nginx 直接托管前端。
- `package-lock.json` 指向 `registry.npmmirror.com`；服务器构建前端时要能访问该源，否则改成官方 registry。

### 4.4 docker-compose.yml 草案

```yaml
services:
  backend:
    build: ./agentflow-backend
    container_name: agentflow-backend
    restart: unless-stopped
    env_file: ./deploy/agentflow.env
    environment:
      DATABASE_PATH: /app/agentflow-backend/data/agentflow.db
      ARTIFACT_DIR: /app/agentflow-backend/data/artifacts
      RESOURCE_DATA_DIR: /app/agentflow-backend/data/resources
      CORS_ORIGINS: '["https://你的域名"]'
    volumes:
      - agentflow-data:/app/agentflow-backend/data
      - ./deploy/agentflow.env:/app/agentflow-backend/.env:ro
      - ./deploy/docs:/app/docs:ro          # 给 parse-document MCP 用，按需
    ports:
      - "127.0.0.1:8000:8000"               # 绝不要写 8000:8000
    healthcheck:
      test: ["CMD", "curl", "-fsS", "http://127.0.0.1:8000/api/health"]
      interval: 30s
      timeout: 3s
      retries: 3
volumes:
  agentflow-data:
```

- `deploy/agentflow.env` 关键项：
  ```dotenv
  LLM_BASE_URL=https://api.deepseek.com
  LLM_API_KEY=sk-你的key
  LLM_DEFAULT_MODEL=deepseek-flash
  MAX_STEPS=8
  RUNNER=graph
  DATABASE_PATH=/app/agentflow-backend/data/agentflow.db
  CORS_ORIGINS=["https://你的域名"]
  AGENTFLOW_DOC_ROOTS=/app/docs
  ```
- 所有路径相对容器 WORKDIR，WORKDIR 必须与卷挂载点一致；SQLite WAL 需要卷可写且支持文件锁，别用 NFS。
- 挂整目录 `data/`，不要只挂 `agentflow.db` 单文件（`-wal`/`-shm` 会丢）。

### 4.5 前端与 nginx

前端构建（在服务器或本地构建后上传 `dist/`）：

```bash
cd agentflow-frontend
npm ci
npm run build
sudo mkdir -p /var/www/agentflow
sudo cp -r dist/. /var/www/agentflow/dist/
```

nginx 关键片段（`deploy/nginx-agentflow.conf`）：

```nginx
server {
    listen 80;
    server_name 你的域名;
    location ^~ /.well-known/acme-challenge/ { root /var/www/certbot; }
    location / { return 301 https://$host$request_uri; }
}

server {
    listen 443 ssl http2;
    server_name 你的域名;
    ssl_certificate     /etc/letsencrypt/live/你的域名/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/你的域名/privkey.pem;

    root /var/www/agentflow/dist;
    index index.html;

    # 鉴权完成前，以下两处同时加 auth_basic（上线前置项）
    location / {
        try_files $uri $uri/ /index.html;      # BrowserRouter 必需
    }
    location /api/ {
        proxy_pass http://127.0.0.1:8000;      # 注意没有尾斜杠，保留 /api 前缀
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Connection "";        # SSE 必需
        proxy_buffering off;                   # SSE 必需
        proxy_cache off;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
    }
}
```

后端已经在 SSE 响应里发了 `X-Accel-Buffering: no` 和 15 秒 keep-alive 注释帧，但 nginx 侧仍要显式 `proxy_buffering off`，否则运行事件会被缓冲、前端看起来“卡住”。

### 4.6 服务器初始化（Ubuntu 24.04）

```bash
# Docker + Compose
sudo apt update && sudo apt install -y ca-certificates curl nginx certbot python3-certbot-nginx git
sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
sudo usermod -aG docker $USER

# 2核2G 档必须加 swap，避免 npm build OOM
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile
sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab

# 证书
sudo certbot --nginx -d 你的域名     # HTTP-01 验证，域名需已解析到本机
sudo certbot renew --dry-run          # 确认自动续期，systemd timer 默认已启用
```

> 备案未通过前，域名解析先不指向大陆服务器（或只做内部测试）；证书签发依赖 80 端口可达，因此放在备案通过后做。

### 4.7 部署与验证顺序

1. `git clone` 仓库到服务器（或 `scp` 源码，注意 `data/` 和 `.env` 不要带过去）。
2. 写 `deploy/agentflow.env`，`chmod 600`，确认 `.gitignore` 已忽略。
3. 构建前端并放到 `/var/www/agentflow/dist/`。
4. `docker compose up -d --build`，`docker compose ps`，`curl http://127.0.0.1:8000/api/health` 应返回 `{"status":"ok","version":"1.1"}`。
5. 配好 nginx（先 HTTP + Basic Auth 内网验证），`sudo nginx -t && sudo systemctl reload nginx`。
6. 备案通过 → DNS A 记录指向服务器 → `certbot --nginx` 签证书 → 强制 HTTPS。
7. 浏览器实测：登录门 → 建一个 Agent → 建 Flow → 运行 → 观察事件流是否逐条推送（验证 SSE）→ 检查 `/api/settings/llm` 用的是不是环境变量里的 Key。
8. 在容器内重新注册需要的 MCP 工具，确认 command/args 都是 Linux 容器路径；parse-document 的 `AGENTFLOW_DOC_ROOTS=/app/docs`。
9. 配备份与日志轮转（下节），再做一次恢复演练。

### 4.8 备份 / 升级 / 排障

- **备份**：不要直接 `cp` 活库文件。用 SQLite 在线备份：
  ```bash
  docker exec agentflow-backend sh -c 'mkdir -p /tmp/bk && sqlite3 /app/agentflow-backend/data/agentflow.db ".backup /tmp/bk/agentflow.db"' \
    && docker cp agentflow-backend:/tmp/bk/agentflow.db /srv/backups/agentflow-$(date +%F).db
  ```
  镜像里需装 `sqlite3`（加到 Dockerfile 的 apt 列表）。checkpoints 库、artifacts、resources 一起打包。本地再留一份异地副本；定期做恢复演练。
- **升级**：`git pull` → `docker compose build` → `docker compose up -d` → 再查 health 和日志；改动环境变量用 `docker compose up -d --force-recreate`。
- **排障**：`docker compose logs -f backend`、`docker stats`、`curl /api/health`、`sudo tail -f /var/log/nginx/error.log`。 SSE 卡住优先查 `proxy_buffering` 和 `X-Accel-Buffering`。
- **日志**：容器内 stdout/stderr 交给 `docker logs`，配 `logrotate` 处理 `/var/log/nginx`；历史 `backend.log` 等本地文件不需要带进容器。

---

## 5. 验收清单（上线前逐条打勾）

- [ ] 鉴权已生效：未带密码访问 `/` 和 `/api/*` 均 401
- [ ] 安全组只开 22/80/443；后端只绑 `127.0.0.1:8000`
- [ ] SSH 密钥登录，密码登录已关闭
- [ ] Key 只在 `deploy/agentflow.env`（600 权限），未写进 git、未存进 DB
- [ ] DeepSeek 控制台已设月度预算上限；nginx 已配 `limit_req`
- [ ] 全新空库，未拷贝本地 `data/agentflow.db`
- [ ] MCP 在容器内重新注册，路径全部是 Linux 路径
- [ ] `/api/health` 正常；跑一次 Flow，SSE 逐条推送不卡
- [ ] HTTPS 有效，certbot 自动续期 dry-run 通过
- [ ] ICP 备案号已挂在网站底部并链接工信部；30 日内完成公安备案
- [ ] SQLite 备份脚本可运行，且恢复演练通过

---

## 6. 参考攻略与官方入口（2026-11 核验）

- 腾讯云《服务器一年多少钱？轻量/CVM 年付价格表》：https://cloud.tencent.com/developer/article/2780194
- 腾讯云《轻量应用服务器优惠汇总 / 省钱攻略》：https://cloud.tencent.com/developer/article/2777100
- 阿里云活动页（68 元轻量、99 元 ECS e 实例）：https://www.aliyun.com/daily-act/ecs/activity_selection
- 阿里云轻量服务器价格与续费说明：https://developer.aliyun.com/article/1788148
- 腾讯云《ICP 备案全流程指南》：https://cloud.tencent.com/developer/article/2794554
- 免费 SSL 证书 90 天新规与 certbot 自动续期：https://wehosts.cn/article/ssl-certificate-guide
- FastAPI 生产部署（Docker Compose + Nginx HTTPS + 备份）：https://vpscost.com/blog/post/vps-deploy-fastapi-docker-postgresql-nginx-https-guide-2026
- Docker Compose 前后端分离 + nginx 反代实战：https://ithelp.ithome.com.tw/articles/10423119

> 价格与活动随时变化，下单前以厂商结算页为准；上面的活动价用来判断“贵不贵”，不是报价单。

---

## 7. 待确认 / 后续扩展

1. **并发口径**：本文按“100 注册用户、低峰值并发”设计；若是 100 人同时跑工作流，需要改架构。
2. **鉴权方案**：当前按你的意见设为“上线前自行补充”，文中给了 nginx Basic Auth 兜底；若要做正式账号体系，另出方案。
3. **域名**：还没定，定了以后把 `你的域名` 替换到 `CORS_ORIGINS`、nginx `server_name`、certbot 命令中。
4. **后续扩容路径**：数据量上来后依次考虑——加 swap/升 4核8G → 独立 PostgreSQL → Redis 共享事件总线 + 多 worker → 对象存储放产物 → CDN 加速静态资源。
