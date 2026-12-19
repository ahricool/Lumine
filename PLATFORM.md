# Lumine 控制中心

## 使用方式

本阶段面向单管理员。登录后在「主机」接入设备，在「Agent」指定主机、模型、角色和运行限制。「设置」管理默认分配策略、全局及账号并发、项目和工作空间。「新建任务」可仅保存或创建并运行。普通文本任务执行一次，RSI 任务可指定轮数、节点数、必含词与长度上限。工作台提供执行记录、模型回执、实时事件、交付文本和控制操作。

主机容量、Agent 容量、账号配额、系统容量均按 **Run** 计数。一个 RSI Run 仍可并行请求最多三个分支。两台主机容量为 2 和 1 时，全局及管理员配额都至少设为 3。若 A 上两个 Agent 和 B 上一个 Agent 的容量均为 1，三个 Run 可以同时进行。停止接单或维护适合排空主机。停用或归档 Worker 主机会断开连接，先等执行结束可避免待确认任务。

## 升级与回退

1. 先停止新提交，暂停在运行的旧任务并核对检查点，备份 PostgreSQL、旧数据卷和配置。不要让旧版进程与新调度器同时写入。保留原 Compose 项目名、数据库卷、数据库密码和会话密钥。
2. 在隔离库验证后，按 [部署约定](agent.md) 执行版本发布。数据库入口为 `uv run alembic upgrade head`。全新环境先设置独立的 `POSTGRES_PASSWORD` 和 `SECRET_KEY`。容器内使用只读挂载，文件需允许 UID/GID 10001 读取。多个控制中心使用同一个数据库、同一套模型及资源配置和相同的会话密钥。
3. `0003_platform` 保留 users、tasks 和旧 JSON 历史。旧版运行中与排队中的任务缺少可验证租约，标为中断后由用户确认。旧数据没有创建时间，迁移时填入升级时间。既有密码不重置。预建未设密账号由管理员在服务端初始化。

```sh
docker compose run --rm --no-deps lumine .venv/bin/python -m lumine.users set_password --email '<管理员邮箱>'
```

4. 首次启动从既有 `.env` 创建共享的默认主机和 Agent。Codex 初始容量取 `LUMINE_CODEX_CONCURRENCY`，API 初始容量为 2。启动时同步默认连接类型、地址和端口，后续容量由控制台维护。保留原有的 SSH 和 API 登录配置。只有额外资源、没有可用默认模型的部署可显式设置 `LUMINE_ALLOW_UNCONFIGURED_DEFAULT=true`，允许镜像预检跳过默认模型。未配置的默认主机仍显示不可用，可停用。
5. 核对健康接口、匿名访问限制、历史任务、Worker 心跳和测试任务。已有资源、事件或 Run 时迁移会拒绝直接降级。需要回滚时停写，保留新库备份，再恢复升级前的数据库与对应旧镜像。原 US、SG、Tailscale、证书、监听地址、端口和防火墙逻辑保持不变。

## 接入 Worker

每台 Linux 或 macOS 执行机使用自己的 Codex 登录和独立令牌。推荐使用专用低权限系统账号。控制中心的 Web 表单只填配置引用，不填密钥。修改服务端环境后重启所有应用实例。

1. 生成独立的随机值 `openssl rand -hex 32`，在控制中心 `.env` 中设置 `LUMINE_RESOURCE_EAST_TOKEN`，至少 32 个字符。安全地将同一个值交给对应设备。其他设备换用新引用和新令牌。
2. 在「主机 → 新增主机」选择 Worker，引用填 `EAST`，保存并记下主机 ID。每台主机一个连接，Worker 从执行机主动发起连接。无需向控制中心开放执行机的入站端口。
3. 安装 uv、Python 3.11 或更高版本及已登录的 Codex CLI。将同一版本的 `src/lumine/worker.py`、`probe.py` 和 `codex_host.py` 放在同一目录。也可以使用项目 checkout。通过本机服务管理器的受保护环境文件设置以下变量。不要提交环境文件。

```dotenv
LUMINE_WORKER_URL=wss://lumine.ahri.cool/api/worker/<主机ID>
LUMINE_WORKER_TOKEN=<该主机的独立令牌>
LLM_CLI_CODEX_PATH=~/.local/bin/codex
# 可选，冒号分隔，填已有且当前用户可写的绝对目录
LUMINE_WORKER_DIRS=/srv/lumine/tmp
```

4. 在脚本目录执行 `uv run --env-file /path/to/worker.env worker.py`。可将同一命令交给 systemd 或 launchd 托管，设置异常退出后重启。Worker 自行重连，令牌放在 Authorization 请求头中。仅本机回环测试使用 ws。主机页面的连接测试会主动请求一次资源采集。CLI 版本检查不消耗模型预算，登录是否有效需通过实际任务确认。
5. 使用现有 HTTPS 网关时，先核实上游支持 WebSocket Upgrade，SSE 不缓冲，并保留原来源地址与 HTTPS 头。以下指令可合入现有代理 location，保留该站点原有的唯一 proxy_pass。将 map 放在 http 层。此处只给出运维说明，本次开发没有更改网关。

```nginx
map $http_upgrade $lumine_connection {
    default upgrade;
    '' close;
}
# 以下指令放入已有 location
proxy_http_version 1.1;
proxy_set_header Upgrade $http_upgrade;
proxy_set_header Connection $lumine_connection;
proxy_buffering off;
proxy_read_timeout 90s;
```

## 其他 Runtime

- SSH 主机在页面填写地址、端口和引用。配置 `LUMINE_RESOURCE_BUILD_USERNAME`、`LUMINE_RESOURCE_BUILD_HOST_KEY` 和 `LUMINE_RESOURCE_BUILD_PRIVATE_KEY` 或 `LUMINE_RESOURCE_BUILD_PASSWORD`。使用经可信渠道核实的完整公钥。私钥用单引号包裹的多行 OpenSSH 格式。可设置 `LUMINE_RESOURCE_BUILD_CODEX_PATH`。原默认 SSH 也支持 `LLM_CLI_SSH_PRIVATE_KEY`。
- HTTP 主机是外部服务的逻辑资源，引用 `CLOUD` 对应 `LUMINE_RESOURCE_CLOUD_BASE_URL`、`LUMINE_RESOURCE_CLOUD_MODEL`、`LUMINE_RESOURCE_CLOUD_API_KEY`。地址包括服务的 API 根路径，不含查询参数或凭据。探测使用 GET /models。404 或 405 表示无目录，显示待实际调用确认。RSI 需要支持 JSON Schema。只展示返回的 total_tokens 和明确以美元报告的 cost_usd，未返回则显示空值。
- 一个连接配置关联一个 Runtime，需要其他连接可再建资源。Agent 可设置图标、描述、角色、系统提示、模型及版本、临时目录、调用上限、时限、并发和标签。Codex 模型留空时使用执行账号默认值。指定模型时校验 CLI 返回的名称。模型别名、权重或评估环境变化时更新版本。
- 仅开放纯文本模式。权限模型保留只读、工作区写入、网络和命令执行等级，当前适配器拒绝启用这些权限和工具。项目与工作空间提供逻辑归属与主机偏好。Codex 每次调用使用独立临时目录，Worker 只允许本机配置的临时根目录。无持久共享文件、外部命令、Git 修改或实时向正在推理的模型插话功能。等待确认表示上次执行结果不确定。

## 执行与恢复

| 模块 | 职责 |
| --- | --- |
| resources、inventory、transport | 主机及 Agent 配置、授权过滤、SSH 公钥校验、并行健康检查和系统采集 |
| bridge、worker | 认证长连接、短期 PostgreSQL 请求转交、心跳、断线及取消处理 |
| runtime、model | 模型配置、适配器生命周期、实际模型校验、用量、生成及评估提示 |
| scheduler、runner、execution | 分配与租约、进程生命周期、调用预算及单次执行 |
| engine | 未改动的 DREAM-RSI 探索树、回放和策略比较 |
| store、console、api | 数据库读写、用户范围、审计、分页、实时事件和中文 Web 控制台 |

- tasks 保存目标和 RSI 检查点。task_runs 独立保存运行状态、截止时间、执行者、租约期限和递增版本。run_allocations 保留逐次分配的配置快照。run_events、artifacts、usage_records、audit_logs 分别记录事件、交付、用量和管理操作。主机连接与模型配置保存在 hosts 与 agents 的配置中，库中只保存凭据引用。
- 领取时短暂持有事务级 advisory lock，配合行锁、SKIP LOCKED 与每任务唯一未结束 Run 索引。先选最久未分配的用户，再按用户内优先级降序、入队顺序分配。已有执行不会被抢占。按权限、健康、接单状态、容量、运行环境、模型、标签、目录与历史签名过滤。最低负载按主机和 Agent 的占用比例排序，轮询使用数据库游标，工作区优先使用上次主机。没有候选时保留队列并记录原因。
- 领取后释放调度事务，再开始模型调用。执行租约 15 秒，运行时约每 0.6 秒检查控制指令并续租。所有进度写入先锁定 Run，核验 worker、epoch、未过期时间和合法状态。线上请求先登记调用，结果与检查点提交后才扣减未完成数。初次分配和故障再分配共享原时间与调用上限。手动继续、确认、重试会创建新 Run，预算重新计量。
- 正常路径为待运行 → 排队 → 已分配 → 启动 → 运行 → 完成。暂停和取消分别经过暂停中和取消中，排队时可直接停止。失败和超时可主动重试。租约过期且没有未保存的调用时从安全检查点重新排队。未确认结果的调用进入等待确认。可能已产生费用，务必核对后再确认。数据库只保证有效执行权唯一，不能保证外部模型只计费一次。
- Worker 每约 7 秒报告心跳，20 秒没有更新时停止向该主机调度。SSH 与 API 默认每 30 秒探测一次。每台设备的请求单独处理。控制中心实例可不同于持有 WebSocket 的实例。worker_requests 暂存未发出的提示和待取回的结果，发送后清除提示，完成或断开后删除请求。已发送请求不会在重新连接后重发。数据库及备份应按用户数据保护。
- 浏览器使用 SSE 和 Last-Event-ID 续传。事件按用户串行分配 ID，历史按游标分页。界面定时刷新资源概况，执行记录根据事件更新。任务不依赖浏览器页面常驻。单管理员场景沿用现有登录与任务隔离，暂不扩展 IAM。
- 实际模型名称或提供商变化时丢弃不兼容结果。物理地址独立于任务、模型版本、角色提示、工作区和评分版本。旧签名只能在可核验的原配置下恢复。新任务指定的主机和 Agent 是硬约束，需要自动换机时选择自动分配。

## 可复现验证

```sh
uv sync --frozen
uv run pytest
uv run ruff check src tests migrations
(cd web && pnpm install --frozen-lockfile && pnpm build)
docker build -t lumine:platform-check .
```

浏览器验证从仓库根目录启动。脚本创建本机隔离环境，通过标准输入向 Playwright 传入一次性随机测试密码，结束后自动释放服务和临时数据库。

```sh
(cd web && pnpm exec playwright install chromium)
PYTHONPATH=src uv run python tests/lab.py
```

已有本地 Chromium 时，可通过 CHROMIUM 指向可执行文件。设置 CAPTURE 为已有目录可保存界面截图。

### 2026-12-20 本地记录

- 原版 72 项测试通过，新增 5 项在原版全部失败。修复后全量 84 项通过。Ruff、前端构建、Docker 镜像与独立 Compose 冒烟通过。PostgreSQL 19 升级到 0003_platform，重启容器后仍保留排队任务。
- 两个独立 SSH 测试服务分别用密码、私钥认证。共三个 Agent 和十个任务，实测主机峰值 2 和 1。断掉 A 后 B 继续执行。两个真实 Uvicorn 进程、两个出站 Worker、真实 WebSocket 及本地模拟 CLI 和 HTTP 服务验证了执行、掉线、回执与 RSI 回放。强制终止控制中心后先验证有效租约，再人为推进租约过期，核对保存的节点、待确认恢复和事件续传。
- Playwright 在 1366 和 390 像素验证登录、总览、主机、Agent、设置、任务、工作台、RSI、异常、长文本与浏览器网络断开后重连。另在本机通过 Worker 调用已登录的真实 Codex CLI 0.179.0，一次直接文本任务返回预期答案。未使用真实外部 Chat Completions 账号，未在跨物理机或线上 SG 网关测试。
- 后续优先补充真实跨机和 WSS 长稳验证、持久文件隔离及可审计工具，再扩展其他 CLI、Git 工作流与协作。当前 Worker 以 Linux 和 macOS 为目标，Windows、持久 Git 工作区、任意命令执行及完整 IAM 尚未实现。
