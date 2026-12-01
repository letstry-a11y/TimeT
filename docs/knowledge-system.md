# 时间与知识手帐

打开[个人对话](https://time.trackinbal.win/conversation)记时间、计划和心得。[知识树](https://time.trackinbal.win/knowledge)保留主题、书籍和工作中得到的经验。手机和电脑使用同一个账户。

## 从一次阅读留下一条可以找回的心得

以下是对话示例，可以把书名和内容换成自己的。

1. 输入“建立主题 阅读方法”，再说“在阅读方法下添加书《学习之道》”。书籍有想读、在读、已读三个状态。
2. 读完一个时段，说“昨天 08:00–08:45 阅读《学习之道》”。助手按记录日期查找季度阅读目标。记录了 45 分钟后，书仍可以是在读。
3. 在时间手帐选中这段实际记录，点“记心得”，输入“我的经验是：合上书，用自己的话复述这一段”。如果只有一个想法，可以请助手先提炼，核对候选文字后再保存。
4. 打开心得能查看原来的日期、时段、内容及所在书籍或主题。同一条心得可以关联多次实践。也可以从书架、全文搜索或原始记录反查。
5. 在书或主题详情选择“导出 Markdown”，可以只带走当前条目，也可以带上整个分支和来源链接。

工作记录采用同样的流程。主题可以分多层，暂时想不到归属的书和心得可以先留在待整理。周、月、季度、年度、五年复盘分别列出当期新登记的知识，以及该期间实际发生且已关联知识的时段。归档版本保留生成时的内容。

只用对话也可以找到来源。说“从昨天的工作记录提炼一条经验”，助手会用北京时间列出可选时段。回复“第二条”或“下一页”，核对来源和心得草稿后说“保存这条”。如果原记录只写了活动名，助手会请你补充一个想留给下次的具体做法。

下次准备做类似工作时，可以问“我要做项目评审，以前有哪些经验可以参考？”或“What did I learn about project reviews?”。回复会摘录你保存过的心得。点标题可查看全文，有已确认的来源时也可以直接打开那次时间记录。想复习一本书，可以问“《学习之道》里有哪些心得？”。

第一次整理旧书时，在书架点“从阅读记录找书”，或直接说“从历史阅读记录找书”。助手会列出以前的实际阅读时段中带明确书名的备注。说“第一本”核对来源，再说“确认加入书架，在读”或“确认加入书架，已读”。已有书可直接确认关联，原有阅读时长和书籍状态都会保留。

复盘里可以按两种日期打开知识库。例如，周三补写了上周五项目的经验，它会同时出现在本周“查看登记条目”和上周“按原始记录查知识”中。对话也支持“这周新写了哪些心得？”和“上周的工作后来留下了哪些经验？”。

在年度或季度目标下点“查看关联知识”，可看到哪些书和心得引用了该目标的实际记录。打开条目可查看日期、原始笔记及来源目标。年度视图汇总其名下当年的季度目标；关联同一心得的多个时段仍只显示一个知识条目。

## 在对话里复盘

发送“查看上周复盘”“2025年第四季度复盘”或“查看本五年周期的复盘”，即可查看该周期已记的时间和新积累的知识。要留下自己的判断，可以再说“反思：这周的阅读安排在早晨容易坚持”“下一步：周三读第二章”。回复“确认归档”后，会收到该版本的固定链接。重复发送同一确认只对应一次保存。如果原始记录有补录，助手会请你重新看最新预览。

想庆祝一次完成时，说“查看今年可领取奖励的目标”。从已经确认完成的年度或季度目标中选一项，再说“奖励：周末逛书店；成果：整理了三篇读书笔记”。奖励和自己写的成果会同时出现在目标页和领取当期的复盘中。

## 在手机上说

点麦克风开始，点停止后由 TimeTracker 私有语音服务生成文字。核对并编辑草稿，再点发送。关闭对话或切到后台会停止采集。麦克风权限可在设备或浏览器设置中调整。iPhone 用户可以直接在 Safari 登录，也可以使用项目的 [iPhone 客户端](../native/ios/README.md)。

在对话回执点“朗读回复”，或在心得页点“朗读心得”，即可听设备上的中英文语音，再点一次可停止。如果设备缺少对应语音，页面会提示如何在系统设置中下载。

## Agent 入口

网页对话和外部 Agent 共用 FastAPI、账号隔离与正式 Docker 数据卷。外部 Agent 可通过 [Hermes MCP](../hermes-mcp/README.md) 或便携客户端读取摘要、定位时间来源、维护知识和取得回执。

```sh
python3 agent-tools/scripts/knowledge.py --container knowledge list --q "阅读方法"
python3 agent-tools/scripts/knowledge.py --container knowledge list --goal-id GOAL_UUID --kind insight
python3 agent-tools/scripts/knowledge.py --container knowledge candidates --limit 5
python3 agent-tools/scripts/knowledge.py --container knowledge export --id NODE_UUID --scope branch --output ./主题笔记.md
```

对话消息使用固定请求 UUID，重复发送同一消息返回原回执。写知识使用稳定 UUID 和版本。两台设备修改同一条知识时，版本冲突会提示先读回。查询、提炼和保存各自有回执。原始时间只根据明确记录或计划完成确认写入。

## 私有听写部署

首次部署在本机环境设置独立的 `SECRET_KEY`。启用外部 Agent 时，配置 `HERMES_API_KEY` 和该账号的 `HERMES_USER_EMAIL`。已有部署沿用保管的密钥和账号映射。

文本和知识功能运行在主 Compose 的 Nginx 与 FastAPI 上。启用听写时，在独立的内部网络运行 whisper.cpp 服务，模型保存在 TimeTracker 专用的只读挂载卷。每次听写最长一分钟。

先准备多语言模型 `ggml-small-q5_1.bin`。安装脚本校验固定的 SHA-256，并在校验成功后原子替换模型文件。[模型固定版本](https://huggingface.co/ggerganov/whisper.cpp/blob/f281eb45af861ab5e5297d23694b7d46e090c02c/ggml-small-q5_1.bin)

```sh
docker compose build backend nginx
docker volume create timetracker_voice_models
docker run --rm --network none -v "$PWD/docker/install-speech-model.py:/install.py:ro" -v "/absolute/path/ggml-small-q5_1.bin:/source.bin:ro" -v timetracker_voice_models:/models --entrypoint python timet-backend:latest /install.py /source.bin /models
docker compose -f docker-compose.yml -f docker-compose.voice.yml up -d --build --wait
```

主 Compose 默认使用本机构建的镜像 `timet-backend:latest` 和 `timet-nginx:latest`。可用 `TIMET_BACKEND_IMAGE` 和 `TIMET_WEB_IMAGE` 选择已验收的发布镜像。模型容器没有宿主机端口。录音和模型转写过程使用内存，发送后的文字进入自己的对话历史。

## 部署前备份与恢复验证

1. 保留当前和待发布镜像的版本标签与摘要。备份时，用一次性容器只读挂载整个 SQLite 数据目录，让同一连接能看到数据库及其 `-wal`、`-shm`。用 Python 的 `sqlite3.Connection.backup()` 把已提交事务在线备份到独立位置的新文件。单独复制主库会漏掉尚在 WAL 中的提交。限制备份文件权限，并保存 `PRAGMA integrity_check` 返回的 `ok` 和文件 SHA-256。
2. 恢复验收只用合成数据，另建空 Docker 卷。先核对备份 SHA-256，再在后端停止的状态下写入新卷并复核散列。目标卷非空就中止，禁止覆盖活库或将正式卷挂到验收实例。用指定版本镜像启动独立后端。
3. 通过该实例的认证 API 检查日手帐、原计划、心得来源与复盘归档。例如，原计划 45 分钟、实际 35 分钟，应能从一条记录双向查回心得，周复盘只计 35 分钟。重启后再核对一次，按本次演练的名称清理容器和卷。卷和文件操作仅用于备份与离线恢复，正式业务数据仍通过 Docker API 查询。

## 验收

有 Docker、Node 和 Chrome 时，可运行 `test/run-conversation.sh`。它启动只绑定本机回环地址的独立环境，以临时数据验证登录、聊天、阅读心得回溯、断线重试和跨端同步。Linux 可通过 `CHROME_BIN` 指定 Chrome 可执行文件。当 18086 端口被占用时设置 `TIMET_QA_PORT`。结束后自动关闭这次测试的容器。

要测试听写，先按上文安装模型，然后把一段包含读书内容的普通话测试 WAV 路径传给 `TEST_SPEECH_WAV`。浏览器将合成声源送进实际的采集、编码和 Whisper 转写流程，验证文字进入可编辑草稿。iPhone 测试使用原生客户端目录里的运行脚本。
