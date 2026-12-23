# Lumine 控制中心

## 使用方式

管理员配置资源，普通用户使用授权范围内的资源。登录后在「主机」接入设备，在「工作台」添加目录并选择这台机器已安装的 Agent。「设置」管理默认分配策略、全局及账号并发、项目和工作空间。「新建任务」可仅保存或创建并运行。普通文本任务执行一次，RSI 任务可指定轮数、节点数、必含词与长度上限。任务详情提供执行记录、模型回执、实时事件、交付文本和控制操作。

主机容量、账号配额、系统容量均按 **Run** 计数。同一主机上的 CLI 共用主机容量。一个 RSI Run 仍可并行请求最多三个分支。两台主机容量为 2 和 1 时，全局及管理员配额都至少设为 3，才可同时运行三个 Run。停止接单或维护适合排空主机。停用或归档 Worker 主机会断开连接，先等执行结束可避免待确认任务。

## 项目会话工作台

### 登记目录与选择 Agent

1. 控制中心使用现有的 `0007_sessions`，无需新增迁移。依照[接入 Worker](#接入-worker)手动更新执行机到 Worker 2.3.0，在「主机」确认已探测到的 Codex、Antigravity（agy）或 Claude Code 版本。只需安装要使用的 CLI。旧版项目 Worker 仅支持 Codex。外部 HTTP 和 SSH 适配器仍只接收文本任务。
2. 管理员在「工作台」点「添加目录」，选择主机，填写执行机上已有的目录，勾选一个或多个 Agent。支持绝对路径。Worker 2.2.0 起还支持 `~`、`.`、`..` 和相对路径。`~/code`、`./code` 和 `code` 都指向 Worker 运行账号主目录下的 `code`，`../shared` 指向主目录上一级的 `shared`。路径各级必须存在，不能经过符号链接或受保护配置目录，最终目录不能是文件系统根目录。Worker 校验授权范围和读写权限后返回规范绝对路径、设备号和 inode。同一主机上的同一目录只能登记一次。校验失败或超时不会转交其他机器。目录被替换后先恢复原目录再点「校验」，或将新项目登记在其他路径。
3. 目录继承主机访问范围。升级后，能使用该主机的账号即可使用已绑定的自动发现 Agent 读写目录，包括以前设为私有或只读的目录。上线前核对主机用户及现有目录，按需归档。普通会话的新消息默认可写，已冻结的只读请求和 RSI 保持原执行边界。会话内容按账号隔离，项目文件由使用同一路径的账号共享。归档保留历史和主机文件。
4. 可在执行机将 `LUMINE_PROJECT_ROOTS` 配置成以冒号分隔的可信绝对路径。推荐使用专用低权限账号并设置项目根目录。变量留空时，平台管理员可逐个登记该账号可访问且通过路径校验的目录。未登记的目录不会出现在工作台。首次设置或调整根目录后重启 Worker。在既定范围内随时通过网页增添项目，无需重启。避免登记整个家目录、临时目录、含凭据的目录或相互嵌套的写入范围。登记前检查源码和测试数据，文件内容可能发送给所选模型。
5. 「设置」中的项目、逻辑工作空间继续管理归属和调度偏好。旧 Agent 的临时目录和 `LUMINE_WORKER_DIRS` 只用于普通文本任务。历史配置保留原访问范围及运行记录。移除绑定或卸载 CLI 后可查看旧会话，无法继续执行，不会自动切换到其他 CLI。

### 从对话到 RSI

- 在「工作台」按主机、Agent 和目录名筛选。选择目录，点「新建会话」，确认 Agent。顶部显示固定执行目标。筛选列表不改变已打开的目标。切换主机、Agent、项目时另建会话。不同主机允许登记相同路径，同一目录在列表中只显示一次。
- 发送“阅读当前项目的 README，总结启动步骤”。展开工具记录查看文件读取情况。Enter 发送，Shift+Enter 换行。任务运行时可以停止。关闭页面后任务继续，重新登录同一账号，从会话列表或 `#sessions/<编号>` 恢复。草稿和阅读位置保存在本次打开的页面内，折叠偏好按账号保存在浏览器。手机从「目录」「会话」抽屉切换。
- 每条普通提问创建独立 Direct 任务。上一条执行中、暂停或待核对时不能再提交普通提问。可以保留草稿，先继续或取消暂停中的提问。失败后可重试最新一条，重试保留原消息与冻结输入。结果未知时先在任务详情核对原 Run、调用、实际进程和文件，再决定确认重试或放弃。工具和文件记录按运行编号和执行版本保留，人工确认重试后仍可查看先前的变更。停止不会回滚已写入的文件。未核对的写入会阻塞该目录其他写会话。
- 会话采用平台上下文。每次创建临时线程或独立 CLI 进程以隔离工具，按最近 50 条已完成消息、合计 48,000 个字符组织历史，必要时截取最新长消息的尾部。数据库保留完整消息。该方式不依赖某台设备上的原生 CLI 会话，未导入 CLI 历史。
- 点「启动 RSI」，勾选用户消息或已完成的回复，编辑目标、验收标准、预算和轮数。涉及文件时先通过对话读取并核实依据，再选入快照。提交时冻结所选内容，后续聊天独立进行。关联 RSI 在相同主机和 Agent 上校验目录身份，各分支仅使用冻结文本，不读取变化中的工作树，也不写文件或执行测试。任务卡片支持暂停、继续、取消和查看探索树，完成后同一卡片展示最终结果，可继续追问。分数由模型评估。实际测试与文件操作以工具记录为准。
- 工作台「独立 RSI」和「新建任务」仍提供原有文本流程。「任务中心」按类型查找独立及关联任务，分别显示指定和已分配资源。离线时仍可查看已有会话。已排队的项目任务只等待原目标可用。

### Worker 执行边界

Codex 项目对话使用 `codex app-server --stdio`。验证版本为 Codex CLI 0.180.0，依赖实验性 `isolatedDynamicTools`，升级 CLI 后先复测。Worker 校验返回的真实 cwd 与工具隔离标志。所有 CLI 共用 Worker 的结构化项目工具。可列目录、读取 UTF-8 文件、在已有目录下新建或替换文件、唯一文本替换、运行固定测试。每次按目录文件描述符核对相对路径，禁止访问符号链接、硬链接、非普通文件、`.git`、`.env*` 等受保护目标。单文件最多 2 MiB，单次传给模型的工具输出最多 48,000 个字符。整份替换现有文件前，当前调用必须先完整读取并确认文件版本未变化。读取结果被截断时，使用唯一文本替换保留未显示的部分。内容过滤无法识别所有业务密钥。

agy 和 Claude Code 在独立临时目录通过 stream-json 通信。agy 禁用原生命令、文件和 MCP 操作，Claude Code 使用受限模式和空工具集。Worker 核对初始化回执，解析带本次随机标识的结构化工具请求并校验参数。一次平台调用最多进行 32 轮交互，CLI 内部的模型请求和计费次数可能更多。关联 RSI 使用文本快照，不开放项目工具。

测试在项目文件的临时只读快照中以 `python -I -B -m unittest discover` 运行，禁网，超时 60 秒。排除虚拟环境、node_modules、缓存、链接和受保护文件，最多 10,000 个文件、64 MiB。依赖 macOS sandbox-exec 或支持用户命名空间的 Linux bubblewrap。隔离不可用时工具报告失败，不执行未隔离的测试。当前不运行任意命令，不为项目安装依赖。项目写入通过 PostgreSQL 和 Worker 目录文件锁互斥，仍需避免本地编辑器与其他进程同时修改项目。

## 容量配置

| 范围 | 控制项与生效时机 |
| --- | --- |
| 全局和账号 | 「设置」中的系统 Run 容量和「用户与权限」中的账号配额。账号配额为 0 时暂停新分配 |
| 主机 | 所有 CLI 共用最大并发 Run。历史自定义 Agent 仍受原有上限约束 |
| 实际请求 | Host 的调用容量在 Direct、候选、评估和两次策略改写之前检查。等待计入 Run 时间，允许暂停与取消 |
| 主机之间 | 每个 Host 独立计数。即使共用 API 密钥、SSH 账号或 Codex 登录，两台调用并发均为 2 的主机也可合计发起 4 个并行请求。服务商可能另有限流 |
| 单次预算 | Agent 与任务的时限和调用次数取较小值。RSI 策略宽度控制待执行分支数，仍受实际调用名额约束 |

希望 5 个 Run 排队使用 1 个 Codex 名额时，把系统、用户、主机 的 Run 上限调到至少 5，实际调用上限保留 1。Worker 容量在控制台设置。

未配置调用上限的额外 Codex 主机按其 Run 容量初始化计算，HTTP 按 Run 容量的 3 倍计算。减少容量不终止现有调用，超额期间暂停新调用。切换凭据或主机身份前先排空并核对未知调用。在途和结果未知分别计数，仍可能执行的未知调用继续占用名额。

升级后原账号池名称和并发值自动失效。旧版客户端提交这两个字段时服务端会忽略，重新保存主机后配置中不再包含这两个字段。历史记录保留。多实例部署需更新所有控制中心，旧实例仍执行旧规则。

### 账号和访问

- 使用服务端 `python -m lumine.users add_user --email <邮箱> --username <昵称> --role user` 创建用户，使用下方 set_password 流程初始化。网页不接受仅凭邮箱设密。角色或启停变化会使已有会话失效。
- 管理员打开「设置 → 用户与权限」，选择账号，设置角色、状态和配额，管理主机访问。资源编辑中可选管理员专用、指定用户、共享。新增资源默认管理员专用，原有资源保留配置，共享的默认资源可按需收紧。可查看授权审计、Run 占用和累计调用。
- 任务内容、事件、运行记录和交付按所有者限制，管理员也不能跨账号读取。撤权或停用阻止新分配，队列保留并标示等待原因。已领取的 Run 继续到本次结束，重新领取时再检查权限。紧急停机前考虑正在执行的外部调用。

## 升级与回退

1. 先停止新提交，暂停在运行的旧任务并核对检查点，备份 PostgreSQL、旧数据卷和配置。不要让旧版进程与新调度器同时写入。保留原 Compose 项目名、数据库卷、数据库密码和会话密钥。
2. 在隔离库验证后，按 [部署约定](agent.md) 执行版本发布。数据库入口为 `uv run alembic upgrade head`。全新环境先设置独立的 `POSTGRES_PASSWORD` 和 `SECRET_KEY`。容器内使用只读挂载，文件需允许 UID/GID 10001 读取。多个控制中心使用同一个数据库、同一套模型及资源配置和相同的会话密钥。
3. `0003_platform` 保留 users、tasks 和旧 JSON 历史。旧版运行中与排队中的任务缺少可验证租约，标为中断后由用户确认。旧数据没有创建时间，迁移时填入升级时间。既有密码不重置。预建未设密账号由管理员在服务端初始化。

```sh
docker compose run --rm --no-deps lumine .venv/bin/python -m lumine.users set_password --email '<管理员邮箱>'
```

4. Codex 执行机需要手动添加，包括宿主机自身。升级时旧默认 SSH 资源归档，历史保留。旧的默认 SSH 任务请查看历史并使用已授权的 Worker 新建任务。显式配置的额外 SSH、API 与自行部署的 Worker 可继续使用。配置 API 密钥后仍可创建共享的默认 HTTP 主机与 Agent。只用额外资源的 API 部署可设置 `LUMINE_ALLOW_UNCONFIGURED_DEFAULT=true` 跳过默认模型预检。
5. 从 `0002_users`、`0003_platform`、`0004_reliability`、`0005_delivery` 或 `0006_workers` 均按顺序迁至 `0007_sessions`。升级前停止接单并排空已有执行，停掉旧版应用和 Worker 后备份，先在备份副本上演练。禁止新旧写进程混跑。迁移增加账号状态、审计详情、排队和调用索引、分配执行者、Worker 协议以及调用状态。旧使用量和运行快照保留，可能未完成的调用进入核对流程。历史探索树首次保存后进入 rsi_history，不要求离线重写全部任务。
6. 旧 Codex 检查点只有在签名匹配、原模型名与提供商可核验时才补全 actual_model。默认模型标签不构成身份。真实模型、提供商或评估版本不一致时停止复用。保留旧任务并按错误原因恢复原配置，无法核验时新建任务。
7. 核对健康接口、匿名访问限制、历史任务、Worker 心跳和测试任务。0007 有已登记目录时禁止降级删除。0006 有纳管记录时禁止降级删除。0005 是数据修复，回到 0004 时保留已修复记录。存在调用等数据时禁止继续破坏性降级。需要回滚时停写，保留新库备份，再恢复升级前的数据库与对应旧镜像。原 US、SG、Tailscale、证书、监听地址、端口和防火墙逻辑保持不变。

### 0005 升级后的人工核对

- 对没有 Run 的旧版中断任务，以及已取消但仍有剩余轮次或调用记录的旧任务，迁移补建已结束的 Run 和一条 `legacy` 待核对记录。它代表缺失的交付证据，无法还原真实调用数、时间、主机或费用。先查原服务记录，再决定是否允许重发。已取消的空白任务无需核对。
- 0003 并发请求可能乱序返回。迁移优先核对没有结束时间的记录。若它们不足以解释未完成数，保留同次执行的所有不确定旧记录供人工判断。已经完成的人工核对和新版回执会保留。
- Direct 最终结果和调用检查点均已提交时，后到的暂停、取消、超时或租约失效不会触发重发。升级会为符合条件的最后一次执行补齐产物。主动选择再次运行仍会产生新请求。

## 接入 Worker

### 控制中心纳管

1. 使用包含完整 Git 提交号的后端镜像。Actions 发布镜像已写入 `LUMINE_REVISION`。本地从源码启动时读取 Git HEAD，自建镜像需传 `--build-arg LUMINE_REVISION=$(git rev-parse HEAD)`。提交需已推送至 Lumine 仓库。首次配置时单独生成并备份 `LUMINE_DEPLOY_KEY`，未设置时使用固定的 `SECRET_KEY`，至少 32 字节。密钥保存在服务端环境，丢失或更换时需重新录入密码。
2. 每台执行机需有可供控制中心连接的 SSH、Git 和 curl，且能访问 GitHub、uv 与包源。预先在执行账号下安装并登录需要的 CLI。控制中心所在的宿主机也需手动添加，SSH 地址填写容器能访问的地址，如 Docker Desktop 的 `host.docker.internal`。远程请用 HTTPS 打开管理页面。
3. 管理员选择「主机 → 新增主机 → Worker → 纳管」，填写地址、端口、账号（默认 root）和密码。读取指纹并与设备 SSH 公钥核对。回连地址填执行机可达的 `wss://域名[:端口]`，仅回环测试可使用 `ws://127.0.0.1:8310`。系统自动附加 Worker 路径。确认 CLI 路径后选择「保存并部署」。
4. PostgreSQL 的 `worker_deployments` 保存账号、加密密码、公钥和部署状态。APScheduler 每两秒领取队列中的请求。SSH 校验公钥后，在 `~/svr/Lumine-worker-<引用>` 独立克隆或拉取指定提交，不改控制中心目录。脚本按需安装 uv、Python 3.13 和 websockets，按提交隔离运行文件。仅替换此目录的受管进程。令牌通过标准输入传递，首次有效心跳后才记录成功。详情见该目录的 `.worker.log`。
5. 等待心跳，确认 CLI 版本，再到「工作台」添加目录并选择 Agent。任务和取消均经 WebSocket。主机页可更新密码，留空沿用原值。修改部署参数后手动重新部署。设备或执行账号变更时新增主机。禁用或归档会断开连接，仍需在设备上停止不再使用的进程。机器重启后可从控制台重新部署。
6. 版本按后端提交和 Worker 版本比较。后端升级只在总览和主机页提示。停止接单、等运行结束并核对未知调用后，管理员点击「更新 Worker」并确认。目标提交已变、部署失败或心跳超时，核对原因后再手动重试。兼容的旧 Worker 仍可继续工作。部署期间不分配新任务。

### 自行部署

每台 Linux 或 macOS 执行机使用自己的 CLI 登录和独立令牌。推荐使用专用低权限系统账号。控制中心的 Web 表单只填配置引用，不填密钥。修改服务端环境后重启所有应用实例。

1. 生成独立的随机值 `openssl rand -hex 32`，在控制中心 `.env` 中设置 `LUMINE_RESOURCE_EAST_TOKEN`，至少 32 个字符。安全地将同一个值交给对应设备。其他设备换用新引用和新令牌。
2. 在「主机 → 新增主机」选择 Worker，引用填 `EAST`，保存并记下主机 ID。每台主机一个连接，Worker 从执行机主动发起连接。无需向控制中心开放执行机的入站端口。
3. 安装 uv、Python 3.11 或更高版本及已登录的目标 CLI。将同一版本的 `src/lumine/worker.py`、`probe.py`、`codex_host.py`、`project_codex.py`、`cli_turn.py` 和 `project_tools.py` 放在同一目录。也可以使用项目 checkout。通过本机服务管理器的受保护环境文件设置以下变量。不要提交环境文件。

```dotenv
LUMINE_WORKER_URL=wss://lumine.ahri.cool/api/worker/<主机ID>
LUMINE_WORKER_TOKEN=<该主机的独立令牌>
# 可选，指定目标 CLI 的实际路径
# LLM_CLI_CODEX_PATH=~/.local/bin/codex
# LLM_CLI_AGY_PATH=~/.local/bin/agy
# LLM_CLI_CLAUDE_PATH=~/.local/bin/claude
# 可选，冒号分隔，填已有且当前用户可写的绝对目录
LUMINE_WORKER_DIRS=/srv/lumine/tmp
# 可选，限定允许网页管理员登记项目的范围
LUMINE_PROJECT_ROOTS=/srv/projects:/srv/examples
```

4. 在脚本目录执行 `uv run --env-file /path/to/worker.env worker.py`。可将同一命令交给 systemd 或 launchd 托管，设置异常退出后重启。Worker 自行重连，令牌放在 Authorization 请求头中。仅本机回环测试使用 ws。主机页面的连接测试会主动请求一次资源采集。CLI 版本检查不消耗模型预算，登录是否有效需通过实际任务确认。

Worker 从服务进程的 PATH 和 `~/.local/bin` 探测 CLI。服务环境可能与交互终端不同。可用上面的路径变量指定可执行文件。Claude Code 使用 `--restricted`，请确认服务账号在该模式下能够认证，不能仅依赖交互式设置。凭据保存在执行机。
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

### Worker 服务与版本升级

本版要求控制协议 2。Worker 2.0 仍可执行文本任务。工作台需要 Worker 2.1 及以上 2.x 版本，并且心跳声明 projects 能力。先对主机开启维护或停止接单，等 Run 和调用排空后替换上述六个 Python 文件，再启动新版服务。确认主机页显示版本、协议、心跳、延迟和 CLI，再执行隔离文本任务，最后恢复接单。同一主机新连接替换旧连接，旧会话回执失效。网络故障自动随机退避重连，退避基数从 1 秒增加至 40 秒。不要同时运行两份相同主机身份的服务。

Linux 模板为 [lumine-worker.service](scripts/lumine-worker.service)。示例用户为 lumine，六个脚本位于 /opt/lumine，环境文件为 /etc/lumine/worker.env，权限 0600 并归服务用户。核对 uv 与 CLI 的实际绝对路径后在目标执行机安装。

```sh
sudo install -m 0644 scripts/lumine-worker.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now lumine-worker.service
sudo systemctl status lumine-worker.service
```

macOS 使用已登录所选 CLI 的用户执行。将 [launchd 模板](scripts/cool.ahri.lumine.worker.plist) 中的 /Users/lumine 换成实际家目录，按需替换 /opt/homebrew/bin/uv。脚本放在 ~/lumine，环境文件放在 ~/.config/lumine/worker.env 并设为 0600。LaunchAgent 随用户登录启动。

```sh
mkdir -p ~/Library/LaunchAgents
file="$HOME/Library/LaunchAgents/cool.ahri.lumine.worker.plist"
cp scripts/cool.ahri.lumine.worker.plist "$file"
plutil -lint "$file"
launchctl bootstrap "gui/$(id -u)" "$file"
launchctl print "gui/$(id -u)/cool.ahri.lumine.worker"
```

## 其他 Runtime

- SSH 主机在页面填写地址、端口和引用。配置 `LUMINE_RESOURCE_BUILD_USERNAME`、`LUMINE_RESOURCE_BUILD_HOST_KEY` 和 `LUMINE_RESOURCE_BUILD_PRIVATE_KEY` 或 `LUMINE_RESOURCE_BUILD_PASSWORD`。使用经可信渠道核实的完整公钥。私钥用单引号包裹的多行 OpenSSH 格式。可设置 `LUMINE_RESOURCE_BUILD_CODEX_PATH`。
- HTTP 主机是外部服务的逻辑资源，引用 `CLOUD` 对应 `LUMINE_RESOURCE_CLOUD_BASE_URL`、`LUMINE_RESOURCE_CLOUD_MODEL`、`LUMINE_RESOURCE_CLOUD_API_KEY`。地址包括服务的 API 根路径，不含查询参数或凭据。探测使用 GET /models。404 或 405 表示无目录，显示待实际调用确认。RSI 需要支持 JSON Schema。只展示返回的 total_tokens 和明确以美元报告的 cost_usd，未返回则显示空值。
- Worker 自动发现 CLI，使用执行账号的默认模型。平台保留旧 Agent 记录供既有任务和会话使用。新增执行入口无需填写角色、模型版本或系统提示词。
- 独立任务保持纯文本模式。项目操作通过工作台中已绑定的目录执行。项目与工作空间提供逻辑归属与主机偏好。普通文本任务每次调用使用独立临时目录，Worker 只允许本机配置的临时根目录。无持久共享文件、外部命令、Git 修改或实时向正在推理的模型插话功能。等待确认表示上次执行结果不确定。

## 执行与恢复

| 模块 | 职责 |
| --- | --- |
| resources、inventory、transport | 主机及 Agent 配置、授权过滤、SSH 公钥校验、并行健康检查和系统采集 |
| provision、scripts/worker.sh、scripts/launch_worker.py | 部署队列、凭据、版本提示和执行机进程替换 |
| bridge、worker | 认证长连接、短期 PostgreSQL 请求转交、心跳、断线及取消处理 |
| runtime、model | 模型配置、适配器生命周期、实际模型校验、用量、生成及评估提示 |
| scheduler、runner、execution | 分配与租约、进程生命周期、调用预算及单次执行 |
| engine | 未改动的 DREAM-RSI 探索树、回放和策略比较 |
| store、console、api | 数据库读写、用户范围、审计、分页、实时事件和中文 Web 控制台 |

- tasks 保存目标和 RSI 检查点。task_runs 独立保存运行状态、截止时间、执行者、租约期限和递增版本。run_allocations 保留逐次分配的配置快照。run_events、artifacts、usage_records、audit_logs 分别记录事件、交付、用量和管理操作。主机连接与模型配置保存在 hosts 与 agents 的配置中，连接配置只保存服务端引用。旧调用记录中的凭据摘要保留在服务端，新调用不再写入。
- 领取时短暂持有事务级 advisory lock，配合行锁、SKIP LOCKED 与每任务唯一未结束 Run 索引。先选最久未分配的用户，再按用户内优先级降序、入队顺序分配。已有执行不会被抢占。按权限、健康、接单状态、容量、运行环境、模型、标签、目录与历史签名过滤。最低负载按主机和 Agent 的占用比例排序，轮询使用数据库游标，工作区优先使用上次主机。没有候选时保留队列并记录原因。
- 领取后释放调度事务，再开始模型调用。执行租约 15 秒，运行时约每 0.6 秒检查控制指令并续租。所有进度写入先锁定 Run，核验 worker、epoch、未过期时间和合法状态。线上请求先登记调用，结果与检查点提交后才扣减未完成数。初次分配和故障再分配共享原时间与调用上限。手动继续、确认、重试会创建新 Run，预算重新计量。
- 正常路径为待运行 → 排队 → 已分配 → 启动 → 运行 → 完成。暂停和取消分别经过暂停中和取消中，排队时可直接停止。失败和超时可主动重试。租约过期且没有未保存的调用时从安全检查点重新排队。未确认结果的调用进入等待确认。可能已产生费用，务必核对后再确认。数据库只保证有效执行权唯一，不能保证外部模型只计费一次。
- Worker 每约 7 秒报告心跳，20 秒没有更新时停止向该主机调度。SSH 与 API 默认每 30 秒探测一次。每台设备的请求单独处理。控制中心实例可不同于持有 WebSocket 的实例。worker_requests 暂存未发出的提示和待取回的结果，发送后清除提示，完成或断开后删除请求。已发送请求不会在重新连接后重发。数据库及备份应按用户数据保护。
- 浏览器使用 SSE 和 Last-Event-ID 续传。事件按用户串行分配 ID，历史按游标分页。界面定时刷新资源概况，执行记录根据事件更新。任务不依赖浏览器页面常驻。工作台用 after 和 before 补齐跨页差量，并重新读取断线前最后一个 Run 的终态。历史选择与整任务时间线可分别查看。
- 实际模型名称或提供商变化时丢弃不兼容结果。物理地址独立于任务、模型版本、角色提示、工作区和评分版本。旧签名只能在可核验的原配置下恢复。新任务指定的主机和 Agent 是硬约束，需要自动换机时选择自动分配。

### 故障处置和存储

1. 在工作台选中原 Run，核对调用编号、执行版本、主机、模型、执行时间及服务商账单。等待 SSH 本地并发名额的请求保留预约状态，发送前取消不计调用。HTTP 成功状态码伴随损坏或缺失的结果时同样需要人工核对。RSI 会停止同批其余分支，已发出且无法确认终止的请求各自保留核对记录。调用已发送后若连接丢失、网关超时、进程崩溃或回执未提交检查点，暂停、取消、超时都不会消除核对要求。
2. 对仍可能执行的请求，先在执行机或服务商确认已终止。若已收到回执但保存失败，可能已经产生费用。数据库只保证同一 Run 的有效执行权唯一。确认后重试可能再次计费。无法确认时保留未知状态，勿直接修改数据库释放名额。
3. 在工作台选择「核对后重试」或「核对后放弃」。系统校验原 Run 和全部待核对调用的 ID，仅允许消费一次。放弃会永久禁止该任务再执行，保留原调用和审计。旧页面遇到冲突应重新读取状态。仅明确失败、未发送或已确认取消的请求允许普通重试或继续。
4. 连接池每实例默认最多 12 条，`LUMINE_DB_POOL_SIZE` 最小按 2 处理。每实例另预留一个 LISTEN 连接和数据库管理余量。通知只触发重新读取，断开时有低频轮询兜底。调度每批最多锁定 32 个候选，按用户轮次穿插选取。阻塞页延后复查。
5. `LUMINE_EVENT_RETENTION_DAYS=0` 默认永久保留。正整数时仅分批删除超过期限且已完成、已取消、失败或超时的 Run 的调用、模型、输出、连接、检查点及容量等待**事件**。不删除任务、实际检查点、用量、产物和审计。启用前备份，超过保留期的细节不能由 SSE 恢复。项目会话的完整消息和增量事件分别保存到 chat_messages 和 chat_events，不受该清理周期影响。请按用户数据保护备份并监控存储增长。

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
# 工作台使用两个独立的 Docker Worker 和模拟 CLI。镜像沿用上面的本地构建。
mkdir -p /tmp/lumine-chat-capture
CHAT_LAB_IMAGE=lumine:platform-check CAPTURE=/tmp/lumine-chat-capture uv run python tests/chat_lab.py
```

已有本地 Chromium 时，可通过 CHROMIUM 指向可执行文件。设置 CAPTURE 为已有目录可保存界面截图。

负载测试执行 `PYTHONPATH=src uv run python tests/load.py 1000`。运行前确保 Docker 可启动临时 PostgreSQL 19。WSS 测试需 PATH 中的 OpenSSL 支持 req -addext，证书仅供回环测试使用。CI 使用锁文件，在 PR 和 main 先执行 verify 和 check，main 的镜像发布依赖这两项。最新版本结果见 [可靠性验证记录](RELIABILITY.md)。

### 2026-12-20 初版平台记录（0003）

- 原版 72 项测试通过，新增 5 项在原版全部失败。修复后全量 84 项通过。Ruff、前端构建、Docker 镜像与独立 Compose 冒烟通过。PostgreSQL 19 升级到 0003_platform，重启容器后仍保留排队任务。
- 两个独立 SSH 测试服务分别用密码、私钥认证。共三个 Agent 和十个任务，实测主机峰值 2 和 1。断掉 A 后 B 继续执行。两个真实 Uvicorn 进程、两个出站 Worker、真实 WebSocket 及本地模拟 CLI 和 HTTP 服务验证了执行、掉线、回执与 RSI 回放。强制终止控制中心后先验证有效租约，再人为推进租约过期，核对保存的节点、待确认恢复和事件续传。
- Playwright 在 1366 和 390 像素验证登录、总览、主机、Agent、设置、任务、工作台、RSI、异常、长文本与浏览器网络断开后重连。另在本机通过 Worker 调用已登录的真实 Codex CLI 0.179.0，一次直接文本任务返回预期答案。未使用真实外部 Chat Completions 账号，未在跨物理机或线上 SG 网关测试。
- 后续优先补充真实跨机和 WSS 长稳验证、持久文件隔离及可审计工具，再扩展其他 CLI、Git 工作流与协作。当前 Worker 以 Linux 和 macOS 为目标，Windows、自动管理 Git 工作树、任意命令执行及完整 IAM 尚未实现。
