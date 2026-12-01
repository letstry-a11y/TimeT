# hermes ⇄ TimeTracker MCP

让 hermes（Claude 智能体）免登录、方便地读写时间管理系统。

## 架构（两层）

1. **后端 API Key 旁路** —— 后端 `HERMES_API_KEY`（见根目录 `.env`）。任何带
   `X-API-Key: <key>` 请求头的调用，都会以 `HERMES_USER_EMAIL`（默认
   `shaohuizy@gmail.com`）的身份执行，**完全跳过 JWT 登录/刷新/过期**。前端原有
   的登录方式不受影响，两条路径并存。
2. **MCP server（本目录）** —— 把常用操作封装成 MCP 工具，内部自动带上密钥。
   hermes 直接拿到工具，调用零摩擦。

## 工具

| 工具 | 作用 |
| --- | --- |
| `list_goals()` | 列出本季度可记录的季度目标（拿 `goal_id` 用） |
| `list_time_logs(days_back=1)` | 最近 N 天的时间记录（默认今天），北京时间 |
| `get_current_session()` | 当前是否有正在计时的会话 |
| `start_timer(goal_id, note="")` | 开始实时计时 |
| `stop_timer(note="")` | 停止当前计时并记录时长 |
| `add_manual_log(goal_id, start_time, end_time, note="")` | 事后补录，时间为北京时间 `YYYY-MM-DD HH:MM` |
| `get_weekly_report()` | 本周汇总 |
| `search_knowledge` | 按关键词、书籍状态、主题、收件箱或原始记录查询；结果含条目 ID、版本和下一页起点 |
| `read_knowledge` | 查看正文和分页来源；日期时间按北京时区显示 |
| `find_knowledge_sources` / `read_knowledge_source` | 选择日期查找可写心得的实际记录，或按 ID 查看一笔原始记录。默认显示近 7 个北京日尚无知识关联的记录 |
| `write_knowledge` | 创建主题、书籍或心得，或按版本修改条目及归档状态 |
| `link_knowledge_source` | 把一笔已完成的时间或生活记录关联到条目，同一来源可支持多条心得 |
| `unlink_knowledge_source` | 按当前版本解除误关联，保留原始时间记录和知识正文 |
| `read_conversation_history` / `send_conversation_message` | 读取最近会话或发送新指令；跟进一条答复时把对应回执 ID 作为 `reply_to_id` 传入 |

回顾某个技术目标时，给 `search_knowledge` 传入 `goal_id`。季度目标返回由该目标已完成时间记录直接引用的条目，同一本书有多次阅读也只列一次。年度目标覆盖该年明确挂在它下面的季度目标。历史归档目标仍可查阅。原始记录详情中的 `goal_id`、`goal_title`、`year` 和 `quarter` 表明这笔时间对应的目标；生活记录的这些字段为空。

复盘时，给 `search_knowledge` 同时传入 `period_basis`、`from_day`、`to_day`。日期均为北京时间，包含首日和末日，可覆盖完整五年。用 `added` 查期间新登记的书和心得，用 `source` 查哪些书和心得引用了期间开始的已完成记录，包括后来补写的心得。后者可同时按来源类型、具体来源或季度目标筛选，全部条件以同一笔原始记录为准。传入 `archived="all"` 可同时找回已归档条目。这里查询的是目前的知识关联，已保存的复盘版本保留当时的内容。

创建条目时生成一个 UUID，传入 `expected_version=0` 和含 `kind`、`title` 的 `fields`。更新已有条目时，传入读取到的版本和本次修改的字段。发生网络超时后，使用原 ID 和相同参数重试；收到 409 时重新读取版本。会话消息也使用固定的 `client_message_id`。书籍状态由用户确认，可选 `to_read`、`reading`、`finished`。

例如用户说“上次设计评审学到要提前核对验收条件”，先确认对应的实际记录，再写入心得并用 `link_knowledge_source` 关联原始记录。原记录的时长仍归入当时的目标。

所有对外的时间都是**北京时间（UTC+8）**，与后端存储的 UTC 转换在本层完成。

## 运行

需要 **Python 3.10+**。

```bash
cd hermes-mcp
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

export TIMETRACKER_API_URL=http://localhost:8080/api/v1   # 公网部署换成实际域名
export HERMES_API_KEY=<与后端 .env 中一致的密钥>
python server.py
```

协议回归可在 MCP 环境运行 `TIMETRACKER_TEST_BACKEND_PYTHON=/path/to/backend/venv/bin/python python test_knowledge_tools.py`。该测试启动随机本机端口上的 FastAPI 和真正的 MCP stdio 进程，使用自动清理的临时 SQLite 库及合成账号。后端环境按 `backend/requirements.txt` 安装依赖。MCP 使用保留 FastMCP 接口的 1.x 版本。

## 注册到 Claude / hermes

在 hermes 的 MCP 配置里加一个 stdio server（示例 `claude_desktop_config.json` 或
Claude Code 的 `.mcp.json`）：

```json
{
  "mcpServers": {
    "timetracker": {
      "command": "/绝对路径/hermes-mcp/.venv/bin/python",
      "args": ["/绝对路径/hermes-mcp/server.py"],
      "env": {
        "TIMETRACKER_API_URL": "http://localhost:8080/api/v1",
        "HERMES_API_KEY": "<密钥>"
      }
    }
  }
}
```

之后 hermes 即可用自然语言驱动，例如「记录我今天下午两点到四点在做 AI learning」→
它会 `list_goals()` 找到目标，再 `add_manual_log(...)`。

## 安全

- 密钥等价于 shaohuizy 账号的完整读写权限，**务必保密**、勿提交到 git（`.env`
  已被忽略）。
- 公网部署建议同时给后端加 HTTPS；如需轮换，改后端 `.env` 的 `HERMES_API_KEY`
  并重启 backend 即可，旧密钥立即失效。
