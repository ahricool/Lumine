# Lumine

一个通用的递归自我改进 Agent。输入任务目标和验收标准，选择探索预算与轮数。Lumine 生成多个候选，把评估反馈用于后续修改，并学习下一轮如何分配探索机会。

## 快速启动

Lumine 只部署应用容器，不下载或托管模型。先准备 Git、Docker Compose v2、Bash 和 awk，首次配置时在仓库根目录执行

```bash
cp -n .env.example .env
chmod 600 .env
```

在 `.env` 中选择一种调用方式。修改后重新启动相关服务。任务内容、候选和反馈会发送到所选模型服务，可能消耗额度。两种方式之间不会自动切换。

### 方式一　外部 API

保留 `LUMINE_PROVIDER=api`，填写 `LUMINE_API_KEY`。默认使用 OpenAI 的 `gpt-4.1-mini`。其他服务可修改 `LUMINE_BASE_URL` 和 `LUMINE_MODEL`，需支持 Chat Completions、temperature、max_tokens 和 JSON Schema 结构化输出。公网服务请使用 HTTPS。

### 方式二　宿主机 Codex

在宿主机安装 uv、Python 3.13 和 [Codex CLI](https://developers.openai.com/codex/noninteractive/)，执行 `codex login` 完成登录。已在 macOS、Docker Desktop 和 Codex CLI 0.179.0 上验证。将 `.env` 中的 `LUMINE_PROVIDER` 改为 `codex`，留空 `LUMINE_API_KEY`，按账号权限选择 `LUMINE_CODEX_MODEL`。运行 `openssl rand -hex 32`，把结果填入 `LUMINE_CODEX_TOKEN`，这是容器和宿主机之间的独立令牌。

在宿主机单独打开终端运行以下命令，并在使用期间保持运行。修改模型或令牌后，两端都要重启。

```bash
bash scripts/codex-host.sh
```

适配器只监听 `127.0.0.1:8311`。容器经 `host.docker.internal` 提交文本，不挂载 Codex 凭据，无需 SSH。宿主机在临时目录运行只读的 `codex exec`，禁用 shell、网络搜索、应用和子代理。提示词经标准输入传递，单次最多 180 秒，同时最多三次。关闭适配器用 Ctrl+C。Codex 仍使用登录账号的远端模型。原生 Linux Docker 的网关通常无法访问宿主机回环端口，此时可用外部 API 或在宿主机直接运行后端，不要将适配器暴露到公网。

### 启动应用

从旧版升级时，先在干净的 main 分支执行 `git pull --ff-only origin main`，再对照 `.env.example` 更新已有配置。旧部署如仍有独立的模型容器，只停止并删除该项目的旧模型容器，保留应用的 agent 数据卷。手动部署期间请勿运行任务。

确认[镜像发布工作流](https://github.com/ahricool/Lumine/actions/workflows/docker-image.yml) 已发布目标提交。在干净的 main 分支执行

```bash
bash deploy.sh
```

打开[控制台](http://127.0.0.1:8310)，点击「新建任务」。例如要求用一句话向小学生解释云为什么是白色，标准为准确、易懂，限定 80 字符，必含“光”和“水滴”。创建后选择轮数并点击「开始运行」。点击任务名切换任务，点击树节点查看答案和改进建议。

- 关闭浏览器后任务继续运行。暂停时取消未完成的客户端请求，外部服务可能仍在计算。继续运行时所选轮数包含当前未完成轮。
- 执行 `docker compose down` 停止应用。SQLite 数据保存在命名卷 agent 中。重启后中断的任务显示为暂停。
- 任务绑定调用方式、服务地址、模型名称、版本和评估配置。同名模型更新时请修改 `LUMINE_MODEL_REVISION`。不匹配的历史只能查看，继续探索请新建任务。缺少凭据时仍可查看历史。
- 默认单进程、单用户，一次只运行一个任务。应用只监听本机，未实现登录和访问隔离。任务与输出以明文保存在本机。不要将应用对公网开放或提交 `.env`。

## 镜像构建与部署

[GitHub Actions](.github/workflows/docker-image.yml) 在 PR 中构建镜像，使用无网络容器检查首页和任务 API。PR 无镜像发布权限。推送至 main 或在 main 手动运行工作流时，Buildx 将包含 Vue 前端和 Python 后端的 linux/amd64 与 linux/arm64 镜像发布到 `ghcr.io/ahricool/lumine`，同时写入 `main`、`latest`、`sha-<短提交号>` 和 `sha-<完整提交号>` 标签。工作流使用仓库的 GITHUB_TOKEN。

- `bash deploy.sh` 快进到 origin/main，兼容旧的 `--external` 参数。已有最新代码时可用 `bash scripts/run-image.sh` 跳过 Git 更新。
- 两个入口都先拉取完整提交号对应的镜像，核验 OCI revision，再按 GHCR 摘要启动并等待健康检查。校验失败时不会替换运行中的容器。部署不在本机构建镜像，也不会回退到 latest。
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

后端用 Python 3.13、uv、FastAPI 和 SQLite。前端用 Vue 3、TypeScript、Vite 与 pnpm。Docker 通过多阶段构建把前端打包到同一服务中。分开开发时在两个终端依次执行以下命令，后端需设置可从宿主机访问的模型地址。若 Docker 占用 8310，请先停掉应用容器。

```bash
uv sync --frozen
uv run pytest -q
uv run ruff check src tests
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
