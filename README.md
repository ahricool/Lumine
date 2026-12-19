# Lumine

一个通用的递归自我改进 Agent。输入任务目标和验收标准，选择探索预算与轮数。Lumine 生成多个候选，把评估反馈用于后续修改，并学习下一轮如何分配探索机会。

## 快速启动

Docker Compose 启动 Lumine 和 PostgreSQL 19 两个服务，模型由外部 API 或宿主机 Codex 提供。先准备 Git、Docker Compose v2 和 Bash，首次配置时在仓库根目录执行

```bash
cp -n .env.example .env
chmod 600 .env
```

先运行 `openssl rand -hex 32`，将结果填入 `.env` 的 `POSTGRES_PASSWORD`。首次初始化后请保留这个密码。修改已有数据库密码时，需要同时更新数据库角色和配置文件。

在 `.env` 中选择一种模型调用方式。修改后重新启动相关服务。任务内容、候选和反馈会发送到所选模型服务，可能消耗额度。两种方式之间不会自动切换。

### 方式一　外部 API

保留 `LUMINE_PROVIDER=api`，填写 `LUMINE_API_KEY`。默认使用 OpenAI 的 `gpt-4.1-mini`。其他服务可修改 `LUMINE_BASE_URL` 和 `LUMINE_MODEL`，需支持 Chat Completions、temperature、max_tokens 和 JSON Schema 结构化输出。公网服务请使用 HTTPS。

### 方式二　宿主机 Codex

在 Mac 上开启「系统设置 → 通用 → 共享 → 远程登录」，允许已登录 [Codex CLI](https://developers.openai.com/codex/noninteractive/) 的用户通过 SSH 登录。宿主机需提供 `python3`。在 Lumine 的 `.env` 中填写以下配置，密码使用单引号包裹。

```dotenv
LUMINE_PROVIDER=codex
LLM_CLI_SSH_USERNAME=
LLM_CLI_SSH_PASSWORD=''
```

默认通过 `host.docker.internal:22` 连接，使用 `~/.local/bin/codex`。如果 `command -v codex` 显示其他路径，修改 `LLM_CLI_CODEX_PATH`。部署脚本自动读取宿主机公钥 `/etc/ssh/ssh_host_ed25519_key.pub`。若直接运行 Compose 或使用其他 SSH 主机，需在 `.env` 中设置 `LUMINE_SSH_HOST_KEY` 为目标主机的 SSH 公钥全文。

应用只读挂载 `.env`。请保管好其中的 SSH 密码，该账号的权限也适用于 SSH 登录。每次请求通过 SSH 启动一次只读的 `codex exec`，沿用宿主机登录，提示词通过标准输入传入，执行限时 180 秒，无需额外端口或常驻进程。修改配置后重新部署。

### 启动应用

从旧版升级时，先在干净的 main 分支执行 `git pull --ff-only origin main`，再对照 `.env.example` 更新已有配置。旧部署如仍有独立的模型容器，只停止并删除该项目的旧模型容器，保留应用的 agent 数据卷。手动部署期间请勿运行任务。

确认[镜像发布工作流](https://github.com/ahricool/Lumine/actions/workflows/docker-image.yml) 已发布目标提交。在干净的 main 分支执行

```bash
bash deploy.sh
```

打开[控制台](http://127.0.0.1:8310)，点击「新建任务」。例如要求用一句话向小学生解释云为什么是白色，标准为准确、易懂，限定 80 字符，必含“光”和“水滴”。创建后选择轮数并点击「开始运行」。点击任务名切换任务，点击树节点查看答案和改进建议。

- 关闭浏览器后任务继续运行。暂停时取消未完成的客户端请求，外部服务可能仍在计算。继续运行时所选轮数包含当前未完成轮。
- 执行 `docker compose down` 停止应用。PostgreSQL 数据保存在命名卷 `pgdata` 中。请勿使用 `down -v`，它会删除数据卷。重启后中断的任务显示为暂停。
- 任务绑定调用方式、服务地址、模型名称、版本和评估配置。同名模型更新时请修改 `LUMINE_MODEL_REVISION`。不匹配的历史只能查看，继续探索请新建任务。缺少凭据时仍可查看历史。
- 默认单进程、单用户，一次只运行一个任务。应用只监听本机，未实现登录和访问隔离。任务与输出以明文保存在本机。不要将应用对公网开放或提交 `.env`。

## 数据库与升级

使用 [PostgreSQL 官方镜像](https://hub.docker.com/_/postgres) `postgres:19-alpine`，跟随 19 系列的小版本更新。[官方版本政策](https://www.postgresql.org/support/versioning/)为每个大版本提供五年支持。数据库只在 Compose 网络内提供服务，默认库名和用户均为 `lumine`。应用等待数据库健康后启动。

升级前先暂停任务，备份旧的 `agent` 卷并保留原 Compose 项目名。首次创建 PostgreSQL 的 `tasks` 表时，应用从只读挂载的 `agent` 卷中读取 `agent.db`，按原顺序导入全部任务。建表和导入在同一事务中完成，失败时回滚。表已存在时不再导入。SQLite 文件保留，后续写入只使用 PostgreSQL。

## 镜像构建与部署

[GitHub Actions](.github/workflows/docker-image.yml) 在 PR 中构建镜像，在临时 PostgreSQL 实例上检查首页、任务 API 和重启后的数据读取。PR 无镜像发布权限。推送至 main 或在 main 手动运行工作流时，Buildx 将包含 Vue 前端和 Python 后端的 linux/amd64 与 linux/arm64 镜像发布到 `ghcr.io/ahricool/lumine`，同时写入 `main`、`latest`、`sha-<短提交号>` 和 `sha-<完整提交号>` 标签。工作流使用仓库的 GITHUB_TOKEN。

- `bash deploy.sh` 快进到 origin/main，兼容旧的 `--external` 参数。已有最新代码时可用 `bash scripts/run-image.sh` 跳过 Git 更新。
- 两个入口都先拉取完整提交号对应的镜像，核验 OCI revision，再用固定摘要的镜像检查挂载的配置，检查通过后拉取数据库镜像、等待就绪、验证数据库连接，然后替换应用并等待健康检查。校验失败时不会替换运行中的容器。部署不在本机构建镜像，也不会回退到 latest。
- 若包为私有，先为部署机配置具有包读取权限的 GHCR 登录。直接执行 `docker compose up` 默认拉取 main 浮动标签，正式部署请使用上述脚本。

## 与 DREAM-RSI 的对应关系

参考[论文公式 1](https://arxiv.org/pdf/2609.14858)、[项目说明](https://www.dream-rsi.com/)及 [Google Research 实现](https://github.com/google-research/dream-rsi/tree/8ec35bd2538220517ce1bfca4282db21b8c518db)。uv 锁定上游 Apache-2.0 包。搜索循环与任务管理位于 src/lumine。

1. **探索**　runner.py 按策略分批调用模型。三个分支分别尝试直接求解、替代思路、反思改进，每条最多三层，每轮共 3 至 9 次尝试。分支首个节点可参考历史最佳答案，后续节点获得同一分支的父答案和反馈。一次可连续执行 1 至 10 轮。
2. **固定评估**　model.py 用独立的模型请求按标准给出 0 至 100 分和反馈。可选的必含词按大小写精确匹配，字符上限按去掉首尾空白后的 Unicode 码点计数。违反规则或输出截断时综合分为零，保留记录但不参与最佳答案选择。整轮无合格答案时沿用历史最佳，没有历史最佳则从任务目标重新探索。模型、规则和任务在循环内保持不变。历史最佳答案仅在严格提升时替换。
3. **冻结探索树**　engine.py 把实际执行的尝试转换为上游 RawTrace 和 TraceStore。回放使用官方 TraceEnv 的合法动作与 probe_batch，先访问父节点，再揭示子节点，无法访问未探索的结果。
4. **离线学习**　模型读取本轮观测、已有版本的回放得分和预算曲线，连续提出两版策略。策略限制为搜索模式、起始分支和并行宽度。均衡模式优先浅层，纵深模式优先继续已有分支，高分模式优先最近得分高的分支，未打开分支初始优先值取 70。在线与离线共用 choose。
5. **评分与更新**　每个策略在全部同任务历史树上按 0、0.25、0.5、0.75、1 五档偏好回放。首版将偏好线性映射到 1 至本树节点总数的预算。调用上游 _pareto_summary 计算归一化质量与成本曲线面积，扣除串行开销。默认惩罚系数 0.05，全零树不计入均值。回放无需调用模型。选取同池最高分策略，平分保留较早的版本。不同轮的历史池不同，趋势可能下降。

首版以文本任务和受约束的策略改写实现论文主循环。尚未接入通用工具执行、工作树修改、任意 Python 策略重写和论文的专用科学基准。模型生成的代码按文本展示。每轮最多发起 2 × 节点数 + 2 个模型请求，重试另计。API 模式每次生成最多 512 tokens，评估和策略改写每次最多 220 tokens。Codex 模式遵循 CLI 的输出限制。

## 开发与验证

后端用 Python 3.13、uv、FastAPI 和 PostgreSQL 19。前端用 Vue 3、TypeScript、Vite 与 pnpm。Docker 通过多阶段构建把前端打包到同一服务中。测试通过 Docker 启动临时 PostgreSQL 19，使用随机的本机端口和独立测试库，结束后删除测试容器。分开开发时，后端通过标准 `PGHOST`、`PGPORT`、`PGDATABASE`、`PGUSER` 和 `PGPASSWORD` 环境变量连接独立开发库。若 Docker 占用 8310，请先停掉应用容器。

```bash
uv sync --frozen
uv run pytest -q
uv run ruff check src tests
# 已在本机启动独立开发库并配置连接变量时
uv run --env-file .env uvicorn --app-dir src lumine.api:app --reload --port 8310
```

```bash
cd web
corepack enable
pnpm install --frozen-lockfile
pnpm build
pnpm dev
```

API 文档位于 [/docs](http://127.0.0.1:8310/docs)。写请求需要 `X-Lumine: agent` 请求头。它用于约束浏览器请求，不承担身份认证。测试使用临时数据库和模型替身，回放运行真实的上游代码。更多约定见 [agent.md](agent.md)。
