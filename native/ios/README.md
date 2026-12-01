# TimeT for iPhone

iPhone App 和手机浏览器使用同一套 TimeT 网站。App 启动时打开对话，读书、记时、查询和目标操作都通过现有页面与 Docker API 完成。用户在 App 内登录一次，WebKit 为 App 单独保存会话。回到浏览器时可以使用同一账号查看同一份数据。

公网入口是 [TimeT 对话](https://time.trackinbal.win/conversation) 和[知识库](https://time.trackinbal.win/knowledge)。

## 在 iPhone 运行

工程是 `native/ios/TimeT.xcodeproj`，Scheme 是 `TimeT`，Bundle ID 是 `win.trackinbal.timet`。App 支持 iOS 16 起的 iPhone。开发和验收使用 Xcode 26.5、iOS 26.5 和 iPhone 17 Pro 模拟器。

1. 用 Xcode 打开工程，选择一个 iPhone 模拟器并点 Run。App 会打开公网对话页，第一次使用时显示登录。
2. 安装到自己的 iPhone 时，在 Xcode 的 Signing & Capabilities 选择自己的 Development Team。通过线缆或已配对的无线设备选择 iPhone，在设备上启用开发者模式并运行。设备须允许该开发签名。实际安装和 TestFlight 分发需要持有对应签名权限的人操作。[Apple 真机开发者模式说明](https://developer.apple.com/documentation/xcode/enabling-developer-mode-on-a-device)
3. 登录后点「知识」查阅主题树和书架。第一次点录音时，系统询问麦克风权限。口述结果进入同一个网页草稿，核对后点发送。导出知识或复盘 Markdown 时选择「存储到文件」或系统分享目标。

## 实际架构

| 模块 | 职责 |
| --- | --- |
| `TimeT/App.swift` | 完成 iPhone 场景启动，处理冷启动与运行中的链接 |
| `TimeT/Site.swift` | 定义正式 HTTPS 来源和允许的业务深链，保留查询参数、日期与锚点 |
| `TimeT/JournalController.swift` | 同源 WKWebView、麦克风询问、Markdown 文件分享、站外浏览、网页进程恢复和断线重试 |
| `frontend/src` | Web 与 iPhone 共享的页面、输入草稿、鉴权、API 请求、语言和展示逻辑 |
| `backend/app` | 两端共用的时间记录、目标、知识、来源和复盘数据 |

正式版本加载 `https://time.trackinbal.win`。网站和 API 同源，前端随 Docker 网页发布更新。App 需要网络。站外 HTTPS 链接在系统 Safari 视图打开。麦克风仅向主页面询问许可。App 使用与 Web 相同的短音频转写流程，权限被拒时仍可输入文字。当前会话凭据保存在 WebKit 应用沙盒内的网站数据中。

### 链接

已安装 App 可打开 `timet://knowledge?node=<UUID>`、`timet://tracker?day=YYYY-MM-DD#log-<UUID>` 和 `timet://conversation`。登录后返回原页面。网页链接继续使用公网 HTTPS，适合发送给别人。

若要让普通 HTTPS 链接自动唤起正式签名 App，需为该 Apple 团队启用 Associated Domains，添加 `applinks:time.trackinbal.win`，并在域名的 `/.well-known/apple-app-site-association` 发布包含实际 Team ID、Bundle ID 和业务路由范围的关联文件。App 已能接收匹配的网页活动。Apple 团队签名和线上域名关联需要单独配置。[Apple Universal Links](https://developer.apple.com/documentation/xcode/supporting-universal-links-in-your-app)

## 运行验收

在 macOS 安装 Xcode、iOS 模拟器和 Docker。项目根目录运行以下命令。

```sh
native/ios/TimeTUITests/run.sh
```

脚本使用新的模拟器，运行原生 XCUITest，打印 `.xcresult` 路径。端口 18086 提供隔离 API 和同版本网页，18486 提供一天期证书的回环 HTTPS 服务，18488 用于模拟不可达服务。模拟器信任操作只作用在本次自动创建的设备。脚本结束时清理其创建的模拟器、服务和证书文件。机器已有标为 `TimeTracker isolated acceptance` 的 18086 服务时可复用。首次创建测试容器需要 Docker 拉取构建依赖。若安装了其他模拟器机型，可通过 `TIMET_SIM_DEVICE` 指定 `simctl list devicetypes` 中的标识。

| 场景 | 核验内容 |
| --- | --- |
| 登录与知识 | 用临时账号从知识链接进入 HTTPS 登录页，回到指定书，核对日间和夜间外观，另一客户端更新正文后在 App 自动读到。可从书回看原始记录、反向找书并导出。聊天接收其他客户端消息后保留正在输入的草稿。未知路由保持原页面 |
| 原生平台 | 拒绝麦克风后页面仍可使用，Markdown 弹出系统分享界面，站外链接在 Safari 打开并可返回 |
| 断网 | 服务不可用时显示重试按钮，点击后重新连接 |

具备私有语音模型时，可另外设置 `TIMET_TEST_AUDIO` 为 0.3 到 20 秒的合成中文 WAV，再运行同一脚本。第四项测试只在独立 HTTPS 夹具明确安装了合成输入后点录音，经过真实 WebKit 音频工作线程、WAV 编码和隔离 ASR，核对生成的中文草稿可以继续编辑并保持未发送。基础测试在没有语音模型时会跳过这一项。

2026 年 12 月 2 日，四个场景已在 Xcode 26.5 的 iPhone 17 Pro 模拟器（iOS 26.5）通过。语音场景使用 3.7 秒的合成普通话，由私有转写服务生成可编辑草稿。真机 arm64 Release 也已完成无签名构建。

Debug 模拟器允许使用 `--fixture-origin https://127.0.0.1:<端口>` 验证隔离版本。Release 和真机使用固定公网域名。正式的麦克风音质、真实用户的系统授权选择和 App Store 分发须在对应真机和账户上验证。
