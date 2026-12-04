# 火山云个人服务器部署指南

> 适用场景：无堡垒机、可 SSH 直连、有外网的火山云 ECS 实例
> **最后更新**：2026-10-05（审计整改批 E5 整份刷新：五服务拓扑/.env 必填清单/模型示例换现行花名册/prune 红线接入）；2026-10-12 计数修正（六服务：remotion-worker 已入列）；2026-11-11 补充 Aio 自建镜像与完整 Agent 执行前提；2026-12-03 legacy profile 门控（ppt-converter / remotion-worker 默认不构建不启动，拓扑改「默认四服务 + 两个 legacy 服务」）并补「legacy 服务启用 / 下线」「沙箱内存与暖池调整」两节
> 部署文档选型见 `company-server-deployment-guide.md` 开头的对照表；离线/仅国内环境**不要用本文**。

---

## 〇、前提条件

| 项目 | 要求 |
|------|------|
| 服务器 | 火山云 ECS，已有公网 IP，可 SSH 登录 |
| 操作系统 | Ubuntu 20.04+ 或 CentOS 7+ |
| 内存 | 最低 8 GB（默认四服务 + worker 3 副本）；4-8G 可减 worker 副本；legacy profile 的两个服务（ppt-converter / remotion-worker）默认不启动，小内存机器也不要启用（见二） |
| 磁盘 | 最低 40 GB 可用空间（镜像 ~10G + 运行数据） |
| 网络 | 能访问外网（Docker Hub / pip / npm 源） |
| 本地电脑 | 已安装 ssh、scp、git（方式乙另需 Docker） |

---

## 一、服务器初始化（首次部署执行一次）

### 1. SSH 登录服务器

```bash
ssh root@<你的服务器IP>
# 如果端口不是默认 22：ssh -p 端口号 root@<你的服务器IP>
```

### 2. 安装 Docker

```bash
# 一键安装（Ubuntu / CentOS 通用）
curl -fsSL https://get.docker.com | sh
systemctl enable docker && systemctl start docker

# 验证安装结果
docker --version
docker compose version
```

> 如果 `docker compose` 命令不可用，手动安装插件：
> ```bash
> # Ubuntu
> apt-get update && apt-get install -y docker-compose-plugin
> # CentOS
> yum install -y docker-compose-plugin
> ```

### 3. 配置国内镜像加速（推荐）

```bash
mkdir -p /etc/docker
cat > /etc/docker/daemon.json << 'EOF'
{
  "registry-mirrors": [
    "https://docker.1ms.run",
    "https://docker.xuanyuan.me"
  ]
}
EOF
systemctl daemon-reload && systemctl restart docker
```

### 4. 开放防火墙端口

**火山云安全组**（控制台操作）：入方向放行 TCP 2026 端口。

**服务器本机防火墙**：

```bash
# Ubuntu（ufw）
ufw allow 2026/tcp
# CentOS（firewalld）
firewall-cmd --permanent --add-port=2026/tcp && firewall-cmd --reload
```

---

## 二、服务拓扑（默认四服务 + 两个 legacy profile 服务）

`docker/docker-compose-deploy.yaml` 现行拓扑（2026-10-12 起六服务；2026-12-03 起 ppt-converter 与 remotion-worker 转 `profiles: [legacy]`，默认不构建不启动）：

| 服务 | 容器 | 作用 | 默认副本 |
|------|------|------|----------|
| nginx | deer-flow-nginx | 2026 端口入口反代 | 1 |
| frontend | deer-flow-frontend | Next.js 生产服务 | 1 |
| gateway | deer-flow-gateway | FastAPI 网关 + agent 运行时 | 1（**多 worker 会破坏会话粘性，勿加**） |
| production-worker | deerflow-deploy-production-worker-1..3 | ffmpeg 视频合成池 | 3（扩到 4 的触发条件见 `docs/plans/pending/2026-12-03-production-worker-scale-out-plan.md`） |
| ppt-converter（legacy profile） | deerflow-deploy-ppt-converter-1..4 | LibreOffice PPT 转换 sidecar——网关镜像自带同一套 LibreOffice，转换本地优先、失败/超时 120s 才回退本服务 | **0（legacy profile）**，`--profile legacy` 启用后 4 |
| remotion-worker（legacy profile） | deerflow-deploy-remotion-worker-1 | 课程视频 Remotion 渲染池，仅服务 `remotion_course` / `remotion_still` | **0（legacy profile）**，`--profile legacy` 启用后 1 |

> **legacy profile 口径（2026-12-03）**：两个服务的定义与镜像全部保留。remotion-worker 回滚 = 一条命令 `docker compose --profile legacy up -d remotion-worker`；ppt-converter 的回滚是**有条件的**一条命令 `docker compose --profile legacy up -d ppt-converter`——网关经 `env_file` 只在容器创建时读 `PPT_CONVERTER_SECRET`，只有网关创建时 `.env` 里已是同一个密钥才成立，否则先 recreate 网关再拉 converter（判别与命令见「六、日常运维 → legacy 服务启用 / 下线」）。`.env` 里的 `PPT_CONVERTER_SECRET` 保留不删：回滚后靠它的是**网关与 ppt-converter** 两个容器（remotion-worker 不使用该密钥）。**合并不等于下线**：同步新 compose 后 `up -d` **不会停掉**已在跑的 legacy 容器，须显式 `docker compose --profile legacy stop <服务> && docker compose --profile legacy rm -f <服务>`（不带 profile 的 `down` 也不清它们）；镜像 `deerflow-ppt-converter`、`deerflow-remotion-worker` 留在服务器上勿 `docker rmi`。remotion 池下线后 `POST /api/video/create`（`video_type=remotion_course`）返回 503——但网关对池的探测结果缓存 60 秒，刚停池时最长 60 秒内仍可能放行，`docker compose restart gateway` 可立即清（命令见该节代码块末尾）；重新长期启用前必须先给非 create 入口补池探测（见 `docs/remotion-course-pipeline.md`「部署形态」）。操作步骤见「六、日常运维 → legacy 服务启用 / 下线」。

> 小内存机器（4-8G）：把 `docker-compose.yaml` 里 production-worker `deploy.replicas` 3→1 后再 `up -d`（compose 改动须随部署同步、只换镜像不生效——口径见 docs/production-server-ops-manual.md）。remotion-worker 在 compose 里带 128G 档硬前置警告（mem_limit 10g + shm 2g）——**4-8G 小内存档不要启用 remotion-worker**（确需功能验证可按测试机降级 override：mem 3500m / shm 1g，口径见 docs/company-server-deployment-guide.md L 节）。

---

## 三、构建镜像（两种方式二选一）

### 方式甲：服务器上直接构建（服务器 ≥4核8G 时推荐）

```bash
# 服务器上：取代码
mkdir -p ~/deerflow && cd ~/deerflow
git clone <你的仓库地址> .

# 默认三镜像构建（⚠️ 全部在仓库根执行；worker 上下文见注释）
docker build -t littlebear2016/deerflow-gateway:latest -f backend/Dockerfile .
docker build -t littlebear2016/deerflow-frontend:latest -f frontend/Dockerfile .
docker build -t littlebear2016/deerflow-production-worker:latest -f docker/production-worker/Dockerfile docker/production-worker
# 可选：legacy profile 的两个镜像（默认不启动；已有部署建议照常构建以保留回滚能力，旧镜像勿删）
docker build -t littlebear2016/deerflow-ppt-converter:latest -f docker/ppt-converter/Dockerfile .
# remotion 的 FROM 是 trainer-ai-worker:latest 基座——先给 worker 打基座 tag 再建：
docker tag littlebear2016/deerflow-production-worker:latest trainer-ai-worker:latest
docker build -t littlebear2016/deerflow-remotion-worker:latest -f docker/production-worker/Dockerfile.remotion .
```

> build context 必须是仓库根 `.`（仅 production-worker 除外，其上下文为 `docker/production-worker`；remotion-worker 的 Dockerfile.remotion 同样必须仓库根上下文——上方命令里它用的就是 `.`）——context 传错会报 `"/frontend": not found` 之类。

### 方式乙：本地构建再传服务器（服务器配置一般时）

```bash
# 本地电脑：构建（同方式甲的 build 命令，Mac 需加 --platform linux/amd64）
# 导出 + 上传（ppt-converter / remotion-worker 是 legacy profile 的可选镜像：全新部署可从
# 列表去掉；已有部署保留——回滚依赖它们，服务器上的旧镜像勿 docker rmi）
docker save littlebear2016/deerflow-{gateway,frontend,ppt-converter,production-worker,remotion-worker}:latest \
  | gzip > /tmp/deerflow-images.tar.gz
scp /tmp/deerflow-images.tar.gz root@<服务器IP>:~/

# 服务器上加载
ssh root@<服务器IP> "gunzip -c ~/deerflow-images.tar.gz | docker load && rm ~/deerflow-images.tar.gz"
```

### 部署目录（两方式通用）

```bash
mkdir -p ~/deerflow-deploy/{nginx,frontend,skills,.deer-flow,extensions-config}
# 从仓库复制：
cp docker/docker-compose-deploy.yaml ~/deerflow-deploy/docker-compose.yaml
cp docker/nginx/nginx.conf ~/deerflow-deploy/nginx/
cp config.example.yaml ~/deerflow-deploy/config.yaml
cp .env.example ~/deerflow-deploy/.env
cp -r skills/public skills/custom ~/deerflow-deploy/skills/   # 技能目录（compose 挂载）
cp extensions_config.json ~/deerflow-deploy/extensions-config/  # MCP/skills 开关（compose 挂载该目录且 env 指向其中文件，缺失时 agent 运行路径炸 FileNotFoundError）
```

---

## 四、配置

```bash
ssh root@<服务器IP> && cd ~/deerflow-deploy
```

### 1. `.env` 必填项（compose `:?` 硬校验，缺失直接拒绝启动）

```env
# ========== 必填 ==========
# 部署目录绝对路径（用 pwd 实测输出填，勿照抄示例、勿用 ${PWD}；根因与排障见 docs/company-server-deployment-guide.md）
DEER_FLOW_HOST_BASE_DIR=/root/deerflow-deploy/.deer-flow
DEER_FLOW_HOST_SKILLS_PATH=/root/deerflow-deploy/skills

# ========== legacy 可选（仅 --profile legacy 启用 ppt-converter 时需要；已有部署保留——回滚依赖，勿删） ==========
# PPT 转换 sidecar 共享密钥（生成：openssl rand -hex 32）。2026-12-03 起 ppt-converter 转 legacy profile，
# compose 不再 `:?` 强制该变量；默认部署走网关本地 LibreOffice，不读它。
PPT_CONVERTER_SECRET=<openssl rand -hex 32 的输出>

# ========== 生产强烈建议（不属 compose `:?` 硬校验） ==========
# 认证 JWT 密钥：缺失时后端自动生成并持久化到 .jwt_secret，不阻断启动——但生产应显式设置
#（BETTER_AUTH_SECRET 已于 2026-10-05 退役删除）
AUTH_JWT_SECRET=<openssl rand -hex 32 的输出>

# ========== 模型 API Key（按实际使用填，示例为当前主链路双出口） ==========
ARK_API_KEY=你的火山方舟密钥      # 字节豆包系（Chat/生图/视频）+ ViMax
QIHU_API_KEY=你的360密钥          # 360 网关（LLM/图/TTS 降级链）

# ========== 搜索 MCP（按需） ==========
METASO_API_KEY=你的密钥
```

### 2. `config.yaml` 关键项

模型花名册以 `config.yaml` 顶部 `models:` 段 / 仓库 `config.example.yaml` 实际在册为准（名单随模型批次流动，勿抄死）——从 `config.example.yaml` 复制后按需删减即可，示例（360 通道，2026-10-12 起聊天一律走 360；Ark 直连聊天已撤册，Ark 通道仅剩 seedream/seedance 生图生视频）：

```yaml
models:
  - name: qwen3.8-flash
    display_name: 360·Qwen 3.8 Flash（默认）
    use: deerflow.models.patched_openai:PatchedChatOpenAI
    model: qwen/qwen3.8-flash
    api_key: $QIHU_API_KEY
    base_url: https://api.360.cn/v1
    # …完整字段见 config.example.yaml（勿手抄此缩略示例）
```

数据库默认 SQLite 即可。活跃默认 `LocalSandboxProvider + allow_host_bash: false` **不提供 bash**，不能据此宣称 PPT、Remotion、知识卡等完整 Agent 执行能力可用。需要这些能力时，显式切换现有 `deerflow.community.aio_sandbox:AioSandboxProvider`，保持 `allow_host_bash: false`，并使用仓库根上下文构建的自包含镜像：

```bash
# Apple Silicon 先在 Docker Desktop 启用 Rosetta；Linux amd64 不需要模拟。
docker build --platform linux/amd64 -t deerflow-sandbox:local -f docker/sandbox/Dockerfile .
```

`sandbox.image` 指向该镜像，不得在容器启动后安装依赖。每个本地 Aio 容器的**程序内置默认值**是内存上限 3 GiB、shm 2 GiB、`replicas` 3（`config.yaml` 的 `sandbox:` 段未显式设置、`.env` 也无 `SANDBOX_*` 覆盖时生效；这是默认口径，不是生产目标——生产档 2026-12-03 起为 `6g` / `6`，见「六、日常运维 → 沙箱内存与暖池调整」）；默认 replicas=3 时使用回环地址 8080–8082；先检查 `/v1/sandbox`，再分别实测 `/v1/shell/exec` 与 `/v1/bash/exec`，并预检 PPT/Remotion/知识卡依赖。amd64 经 Rosetta 模拟可能更慢，长任务沿用技能的后台执行与日志检查，不盲目提高超时。本地 Docker 验证不代表公司服务器 provisioner 或部署拓扑已验证。

当前示例 `config_version` 为 **31**；升级时先运行 `make config-upgrade`，不要覆盖本地模型与密钥配置。`sandbox.environment` 保持 `{}`。技能密钥优先使用 active/request secrets；两者为空且 runtime 带有 `metadata.available_skills` 时，bash 默认注入范围收窄为「当前 Agent 白名单内已启用 public 技能的 `required-secrets` 声明 ∩ `QIHU_API_KEY` / `VOLCENGINE_VOICE_ACCESS_KEY` ∩ Gateway 进程 env 中有值的变量」。extensions 配置读取或解析失败时该默认通道零注入；正常无配置文件仍按 public 技能默认启用处理。

`DEER_FLOW_SKILL_SECRET_AUTOBIND` 仅是 runtime 没有 `available_skills`（字段缺失或为 `None`）时的 legacy 显式回退，默认关闭，正常技能调用无需开启。开启后注入范围是「全部启用技能声明并集 ∩ Gateway 进程 env」，required/optional 均计入并集，删除单个技能的声明不等于全局删除同名变量。开启前必须审计全部启用技能与 Gateway env，避免把同名密钥注入不需要它的沙箱。

**Aio 沙箱空闲回收**：代码与本地未显式覆盖时的默认均为 7200s（2 小时），减少长视频渲染工具调用空窗的误杀；显式 `idle_timeout` 仍优先，`0` 表示禁用。已有部署若显式写死 600，不会被新默认值覆盖，需由运维自行移除该覆盖或调整为 7200；本计划未修改服务器配置。config.yaml 是单文件只读挂载：`sed -i` / 编辑器保存换 inode 后，**运行中**的网关读到的仍是旧文件；让网关读新文件统一用 `docker compose up -d --force-recreate --no-deps gateway` 重新挂载（`restart` 要靠容器重启时重新解析挂载源才能读到新 inode——本机 Docker 29.2.0 实测能读到，服务器 Docker 版本未实测，不拿它当保证；recreate 两种情况都成立）。

### 3. 前端环境文件（可选）

```bash
cat > ~/deerflow-deploy/frontend/.env << 'EOF'
# 按需（通常留空——默认同源反代）
EOF
```

---

## 五、启动

```bash
cd ~/deerflow-deploy
docker compose up -d
docker compose ps          # 应见 nginx/frontend/gateway + 3×production-worker；默认无 legacy 容器（已有部署首次同步新 compose 后旧 legacy 容器不会自动停，见二）
docker compose logs -f --tail=50
```

浏览器访问 **http://你的服务器IP:2026**。

> **worker 重建会等 drain（最长 ~7 分钟属正常）**：`up -d` 期间勿 Ctrl-C / `docker kill`——根因与口径见 docs/production-server-ops-manual.md。

---

## 六、日常运维

```bash
docker compose logs -f gateway          # 后端日志
docker compose logs -f --tail=200       # 全部服务
docker compose restart gateway          # 单服务重启
# 改 .env 后必须 --force-recreate（restart 不生效，原因见 docs/production-server-ops-manual.md）：
docker compose up -d --force-recreate --no-deps gateway
```

### 更新部署（方式甲）

```bash
cd ~/deerflow && git pull
# 重建有变更的镜像（命令同第三节）→ 同步 compose/nginx → 重启
cp docker/docker-compose-deploy.yaml ~/deerflow-deploy/docker-compose.yaml
cp docker/nginx/nginx.conf ~/deerflow-deploy/nginx/
cd ~/deerflow-deploy && docker compose up -d
```

### legacy 服务启用 / 下线（ppt-converter / remotion-worker）

两个服务带 `profiles: [legacy]`，默认 `up -d` 不构建不启动。下线时已在跑的容器**不会被 `up -d` 停掉**（带不带 `--remove-orphans` 都一样），必须显式 stop/rm；`--profile` 是 compose 的全局 flag，放在子命令之前。

```bash
cd ~/deerflow-deploy
# 预检 compose 能否解析——必须用 --env-file 指向空文件：compose 总会从部署目录的 .env 取值，
# 只在命令前 env -u 摘不掉它，残留的 :? 会被 .env 里的密钥掩盖、预检假绿。
# 两条都要显式带 :? 要求的两个 host 路径变量（值只需是绝对路径，预检不校验目录存在）——
# 空 env-file 下第二条不带它们会报 `required variable DEER_FLOW_HOST_BASE_DIR is missing a value`、exit 1。
: > /tmp/zc-empty.env
DEER_FLOW_HOST_BASE_DIR="$PWD/.deer-flow" DEER_FLOW_HOST_SKILLS_PATH="$PWD/skills" docker compose --env-file /tmp/zc-empty.env config --services                         # 四行、exit 0
DEER_FLOW_HOST_BASE_DIR="$PWD/.deer-flow" DEER_FLOW_HOST_SKILLS_PATH="$PWD/skills" docker compose --profile legacy --env-file /tmp/zc-empty.env config --services        # 六行、exit 0
rm -f /tmp/zc-empty.env

# 启用 remotion-worker（启用前先读 docs/remotion-course-pipeline.md「部署形态」）
docker compose --profile legacy up -d remotion-worker

# 启用 / 回滚 ppt-converter——有条件的一条命令。网关经 env_file 只在【容器创建时】读
# PPT_CONVERTER_SECRET（restart 不重读）：只有网关容器创建时 .env 里已是当前这个密钥，一条命令才够；
# 密钥是网关上次创建之后才新增/修改的（或拿不准），网关里仍是旧值/空值、转换会 401，要先重建网关。
# 判别（只比时间、不读密钥值）：.env 最后修改时间 早于 网关容器创建时间 → 前提成立
TZ=UTC stat -c %y .env; docker inspect --format '{{.Created}}' deer-flow-gateway
# 前提成立 → 一条命令：
docker compose --profile legacy up -d ppt-converter
# 前提不成立 / 拿不准 → 不执行上面那条，改为依次执行（重建网关会中断在飞的对话 run，先确认静默窗口）：
#   docker compose up -d --force-recreate --no-deps gateway
#   docker compose restart nginx                                           # 网关重建后 IP 可能变化，不重启会 502
#   docker compose --profile legacy up -d --force-recreate ppt-converter   # converter 若是密钥改动前建的旧容器也要重建

# 下线（显式 stop + rm；不带 --profile 的 down 也不会清它们）
docker compose --profile legacy stop ppt-converter && docker compose --profile legacy rm -f ppt-converter
docker compose --profile legacy stop remotion-worker && docker compose --profile legacy rm -f remotion-worker
# remotion 停池后网关的池探测结果还会缓存 60 秒（成功与失败都缓存）：停池前 60 秒内有过一次成功探测时，
# 这期间 remotion_course 的 create 仍会被放行、留下一条无人认领的任务。要立即生效依次执行（否则等满
# 60 秒再验证）。restart 只重启进程清内存缓存、不涉及配置文件；会中断在飞 run，先确认静默窗口：
#   docker compose restart gateway
#   ( for i in $(seq 1 60); do [ "$(docker inspect --format '{{.State.Health.Status}}' deer-flow-gateway)" = healthy ] && { echo READY; exit 0; }; sleep 2; done; echo "NOT READY" >&2; exit 1 )   # 子 shell：失败时 $?=1，不关当前 shell
#   docker compose restart nginx
```

### 沙箱内存与暖池调整（AioSandboxProvider）

沙箱容器的 `mem_limit` / `shm_size` / `replicas` 在网关启动时从 `config.yaml` 的 `sandbox:` 段加载一次。`mem_limit` 是每个容器的硬顶不是预留，`shm` 用量计入同一 cgroup；`replicas` 是暖池**软上限**——活跃 + 暖容器总数达到该值时只驱逐最老的暖容器，活跃容器不会被强制停止，全活跃时只告警并照常创建。

1. 改 `config.yaml` 生效的 `sandbox:` 段（`AioSandboxProvider` 那段，不是注释示例）：设 `mem_limit`、`replicas`（生产档 2026-12-03 起 `6g` / `6`）；`shm_size` 保持默认 2g。
2. **先确认 `.env` 没有覆盖**：`grep -nE '^(SANDBOX_MEM_LIMIT|SANDBOX_SHM_SIZE)=' .env || echo 无覆盖`——env 优先级高于 `config.yaml`（空串 = 显式关闭上限），有则删除或对齐，保证 `config.yaml` 是唯一事实源。
3. 让网关重新加载：`config.yaml` 是单文件只读挂载，编辑器换 inode 后运行中的网关读到的仍是旧文件，用 `docker compose up -d --force-recreate --no-deps gateway`（统一口径，理由见「四-2」末段；不依赖 `restart` 在换 inode 后的行为）；随后 `docker compose restart nginx`（nginx 启动时解析网关 IP，网关重建后可能变化，不重启会 502）。两步都会中断在飞的对话 run（重启后被标为 error、不自动续跑），先确认静默窗口（`runs` 表无 pending/running）。
4. 重建旧沙箱容器：旧容器保留创建时的 `--memory`，且会被网关重新发现并复用，须删掉让它按新上限重建。只删上限仍是旧值的容器（示例按旧值 3 GiB = `3221225472` 过滤；线程数据在宿主 bind mount 上不丢，容器内未落盘的进程态会丢，所以同样要在无活跃 run 的窗口做）：

```bash
PREFIX=$(awk '/^[[:space:]]*sandbox:[[:space:]]*$/ { in_sandbox=1; next } in_sandbox && /^[^[:space:]#]/ { in_sandbox=0 } in_sandbox && /^[[:space:]]*container_prefix:[[:space:]]*/ { line=$0; sub(/^[[:space:]]*container_prefix:[[:space:]]*/, "", line); print line; exit }' config.yaml)
PREFIX=${PREFIX:-deer-flow-sandbox}   # config.yaml 未设 container_prefix 时的代码默认
docker ps -aq --filter "name=${PREFIX}-" | xargs -r docker inspect --format '{{.Id}} {{.HostConfig.Memory}}' \
  | awk '$2==3221225472{print $1}' | xargs -r docker rm -f
```

5. 探针：发起一次对话后 `docker ps --filter "name=${PREFIX}-" -q | head -1 | xargs -r docker inspect --format '{{.Name}} {{.HostConfig.Memory}}'` → `6442450944`（= 6 GiB）。

### 备份 / 恢复数据

```bash
# 备份（SQLite + 上传文件 + 任务数据都在 .deer-flow；栈停止后的冷备份——部署前备份纪律与运行中热备见 docs/production-server-ops-manual.md）
tar czf ~/deerflow-backup-$(date +%Y%m%d).tar.gz -C ~/deerflow-deploy .deer-flow/
# 恢复
cd ~/deerflow-deploy && tar xzf ~/deerflow-backup-日期.tar.gz && docker compose restart
```

### 磁盘空间不足

```bash
df -h
# ⚠️ 绝不执行 `docker system prune -a`（红线完整口径见 docs/production-server-ops-manual.md）。空间紧张时：
docker image prune            # 只清 dangling（无 -a）
docker rmi <具体旧版本镜像名>   # 按名逐个删，保留当前版与上一版回退档
```

---

## 七、常见问题排查

- **访问不了页面**：`docker compose ps` + `ss -tlnp | grep 2026` 正常 → 查火山云安全组 2026/TCP 放行。
- **gateway 起不来**：`docker compose logs gateway | tail -100`；常见为 config.yaml 缩进错误、`.env` 必填项缺失（compose `:?` 会直接拒绝启动并点名变量）。
- **视频任务一直排队**：查 production-worker 容器是否在跑、`.deer-flow/data/deerflow.db` 所在盘是否满。remotion-worker 默认不启动（legacy profile）：池不在时 `remotion_course` 的创建请求返回 503、不会入队排队——例外是刚停池后的 60 秒探测缓存窗口，这期间创建的会被受理却无人认领（见「六 → legacy 服务启用 / 下线」）；确需该能力按同节拉起。
- **PPT 导出 401**：仅 `--profile legacy` 启用 ppt-converter 后相关——网关容器内的 `PPT_CONVERTER_SECRET` 与 ppt-converter 容器内值不一致。常见成因：`.env` 里的密钥是网关上次创建之后才新增/修改的（网关经 `env_file` 只在创建时读，`restart` 不重读），或 converter 是密钥改动前创建的旧容器——两侧各 `up -d --force-recreate` 一次即可对齐（见「六 → legacy 服务启用 / 下线」）。默认部署走网关本地 LibreOffice，不经 sidecar，不会出现此错。
