# Lumine

一个通用的递归自我改进 Agent。输入任务目标和验收标准，选择探索预算与轮数。Lumine 生成多个候选，把评估反馈用于后续修改，并学习下一轮如何分配探索机会。

## 快速启动

使用 Git 克隆仓库，安装 Docker Compose v2、Bash、curl 及 sha256sum 或 shasum。首次启动前，确认 [镜像发布工作流](https://github.com/ahricool/Lumine/actions/workflows/docker-image.yml) 已成功发布目标提交。在干净的 main 分支执行

```bash
bash deploy.sh
```

首次启动会下载并校验约 469 MiB 的 [Qwen2.5-0.5B-Instruct GGUF](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF)，使用 llama.cpp 在 Docker 内提供本地推理。模型文件放在 data/models，未纳入版本控制。模型端口仅在容器网络内可见。

打开 [控制台](http://127.0.0.1:8310)，点击「新建任务」。例如要求用一句话向小学生解释云为什么是白色，标准为准确、易懂，限定 80 字符，必含“光”和“水滴”。选择 2 轮后点击「开始运行」。点击任务名切换任务，点击树节点查看答案和改进建议。回放池可展开查看策略版本和访问顺序。

- 关闭浏览器后任务继续运行。暂停时取消未完成的客户端请求，模型服务可能仍在计算。继续运行时所选轮数包含当前未完成轮。
- 停止服务可执行 `docker compose --profile local down`。SQLite 数据保存在命名卷 agent 中。重启后中断任务显示为暂停，点击继续运行即可。
- 默认单进程、单用户，本地监听 127.0.0.1。未实现登录和访问隔离，不要直接对公网开放。任务与模型输出以明文保存在本机。一次只执行一个任务，任务内允许并行提交候选，本地推理容器默认串行处理请求。

## 镜像构建与部署

[GitHub Actions](.github/workflows/docker-image.yml) 在 PR 中构建镜像，使用无网络容器检查首页和任务 API。PR 无镜像发布权限。推送至 main 或在 main 手动运行工作流时，Buildx 将包含 Vue 前端和 Python 后端的 linux/amd64 与 linux/arm64 镜像发布到 `ghcr.io/ahricool/lumine`，同时写入 `main`、`latest`、`sha-<短提交号>` 和 `sha-<完整提交号>` 标签。工作流使用仓库的 GITHUB_TOKEN。

- `bash deploy.sh` 快进到 origin/main，并使用本地模型。只想启动当前检出的已发布版本时，可执行 `bash scripts/start-local.sh`，它不会更新 Git。
- `bash deploy.sh --external` 同样更新 main，只部署应用服务。先按下节配置模型。
- 两种模式都先拉取完整提交号对应的应用镜像，核验镜像的 OCI revision，再按 GHCR 摘要启动并等待健康检查。拉取或版本校验失败时不会替换运行中的容器。可以在工作流成功后重试。部署不在本机构建镜像，也不会回退到 latest。
- 若包为私有，先为部署机配置具有包读取权限的 GHCR 登录。不要将令牌写入仓库。独立的 llama.cpp 推理服务继续使用上游固定摘要，权重保存在宿主机。
- 直接执行 `docker compose up` 默认拉取 main 浮动标签。正式部署请使用上述脚本，以匹配提交和校验摘要。

## 接入自己的模型

可使用支持 Chat Completions、JSON Schema 结构化输出和 temperature 的服务。在仓库根目录的 .env 中配置以下变量，执行 `bash deploy.sh --external`。本地启动脚本会显式选择内置模型。外部模型会收到任务、候选和反馈，可能产生费用。

```dotenv
LUMINE_BASE_URL=https://your-provider.example/v1
LUMINE_MODEL=your-model-id
LUMINE_MODEL_REVISION=your-model-version
LUMINE_API_KEY=
LUMINE_PORT=8310
```

服务端保管密钥。任务绑定模型服务地址、名称、版本和评估配置。配置不匹配或缺少版本记录的旧任务仅可查看，继续探索请新建任务。外部服务若原地替换同名模型权重，需要同步更新 LUMINE_MODEL_REVISION。本地启动脚本自动使用权重文件校验值。小模型适合验证流程，可能给错误答案高分、重复答案或重复提出同一策略。模型评分仅用于搜索排序。

## 与 DREAM-RSI 的对应关系

参考[论文公式 1](https://arxiv.org/pdf/2609.14858)、[项目说明](https://www.dream-rsi.com/)及 [Google Research 实现](https://github.com/google-research/dream-rsi/tree/8ec35bd2538220517ce1bfca4282db21b8c518db)。uv 锁定上游 Apache-2.0 包。搜索循环与任务管理位于 src/lumine。

1. **探索**　runner.py 按策略分批调用模型。三个分支分别尝试直接求解、替代思路、反思改进，每条最多三层，每轮共 3 至 9 次尝试。分支首个节点可参考历史最佳答案，后续节点获得同一分支的父答案和反馈。一次可连续执行 1 至 10 轮。
2. **固定评估**　model.py 用独立的模型请求按标准给出 0 至 100 分和反馈。可选的必含词按大小写精确匹配，字符上限按去掉首尾空白后的 Unicode 码点计数。违反规则或输出截断时综合分为零，保留记录但不参与最佳答案选择。整轮无合格答案时沿用历史最佳，没有历史最佳则从任务目标重新探索。模型、规则和任务在循环内保持不变。历史最佳答案仅在严格提升时替换。
3. **冻结探索树**　engine.py 把实际执行的尝试转换为上游 RawTrace 和 TraceStore。回放使用官方 TraceEnv 的合法动作与 probe_batch，先访问父节点，再揭示子节点，无法访问未探索的结果。
4. **离线学习**　模型读取本轮观测、已有版本的回放得分和预算曲线，连续提出两版策略。策略限制为搜索模式、起始分支和并行宽度。均衡模式优先浅层，纵深模式优先继续已有分支，高分模式优先最近得分高的分支，未打开分支初始优先值取 70。在线与离线共用 choose。
5. **评分与更新**　每个策略在全部同任务历史树上按 0、0.25、0.5、0.75、1 五档偏好回放。首版将偏好线性映射到 1 至本树节点总数的预算。调用上游 _pareto_summary 计算归一化质量与成本曲线面积，扣除串行开销。默认惩罚系数 0.05，全零树不计入均值。回放无需调用模型。选取同池最高分策略，平分保留较早的版本。不同轮的历史池不同，趋势可能下降。

首版以文本任务和受约束的策略改写实现论文主循环。尚未接入通用工具执行、工作树修改、任意 Python 策略重写和论文的专用科学基准。模型生成的代码按文本展示。每轮最多发起 2 × 节点数 + 2 个模型请求，重试另计。每次生成最多 512 tokens，评估和策略改写每次最多 220 tokens。

## 开发与验证

后端用 Python 3.13、uv、FastAPI 和 SQLite。前端用 Vue 3、TypeScript、Vite 与 pnpm。Docker 通过多阶段构建把前端打包到同一服务中。分开开发时在两个终端依次执行以下命令，后端需设置可从宿主机访问的模型地址。若 Docker 占用 8310，请先停掉应用容器。

```bash
uv sync --frozen
uv run pytest -q
uv run ruff check src tests
uv run uvicorn --app-dir src lumine.api:app --reload --port 8310
```

```bash
cd web
corepack enable
pnpm install --frozen-lockfile
pnpm build
pnpm dev
```

API 文档位于 [/docs](http://127.0.0.1:8310/docs)。写请求需要 `X-Lumine: agent` 请求头。它用于约束浏览器请求，不承担身份认证。测试使用临时数据库和模型替身，回放运行真实的上游代码。更多约定见 [agent.md](agent.md)。
