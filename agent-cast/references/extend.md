# 接入新 Agent、自定义场景与二次开发

配置存在 `~/.config/agent-cast/config.json`（可用环境变量 `AGENT_CAST_CONFIG` 指定其他路径），所有助手共用一份，里面不存任何密钥。

## 成员是一条启动命令，不是固定模型

同一个命令行程序可以登记成多个成员。支持六种接入方式：

- `codex`：Codex 命令行。
- `claude`：Claude Code 命令行。
- `agy`：Antigravity 命令行。它的模型名自带推理深度（比如以 `-high` 结尾）。
- `zcode`：智谱 ZCode 命令行。它不走 ACP，每次单轮执行并取回结果；模型在 ZCode 自己的设置里选。
- `openclaw`：OpenClaw 命令行。它的 ACP 需要后台常驻服务，因此改用无头单次运行命令；每次都是新一轮，不支持续聊。
- `acp`：其余支持 Agent Client Protocol 的工具或你自研的 Agent。脚本内置了轻量客户端，只要启动命令能在标准输入输出上提供 ACP 服务就能直接接入。

手动添加一个成员：

```bash
cast.py member <名字> <codex|claude|agy|zcode|openclaw|acp> [--] <启动命令…> [--model M] [--effort E] [--env-file F]
```

如果启动命令本身带有 `--model`、`--effort` 或 `--env-file` 参数，把启动命令放在 `--` 后面，避免被脚本误解析。

加完直接按需使用即可，也可以跑 `cast.py test <名字>` 试跑确认。`agents.json` 里登记了 `cast.py setup` 自动识别的清单，想让它自动认出新工具，往里加一条即可：`short` 是平时聊天时的简称，`login` 是它的登录子命令（没有可不写）。

**用同一个程序接其他模型**（例如把 Claude Code 或 OpenCode 接到国产模型或中转接口）：把需要的环境变量写进你自己保管的文件，一行一个 `KEY=VALUE`，用 `--env-file` 指过去并起一个新成员名，比如 `cast.py member claude-glm claude claude --env-file ~/.config/glm.env`。某个工具的登录态留不住时，也可以用同样的方式管理长期凭据。这个文件包含密钥，注意只保留本人可读权限。

**各工具按平时的工作方式运行。** 脚本不切换特殊权限模式，任务里的操作按正常流程放行；只看不改、不提交等边界写在任务最前面。只读场景结束后会自动比对目录快照，有文件被改动就会告警。

运行 `cast.py models <成员>` 可以查看该成员可选的模型和思考深度。

## SSH 只读成员

两端使用带 SSH 功能的同版 Agent Cast。远端以普通账户配置 Codex、Antigravity、Claude Code 或 Pi 的认证，并用 `member` 登记成员。对于 Pi，使用 `member pi pi <Pi CLI 路径>`。远端配置一个 JSON 文件，把项目别名映射到 Git 仓库根目录，路径可用远端家目录的 `~`：

```json
{"demo": "~/projects/demo"}
```

本机先配置 OpenSSH 主机别名（如 `cast-host`）、身份密钥和已验证的主机密钥。默认读取 OpenSSH 的常规配置，可用 `member-ssh --ssh-config <文件>` 为成员指定独立配置，或用环境变量 `AGENT_CAST_SSH_CONFIG` 指定全局备用配置。SSH 使用批处理模式，密钥有口令时先加载到 SSH agent。任务专用密钥可在远端 `authorized_keys` 中绑定同一条 `serve-ssh` 命令并加上 `restrict`。

```shell
cast.py member-ssh remote-codex cast-host codex "python3 ~/.local/share/agent-cast/cast.py serve-ssh ~/.config/agent-cast/projects.json"
cast.py member-ssh remote-antigravity cast-host antigravity "python3 ~/.local/share/agent-cast/cast.py serve-ssh ~/.config/agent-cast/projects.json"
cast.py run ask demo "读一下 README，概括项目用途" --to remote-codex
cast.py run review demo "核对 README 和实际目录是否一致" --to remote-antigravity
```

远端检查场景和项目别名，从登记仓库的 HEAD 提取一次性文件快照。返回主机名和提交号。仅发送任务正文，远端快照只包含该提交的归档内容，本机 diff、未提交文件、Git 历史和子模块内容不在快照里。审指定改动时，请先同步到远端或把 diff 写进任务正文。

远端 Codex 使用只读沙箱，Antigravity 使用 plan 模式和终端沙箱。Claude Code 和 Pi 只开放文件查看与搜索工具，调用时关闭 MCP。远端执行前后核对快照。SSH 成员只接受显式点名的只读任务，模型和深度用远端配置，追问时重新发起。接收端需要 Python 3.12 或更新版本和 Git。

Antigravity 成员用该账户登录的原版 `agy`，通过 Google 支持的 headless 模式完成具体任务。Google 登录凭据和配额由官方客户端处理；遇到拒绝或限额，按客户端提示处理。使用 Pi 等其他 CLI 直接调用 Gemini 时，用独立的 Gemini API 或 Vertex AI 凭据。[Google Antigravity 条款](https://antigravity.google/terms/) · [Google FAQ](https://antigravity.google/docs/faq/)

同步等待用 `run`。在 Linux 远端运行长任务时，使用异步派单：

```shell
cast.py submit ask demo "查一下异常处理路径" --to remote-codex
cast.py status <成员:任务编号>
cast.py result <成员:任务编号>
```

提交时固定远端的 Git 提交，任务状态和结果保存在远端用户的 Agent Cast 配置目录下的 `ssh-jobs/`。每次查询重新建立一次短 SSH 连接，可以断开终端后再查询。提交回执丢失时，先用本机打印的编号查状态；若远端没有任务记录，用相同参数和 `--job-id <32 位任务编号>` 重试。相同编号只执行一次。服务器重启中断的任务需要新建编号重跑。

### 本机项目快照

在两端同时更新 `cast.py` 和 `cast_sync.py`。远端在 Agent Cast 用户配置文件旁创建空文件 `ssh-sync.enabled` 开启接收，移走它即可关闭。保留原本的受限 SSH 入口和项目映射文件（只用快照时可写 `{}`）。只对可信任的专用账户启用，所有持有该入口密钥的人可使用同一缓存。

本机需有 Git。进入希望分享的目录，无需建仓、提交或推送。用实际技能脚本路径代替下例的 `cast.py`。第一步仅在本机列清单。核对后用预览码授权，如果目录、目标或内容有变化，请重新预览。

```shell
python cast.py sync . --to remote-codex
python cast.py sync . --to remote-codex --approve <预览码>
python cast.py submit ask . "查看入口文件，说明项目如何启动" --to remote-codex,remote-antigravity
python cast.py result <成员:任务编号>
python cast.py sync . --to remote-codex --revoke
```

- 授权记在本机用户配置旁的 `sync-grants.json`，范围为当前真实目录和该 SSH 目标（主机别名、入口命令和主配置文件）。同一目标的不同成员共用授权。授权后，只有点名并使用 `.` 才同步，包括后续符合规则的新文件。任务参数按字面文本发送，请勿写入敏感数据。
- 扫描当前磁盘文件，含未提交及未跟踪文件。只选常见 UTF-8 源码、配置和文档，跳过隐藏项、嵌套仓库、链接、常见依赖、构建产物、二进制和命中敏感模式的文件。单文件上限 256 KiB，整份最多 2000 个文件、12 MiB。过滤无法识别所有个人信息。项目根目录可添加 `.agentcastignore`，每行一个额外排除的相对路径或文件名模式，如 `internal/`、`*.private.md`。匹配不区分大小写，支持星号和问号，不能取消默认排除。也遵守 Git 忽略规则。
- 每次通过 SSH 发送路径和 SHA-256 清单，只上传缺失内容。远端按清单创建任务副本，删除或改名不会留下旧路径。最多同时点名四位同机成员，分别返回异步编号。用 `run ask .` 可同步等待一个成员。快照编号对应筛选后的内容，没有 Git 历史或自动 diff。
- 远端 `ssh-snapshots/` 缓存上限 128 MiB，超过 24 小时未复用的内容在下次同步时清理。撤销阻止后续同步，已上传内容、`ssh-jobs/` 中的任务与回复及模型服务端记录不会因此删除。临时工作副本与工具只读设置不能替代系统级隔离。

## 自定义场景

内置场景在 `scenes/` 目录。自己加的场景放在 `~/.config/agent-cast/scenes/`，这样升级 skill 时不会被覆盖；和内置场景同名时，优先使用你自己的版本。

文件名就是场景名（小写字母、数字、连字符），格式如下：

```markdown
---
no: 6                 （可选：在引导列表里排第几）
name: 给人看的名字
say: 平时怎么触发，{who} 会替换成默认成员名，比如“让 {who} 看看这页文案”
gist: 一句话说明接下来会做什么
when: 什么时候用这个场景
access: read          （read 表示只看不改；write 表示允许改给它的目录）
exec: false           （可选：写 false 会交代它不要运行项目代码和测试，只靠阅读）
effort: high          （可选：默认思考深度）
max_rounds: 2         （可选：包含首轮在内最多几轮）
diff: true            （可选：任务没带改动内容时，自动附上未提交的改动）
prefer: codex claude  （可选：默认优先顺序，填成员名，未列出的排在后面）
task: 目标和为什么 怎样算做完 （可选：任务里需讲清的要素，空格隔开）
after: 拿到回答后的处理方式 （可选：脚本会在结果末尾提示给主助手）
---
派出去时放在任务最前面的说明：交代对方要做什么、按什么格式返回。

=== 再来一轮 ===
（可选）追问或复核时放在前面的说明。
```

只看不改、不提交、不再转派这些公共约束，脚本会根据 `access` 和 `exec` 自动拼到任务开头，场景文件里不用重复写。

比如你可以加一个只读的“审文案”场景，让另一个模型从普通读者的角度检查页面文字顺不顺口。

返回格式里要求标明“查过”还是“推测”、每个风险写清“怎么发生”、同根因问题合并成一条，是这套流程里最管用的三条约束。强模型不写也经常能做好，稍弱的模型少了这三条容易把一个小问题拆成好几条、评级偏高，自定义场景时建议保留。

## 模型和思考深度

默认不锁死模型，让各工具用自己的默认配置，模型更新改名时无需手动维护。场景里的 `effort` 只是默认建议：如果某个工具没有对应档位，会回退到它自己的默认；只有通过 `cast.py set` 明确指定的模型或深度才是硬要求，不匹配时会直接报错并列出可选项。

顺位、模型和深度都按“场景 + 成员”独立保存。只想临时改一次，调用 `cast.py run` 时带上 `--to <成员> --model M --effort E` 即可，不会改写保存的默认配置。

## 二次开发与改脚本本身

遇到新问题时，优先把逻辑修进脚本并补一条用模拟助手跑的测试，而不是往说明文档里堆叮嘱。在仓库根目录跑通这两条检查即可：

```bash
python3 tests/lint_agent_cast.py
python3 -m unittest discover -s tests -p 'test_agent_cast*.py'
```

第一条做静态和结构校验（语法、未定义变量、场景与名录格式、文档里的命令参数和链接、密钥扫描）；第二条用模拟助手把所有护栏和流程完整走一遍，不消耗真实额度。

可调节的环境变量：
- `AGENT_CAST_TIMEOUT`：单轮最长等待分钟数（默认 60）
- `AGENT_CAST_RETRY_COOLDOWN`：失败后冷却秒数（默认 300）
- `AGENT_CAST_HEARTBEAT`：等待期间心跳提示间隔秒数（默认 60）

## 关于接入持续集成审查

这个 skill 定位在本机开发时的按需多模型协作。如果要给仓库的每个合并请求自动做强制门禁审查，建议用独立的持续运行服务来做，不在这里展开。
