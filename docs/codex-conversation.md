# 在 TimeTracker 里使用本机 Codex 聊天

在电脑或 iPhone 浏览器登录[个人对话](https://time.trackinbal.win/conversation)，点「绑定 Codex 聊天」，依次选择项目、聊天和「设为主聊天」。同一账户在其他设备打开页面时，会看到相同的选择。再次进入页面会回到主聊天。点顶部聊天名，选择另一个项目和聊天后点「临时打开」，即可在那段聊天接着说。临时聊天名称前会显示「临时」，从同一菜单可「回主聊天」。只有「设为主聊天」会更新其他设备的默认入口。

输入文字或使用麦克风，核对草稿后点发送。消息进入所选 Mac 聊天，网页显示对应轮次的回复。网页会读取原聊天最近 12 个回合内的最多 24 条消息，以及最近 50 条网页发送回执。星图的历史接口每条最多返回 12,000 个字符。页面按原生回合和请求编号关联网页回执；即使两次发言文字相同，也各自保留。页面打开期间会继续同步桌面追问。临时切换聊天时，原聊天的草稿留在原处；后台任务完成后，可点新回执返回对应消息。业务记录仍由聊天中的 Agent 按项目规则创建。记时成功后，手机可点「查看今日」打开北京时间当天的手帐，补录往日也进入今天。Agent 回读成功后使用 `已记录。[查看今日](https://time.trackinbal.win/dashboard#log-UUID)`，生活记录使用 `#entry-UUID`，批量保存时逐条附上链接。后端按登录账户核对这些记录，在对话中显示「已记录」和一个按钮。

计划保存并回读成功后，Agent 使用 `已保存计划。[查看今日](https://time.trackinbal.win/dashboard#log-UUID)`。系统逐项核对计划归属和待完成状态，同一批计划共用一个「查看今日」按钮。打开手帐不会确认完成或增加实际工时。

Mac 离线或消息投递目录不可写时，保留当前浏览器标签页，待页面恢复可发送状态后手动发送草稿。已经显示「回执待核对」的历史消息需要先在原聊天核对，以免重复执行。需要桌面批准时，请在 Mac 的原聊天处理。

## Mac 和 Docker 的配置

本机需要运行 AgentsUse 星图的实时采集和聊天桥。TimeTracker 的专用适配器使用星图的项目清单和本机请求目录。只有下列配置指定的 TimeTracker 用户和本地项目可使用连接。Codex 的账户和桌面审批沿用现有 Mac 环境。

在仓库根目录准备被 Git 忽略的 `.env.codex.local`。使用本机实际值。

| 配置项 | 值的来源 |
| --- | --- |
| `TIMET_CODEX_OWNER_ID` | 正式 Docker TimeTracker 中本人账户的 `GET /api/v1/users/me` 返回的 `id` |
| `TIMET_CODEX_PROJECT_IDS` | 星图本机快照中允许使用的 `project_id`，以 JSON 数组保存，例如 `'["project-id"]'` |
| `TIMET_ATLAS_LIVE_DIR` | 星图的 `live` 目录，包含 `health.json` 和 `snapshot.json` |
| `TIMET_ATLAS_IPC_DIR` | 星图的本机聊天目录，包含 `status.json`、`jobs` 和 `requests` |
| `TIMET_ATLAS_IPC_GID` | 有权读写请求目录的本机群组 ID，在 Mac 上可用 `stat -f %g 路径/requests` 查看 |

在已启用语音的部署上运行：

```sh
docker compose --env-file .env --env-file .env.codex.local \
  -f docker-compose.yml -f docker-compose.voice.yml -f docker-compose.codex.yml \
  up -d --build --wait
```

保留部署原有的 Compose 项目名和覆盖文件。桥接服务只接入 Docker 私有网络，后端与它通过单独卷内生成的密钥通信。星图的控制目录挂在只读的 `/atlas/control`，主机的 `requests` 子目录单独挂在可写的 `/atlas/inbox`，并通过 `TIMET_CODEX_REQUEST_DIR` 指定。Docker Desktop 会遮住只读父挂载内的嵌套挂载。首次读取正常快照时固定本机账户身份。投递凭据和回执卷随容器重建保留。

## 验证

部署或修改挂载后，在仓库根目录用桥接容器默认的非 root 用户执行以下检查。把容器名换成此次部署的名称。脚本使用不会进入 Codex 队列的临时文件，检查写入、重命名、从星图控制目录读取及清理。

```sh
docker exec -i timet-codex-bridge-1 python - < test/codex-inbox-smoke.py
```

1. 登录本人账户，选择目标。第二台设备打开同一页面后核对项目和聊天名称。
2. 发送一句测试文字，在 Mac 的同一聊天打开并核对原文与回复。刷新手机页面，确认只有一条。
3. 做实际记时测试时，请用真实活动。确认返回的「查看记录」打开正确的时间段。用于开发验收的阅读示例在隔离数据库中运行。

在具有后端依赖的 Python 环境中，从仓库根目录运行以下两项检查。联测使用临时 SQLite 与临时星图目录，仅模拟 Mac 工作者的回应。

```sh
python -m unittest discover -s codex-bridge
python test/codex-roundtrip.py
```
