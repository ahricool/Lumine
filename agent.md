# Lumine · 通用递归自我改进 Agent

Lumine 是支持多主机、多 Agent 的自托管浏览器应用。平台配置、迁移、运行恢复和验证见 [PLATFORM.md](PLATFORM.md)。用户给出任务、成功标准和预算，Agent 自主探索、评估、从探索历史学习，再用改进后的策略继续工作。核心参考 https://github.com/google-research/dream-rsi 和 https://www.dream-rsi.com/ 。

## 开发约定

- README.md 只保留项目标题。将长期有效的开发约定、架构决策和验证记录维护在 agent.md，AGENTS.md 是指向本文件的链接。先读现有实现，每轮选择一个有失败样例和验收条件的小改进。保持 Python 3.13 + uv + FastAPI、Vue 3 + TypeScript + Vite、Docker Compose 可运行。
- 通用核心不绑定业务领域。任务内容由用户提供。将模型调用、评估、搜索、持久化、界面分开，新增工具走显式授权的适配器。
- 先复现，再修改。运行 uv run pytest 和 uv run ruff check src tests migrations，前端在 web 下运行 pnpm build。交互优先通过 Playwright MCP 验证。记录实际结果、局限与下一步。
- 不把测试替身当作在线 Agent。没有模型时明确报告，不能伪造输出、分数或历史。凭据仅放在服务端，模型输出是数据，不执行其中的命令。

## 每轮 Agent 工作

1. 固定任务、验收标准和模型，在预算内选择分支并生成候选。子节点接收父答案和评估反馈。保留全部尝试。
2. 评估器给出分数和可执行的改进建议。历史最佳结果只在严格提升时替换。模型评分不等同于外部验证。
3. 用已完成的探索树离线比较不同搜索策略。只能沿父子顺序读取已观测结果。回放不调用模型，不产生外部副作用。
4. 现行策略参与同池比较，平分保留。把选出的策略和最佳答案传入下一轮。达到预算或收到暂停信号后停止。异常可见，可从最后一个已评估节点恢复。
5. 不混用不同任务、模型或评估版本的历史。不降低标准或删掉失败记录来制造提升。

## 配置与部署

- 首次使用执行 `cp -n .env.example .env` 和 `chmod 600 .env`，用 `openssl rand -hex 32` 生成 `POSTGRES_PASSWORD`。初始化后修改密码需同步更新数据库角色和配置。凭据、用户任务和模型输出不得写进本文件或提交到 Git。
- `LUMINE_PROVIDER=api` 使用外部 Chat Completions 服务，填写 `LUMINE_API_KEY`。服务需支持 JSON Schema 结构化输出。切换同名模型版本时更新 `LUMINE_MODEL_REVISION`，历史签名不匹配的任务仅可查看。
- `LUMINE_PROVIDER=codex` 不自动注册宿主机。控制中心所在主机也要由管理员在「主机」手动添加 Worker，再创建绑定该主机的 Agent。纳管时 SSH 用于读取公钥和部署，任务、心跳与取消经 Worker 的出站 WebSocket 传递。操作步骤见 [平台说明](PLATFORM.md#接入-worker)。
- 纳管账号和加密密码单独保存在 PostgreSQL。用 `openssl rand -hex 32` 生成独立的 `LUMINE_DEPLOY_KEY`，或沿用固定的 `SECRET_KEY`，所有副本使用相同密钥。密码不得进入主机配置、任务快照、审计、日志或浏览器回包。
- 主机和 Agent 容量在控制台配置。所有适配器调用均须先取得主机、账号池和凭据的共享名额。RSI 仅决定期望分支宽度。切换 Codex 默认模型后直接新建任务。后续调用发现模型或提供商切换时停止任务，恢复原设置后可继续。
- 应用只读挂载 `.env`。默认一个控制中心进程，支持多实例，在 http://127.0.0.1:8310 访问。写请求需 `X-Lumine: agent`，任务接口还需登录。关闭浏览器不会停止任务。
- [GitHub Actions](.github/workflows/docker-image.yml) 在 PR 上构建并验证镜像，仅在 main 推送或手动运行时发布多架构镜像。部署前暂停任务，确认目标提交已发布，在干净的 main 执行 `bash deploy.sh`。脚本快进后拉取完整提交对应的镜像，核验 OCI revision，以固定摘要检查配置、等待数据库就绪、执行迁移，成功后才替换应用。私有镜像需要先登录 GHCR。

### US 与 SG 网关

- 网络设置由 US 项目目录的 `.env` 管理。`LUMINE_BIND_IP` 和 `LUMINE_PORT` 指定宿主机地址和端口，本地默认 `127.0.0.1:8310`。`LUMINE_SG_IP` 默认留空，不操作防火墙或网关。部署机需要 Python 3。
- 生产只允许 SG 经 Tailscale 访问 US，公网入口为 [Lumine HTTPS](https://lumine.ahri.cool/)。在 US 上将 `LUMINE_BIND_IP` 设为 US 的 Tailscale IPv4，`LUMINE_PORT` 设为专用端口，`LUMINE_SG_IP` 设为 SG 的 Tailscale IPv4。遵守用户指定的访问方式，勿擅自增加限制、端口转发或公网回退。
- 现有 US 使用 systemd、nftables 和 `tailscale0`。新机首次配置时，创建 `/etc/lumine`，安装 `scripts/lumine-sg-only.service` 到 `/etc/systemd/system/`，执行 `systemctl daemon-reload` 和 `systemctl enable lumine-sg-only`。部署用户需能以 root 经 Tailscale 免交互 SSH 到已核验的 SG。SG 上需已有启用的 `/etc/nginx/sites-available/lumine.ahri.cool` 和一条指向 US IPv4 与端口的 `proxy_pass`。保留现有 Cloudflare 证书和其他站点配置。
- 首次切换到本版时先备份并移出旧的 `compose.override.yaml`，确认 main 干净。执行 `python3 scripts/network.py` 只做预检。修改网络变量后执行 `bash deploy.sh`，单独重启容器不会同步网络。脚本在迁移前检查端口、路由和 Nginx 配置。规则变化时先停止旧应用，更新 `/etc/lumine/sg-only.nft` 并加载，再发布新端口。SG 确认健康后才切换上游。已有规则时清空 SG 地址会中止部署。
- 跨主机切换期间可能短暂不可用。若新应用已启动但上游更新失败，修复后重新部署，或恢复原三项变量并重新部署。验证公网首页和 `/api/health`，确认非 SG 节点不能直连 US 发布端口。

## PostgreSQL 与 Alembic

- Docker Compose 使用 `postgres:19-alpine`，仅在内部网络开放。数据库和用户均为 `lumine`，数据卷 `pgdata` 挂载在 `/var/lib/postgresql`。用 `docker compose down` 停止服务并保留数据卷。
- 升级旧版前先暂停任务并备份 `agent` 卷，沿用原 Compose 项目名。迁移 `0001_tasks` 从只读挂载的 `/app/data/agent.db` 按原顺序导入任务。建表、导入和版本更新在同一事务中执行。导入失败时修复源数据后重试。后续启动不会重复导入。非空任务表禁止降级删除。
- 变更表结构先运行 `uv run alembic revision -m "说明"`，在 `migrations/versions/` 编写升级、降级和测试。迁移读取标准 `PGHOST`、`PGPORT`、`PGDATABASE`、`PGUSER`、`PGPASSWORD`。本地开发请连接独立数据库，首次迁移前检查 `LUMINE_DB` 指向的旧文件，默认路径为 `data/agent.db`。
- 容器启动时执行 `alembic upgrade head`。应用只检查版本并读写任务，健康检查 `/api/health` 查询任务表。Alembic 管理数据库结构，PostgreSQL 保存任务历史。
- 开发环境运行 `uv sync --frozen`、`uv run alembic upgrade head`、`uv run --env-file .env uvicorn --app-dir src lumine.api:app --reload --port 8310`。前端在 web 目录执行 `pnpm install --frozen-lockfile` 和 `pnpm dev`。测试通过 Docker 启动临时 PostgreSQL，每个测试库独立，结束后移除临时容器。

## 用户与登录

- 参照 FA 预建账号，使用邮箱登录，不开放注册。迁移 `0002_users` 创建相同邮箱和昵称的 Ahri 管理员，将旧任务归给该账号。后续迁移和启动不会重置密码。Lumine 独立保存用户、密码和会话，不连接 FA 数据库。管理员和普通用户只能查看、运行、暂停自己的任务。在「设置 → 用户与权限」按账号管理角色、启停、配额和授权。旧账号继续使用共享的默认资源，新资源默认仅管理员可用。
- 网页禁止首次设密。管理员必须先用服务端 CLI 的 set_password 初始化账号，已有密码和会话版本在迁移时保持不变。
- 运行中使用 `docker compose exec lumine .venv/bin/python -m lumine.users add_user --email <邮箱> --username <昵称> --role user` 添加用户。角色支持 `user` 和 `admin`。使用同一入口的 `set_password --email <邮箱>` 重置密码，旧会话随之失效。个人资料支持昵称、性别、头像和修改密码，邮箱和角色不可自改。
- `.env` 中用 `openssl rand -hex 32` 单独生成 `SECRET_KEY`，留空时重启需要重新登录。登录和修改密码签发的 JWT 与 HttpOnly Cookie 有效期均为 15 天，使用期间不自动续期。升级前签发的会话也从原签发时间起算，满 15 天需重新登录。Worker 令牌不受影响。与 FA 一样按来源地址限制 5 分钟内连续 5 次登录失败。仅在可信反代后启用 `TRUST_X_FORWARDED_FOR=true`，读取最后一跳提供的来源地址。
- 登录页用不可交互的 iframe 嵌入 `https://ahri.cool/` 的 Three.js 场景。表单和登录请求留在 Lumine，登录成功后卸载 iframe。场景依赖外站和浏览器 WebGL，背景加载不阻塞登录。

## 与 DREAM-RSI 的对应关系

参考[论文公式 1](https://arxiv.org/pdf/2609.14858)、[项目说明](https://www.dream-rsi.com/)及 [Google Research 实现](https://github.com/google-research/dream-rsi/tree/8ec35bd2538220517ce1bfca4282db21b8c518db)。uv 锁定上游 Apache-2.0 包。搜索循环与任务管理位于 src/lumine。

1. **探索**　execution.py 按策略分批调用模型。三个分支分别尝试直接求解、替代思路、反思改进，每条最多三层，每轮共 3 至 9 次尝试。分支首个节点可参考历史最佳答案，后续节点获得同一分支的父答案和反馈。一次可连续执行 1 至 10 轮。
2. **固定评估**　model.py 用独立的模型请求按标准给出 0 至 100 分和反馈。可选的必含词按大小写精确匹配，字符上限按去掉首尾空白后的 Unicode 码点计数。违反规则或输出截断时综合分为零，保留记录但不参与最佳答案选择。整轮无合格答案时沿用历史最佳，没有历史最佳则从任务目标重新探索。模型、规则和任务在循环内保持不变。历史最佳答案仅在严格提升时替换。
3. **冻结探索树**　engine.py 把实际执行的尝试转换为上游 RawTrace 和 TraceStore。回放使用官方 TraceEnv 的合法动作与 probe_batch，先访问父节点，再揭示子节点，无法访问未探索的结果。
4. **离线学习**　模型读取本轮观测、已有版本的回放得分和预算曲线，连续提出两版策略。策略限制为搜索模式、起始分支和并行宽度。均衡模式优先浅层，纵深模式优先继续已有分支，高分模式优先最近得分高的分支，未打开分支初始优先值取 70。在线与离线共用 choose。
5. **评分与更新**　每个策略在全部同任务历史树上按 0、0.25、0.5、0.75、1 五档偏好回放。首版将偏好线性映射到 1 至本树节点总数的预算。调用上游 _pareto_summary 计算归一化质量与成本曲线面积，扣除串行开销。默认惩罚系数 0.05，全零树不计入均值。回放无需调用模型。选取同池最高分策略，平分保留较早的版本。不同轮的历史池不同，趋势可能下降。

首版以文本任务和受约束的策略改写实现论文主循环。尚未接入通用工具执行、工作树修改、任意 Python 策略重写和论文的专用科学基准。模型生成的代码按文本展示。每轮最多发起 2 × 节点数 + 2 个模型请求，重试另计。API 模式每次生成最多 512 tokens，评估和策略改写每次最多 220 tokens。Codex 模式遵循 CLI 的输出限制。

## 验证记录

- 2026-12-19 US 的旧版覆盖文件已改为引用 `.env`，变更前后 Compose 有效配置一致。用新版配置在 US 运行只读预检，生成的 nftables 文件与线上一致，SG 的 Nginx 校验和到 US 的健康请求通过。公网 HTTPS 首页和健康接口均返回 200，US 公网及其他 Tailscale 节点直连均超时。端口冲突、旧覆盖冲突和 Nginx 失败回滚用隔离测试验证，未在生产切换端口或重启应用。

- 2026-12-19 使用真实 Codex CLI 0.179.0、独立临时配置和本地模拟响应服务，验证了修改默认模型后下一次调用使用新值，配置中的 MCP 服务和通知未启动。模型识别依赖 CLI 启动信息，升级 CLI 时需复测。未使用在线模型。

- 2026-12-19 在隔离的 PostgreSQL 19 上验证了首个 Alembic 迁移。两个并发的 `upgrade head` 只导入一次只读 SQLite 样本。损坏记录触发事务回滚，修复后可以重新导入。任务排队或暂停时写入失败会明确报错，数据库恢复后可以重试。本次使用测试数据，未迁移生产库或调用在线模型。

- 2026-12-19 通过本机回环 SSH 和模拟 CLI 并发发起 4 个请求。默认设置下同时运行的 CLI 进程峰值为 1，配置为 2 后峰值为 2。测试还覆盖了排队取消、执行中取消和连接失败后的名额释放，未调用在线模型。

- 2026-12-19 两轮审查修正了设密重试直接登录、旧标签页退出其他账号、浏览器未保存 Cookie 时缺少提示的问题。PostgreSQL 19 测试覆盖从 `0001_tasks` 升级、账号隔离和并发首次设密。62 项测试、Ruff、前端构建和本地 Docker 冒烟测试通过，容器重新登录后可通过 API 读取旧任务。Playwright 验证了桌面与手机的真实场景、设密冲突恢复、模拟会话未保存、登录、个人资料与退出。未升级生产数据库或调用模型。

- 2026-12-19 [PR #7](https://github.com/ahricool/Lumine/pull/7) 和 [PR #8](https://github.com/ahricool/Lumine/pull/8) 已合入，US 部署对应 [Actions 发布记录](https://github.com/ahricool/Lumine/actions/runs/50476027713) 的 `15edec0`。已核对镜像摘要与提交，旧网络覆盖文件已移出，Alembic 已升级到 `0002_users`。公网登录页、会话状态和健康接口返回 200，匿名任务请求返回 401。此版本仍使用旧图标。
- 2026-12-19 登录页、导航栏和空任务页使用 FA 的 `flower.svg`，标签页使用留白更少的 `favicon.svg`。用 Playwright 在本地构建产物上模拟登录状态和空任务列表，确认 1366 和 390 像素宽度下三处图标及独立 favicon 均可加载和解码。上线后复核公网 HTML 对新 favicon 的引用。

- 2026-12-19 主题沿用 FA 浅色模式的品牌粉 `rgb(186, 33, 84)`，在 `web/src/style.css` 的 `--brand-rgb` 统一设置。Playwright 在本地构建上使用模拟账号与任务，验证登录页和个人资料的焦点、导航、主按钮、探索树最佳路径及评分曲线。1366 和 390 像素宽度下控制台的强调色与 FA 一致，成功和零分标记保留原色。未调用模型或变更线上数据。

- 2026-12-19 全局字体改用与 cool 的 LXWG 选项相同的 [LXGW WenKai Mono Regular v1.530](https://github.com/lxgw/LxgwWenKai/releases/tag/v1.530)。沿用 cool 的 WOFF2 分片方案，登录用字放入基础分片，其余界面用字和高频汉字集中在常用分片。Vite 为文件名添加内容哈希，浏览器按 `unicode-range` 加载。保留 [OFL 许可](web/public/fonts/lxgw-wenkai-mono-OFL.txt)。普通构建使用已提交的分片。需更新时，在仓库根目录运行 `uv run web/scripts/build_webfonts.py /path/to/LXGWWenKaiMono-Regular.ttf /path/to/unicode.json`，第二个文件来自 `@fontsource/noto-sans-sc@5.3.0`。
- 72 项测试、Ruff、前端和 Docker 构建通过。镜像含许可与 90 个分片，构建产物保留原字体的 46,946 个码点及 24 条变体映射。Playwright 在 1366 和 390 像素宽度下模拟账号与任务，登录页字体为 111,116 字节，示例控制台为 266,200 字节，输入 U+30EDE 后仅追加一个分片。阻断字体请求后可用系统字体进入密码步骤。实际流量随内容和缓存变化。

## 2026-12-19 US 部署与资源采样

以下记录来自引入控制中心之前的单进程版本。四次部署均核对了镜像摘要和提交。当前部署步骤见[配置与部署](#配置与部署)。

| 提交与发布记录 | 当时的验证结果 |
| --- | --- |
| [`d75fc55`](https://github.com/ahricool/Lumine/actions/runs/50461735479) | PostgreSQL 19.0 与应用健康，迁移版本为 `0001_tasks`。首次真实 Codex 调用失败，原因未确定。宿主机复核和容器经 SSH 重试成功，CLI 0.179.0 的文本与结构化输出分别耗时约 39 秒和 17 秒。未创建生产任务或运行完整探索轮次。 |
| [`15edec0`](https://github.com/ahricool/Lumine/actions/runs/50476027713) | 升级到 `0002_users` 前备份了数据库、配置和防火墙规则。容器替换期间公网短暂返回 503，随后恢复。US 公网直连和非 SG 节点经 Tailscale 直连均超时。 |
| [`fc8398f`](https://github.com/ahricool/Lumine/actions/runs/50477222764) | 公网脚本内嵌的花朵与独立 favicon 均匹配合入文件。Playwright 确认登录页图标、标签页 SVG 和 ahri.cool 场景加载成功。 |
| [`3fbc159`](https://github.com/ahricool/Lumine/actions/runs/50486816842) | US 日志确认公网探测经 SG 的 Tailscale 地址进入。Playwright 在公网登录页确认品牌粉色和 111,116 字节的基础字体，请求任务用字后又加载了 155,084 字节的常用分片。未用生产账号登录。 |

当时 SG 的 Nginx 将 HTTP 重定向到 HTTPS，经 `tailscale0` 直连 US，无公网回退。已停用旧的 `lumine-us-tunnel.service`。重载访问规则后验证了来源限制和开机启用状态，未重启整机。

**单并发采样**（`d75fc55`）　US 主机有 2 vCPU、952 MiB 内存和 2 GiB Swap。部署前可用内存约 541 MiB，部署后空闲 15 秒内平均约 467 MiB，Swap 用量从 217 MiB 增至 347 MiB。应用和数据库容器的工作集均值分别约 19 MiB 和 16 MiB，随后测得两者已换出的内存分别约 74 MiB 和 21 MiB。

单个 Codex 进程的 RSS 采样峰值约 136 MiB。调用期间磁盘等待明显，未观察到 OOM 或容器重启。该次采样仅覆盖旧版单并发调用。提高并发前，需在目标版本和实际负载下复测可用内存、换页和磁盘等待。

## 2026-12-20 控制中心

- 以 main 的 `3fbc159` 为开发基线，保留既有 Docker、用户、FA 品牌粉、花朵、霞鹜文楷和 DREAM-RSI。沿用 12 月 19 日已验证的 US 仅允许 SG 经 Tailscale 转发的架构。旧部署记录中的公网直连与网页首次设密流程已停用。未连接或变更生产服务器。
- 先在原版用五项回归测试复现串行执行、启动误暂停、重复执行、物理主机混入模型签名及用户排队不公平。平台运行状态统一通过数据库查询。禁止根据进程内 jobs 或历史 JSON 决定执行权。新增执行路径必须在有效租约下登记调用并提交检查点，未知结果不得自动重放。
- 新主机优先安装出站 WebSocket Worker。服务端只保存凭据引用，运行身份、资源选择和任务上下文分离。任何扩展均不得把模型输出解释为命令。原 SSH 与 API 路径继续可用。
- 在隔离 PostgreSQL 19、双 SSH 服务、双控制中心和双 Worker 上验证。测试 CLI 和 HTTP 模型服务是替身，另用本机已登录的真实 Codex 做了一次独立文本验证。测试不证明跨物理主机网络、生产 WSS 反代或真实外部 API 兼容性。详见平台说明。

## PR #12 可靠性复查

- 基线 `d292266`。先复现旧版 Codex 身份丢失、实际调用越限、未知结果绕过、Worker 断线与浏览器断线历史缺口。数据库升级到 `0004_reliability`。服务端兼容读取有可靠身份的旧检查点，不能恢复时保留查看入口。
- 调度按账号公平选择，入队、领取与恢复需要检查授权。遵守 Run 行先于任务行的加锁顺序。Worker 的请求、开始及终态回执必须绑定同一连接、请求、调用、Run 和执行版本。跨进程通知仅用于唤醒，数据库行和事件游标决定状态。
- 发送成功与检查点提交是两个持久化边界。外部结果未知时，停止自动重放，保留仍可能在运行的调用名额。取消 Run 不会清除这项事实。人工确认锁定原 Run 和完整调用 ID 集合，执行后写入审计。
- 操作手册见 [PLATFORM.md](PLATFORM.md)，复查、隔离验证与压力测试见 [RELIABILITY.md](RELIABILITY.md)。最新代码未在生产系统运行。PR 上运行后端、迁移、浏览器、镜像与 Compose 检查，只有 main 满足发布条件后才发布镜像。

## 2026-12-20 PR #12 交付边界复查

- 基线 `474272c`，先复现七项故障。迁移 `0005_delivery` 补齐旧版中断核对记录，修正并发乱序回执归属。降至 0004 会保留数据修复。Direct 最终检查点已提交且没有未知调用时，原 Run 完成并保留产物。
- 损坏的 HTTP 成功响应进入待核对，RSI 停止同批分支。按 SSH 公钥内容和用户名计量同一账号。获取本地名额前保持预约，确认未交给适配器时撤销调用计数。确认外部终止前不得回收已发出的未知调用。
- 本地 129 项 pytest、Ruff、前端构建、镜像构建和独立 Compose 升级重启通过。桌面与移动端 Playwright 断线恢复分别核对 27 和 7 次运行。详见 [验证报告](RELIABILITY.md)。仅在隔离环境使用模拟供应商，未验证真实模型或生产网络。

## 后续方向

先稳定可观测的通用任务循环，再扩展策略表达能力、可插拔的确定性评估器和隔离工具执行。持续限制调用预算、文件权限与网络边界。

## 2026-12-21 Worker 纳管

- 基线 `8a0b4d3` 拒绝纳管凭据且自动创建默认 SSH 执行机。迁移至 `0006_workers` 后，首次添加由 APScheduler 领取部署任务。更新需管理员确认目标提交。仅比较版本、重启后端或回连都不会触发更新。
- 两轮复查分别覆盖部署凭据与进程替换，以及跨实例领取、超时、旧令牌和旧版默认资源。保持按提交隔离的运行目录，先安装依赖，再核对进程锁、PID 和路径。只有目标 Worker 首次有效心跳才确认部署。
- 本地 135 项 pytest、Ruff、前端构建、1366 和 390 像素 Playwright、Docker 构建与独立 Compose 迁移重启检查通过。临时 Git 仓库与回环 SSH 验证了首次部署、版本提示、手动升级和 WebSocket 任务。使用已有 uv、Python 和离线依赖、模拟 CLI。新机器下载安装、真实模型和生产 WSS 网关仍需实机验证。

## 2026-12-22 头像菜单与主题

- 基线 `871cd78` 在系统深色时仍显示浅色，点击头像直接进入个人资料。现在从右上角头像菜单进入个人资料或切换主题。参考 FA，默认跟随系统，也可固定浅色或深色。偏好按浏览器站点存放在 `lumine.theme`，本地存储不可用时仍可在当前页面切换。
- `web/index.html` 在加载样式前恢复主题并监听系统变化。显式选择优先于系统。新增界面沿用 `web/src/style.css` 的颜色变量，登录背景的亮度只作用于场景层。
- 两轮复查覆盖菜单焦点与偏好恢复、浅深色对比度与图表可读性。修复焦点移出按钮后 Esc 无效、浅色标签和探索树分支对比不足、回放刻度折行。135 项 pytest、Ruff 和前端构建通过。使用本机 Chrome 和 Playwright 在 1366 与 390 像素下验证切换、刷新、资料弹窗、任务工作台和退出登录。隔离测试使用模拟模型，另核对真实登录页背景。未部署或验证 Safari、Firefox。
