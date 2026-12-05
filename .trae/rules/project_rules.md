# 传纸条 · 项目规则（给 AI 的护栏）

> 通用方法论（协作流程、注释、依赖、日志、发布语义、验证流程）见个人规则 User Rules；
> 本文件只写项目专属事实。若 User Rules 尚未配置，源文件在项目同级的 `_shared/rules/user_rules.md`（即 `../_shared/rules/user_rules.md`）。

## 项目定位

- **阶段一（已完成）**：个人自用的局域网文件快传工具，Windows 桌面端（CustomTkinter）+ 内嵌网页端（手机浏览器），设备同网段且可信，无鉴权。
- **阶段二（目标，尚未开始）**：把软件**分发给网友，各自在自己的局域网里运行**。这不是把服务托管出去——每个用户跑的都是自己的实例，数据只留在自己电脑上，作者不运营任何公共服务。因此「对外开放」= 开源分发 + 陌生用户可用，**不等于** 公网部署、多租户、SaaS。
- 阶段一的「设备都在同一局域网且可信」在阶段二**依然成立**（每个实例只服务自己的网段），但「可信」要打个折：宿舍、办公室、咖啡馆、公共 WiFi 里同网段的不一定是熟人。鉴权、HTTPS、配额、限流这些**仍然不做**——它们是给公网托管准备的，与本产品形态不符。
- **只跑 Windows 已在阶段二确认**（Linux 是远期可选项，当前不做）。代码深度绑定 Windows：`winreg`（开机自启）、`ctypes.windll` / `user32` / `shell32`（剪贴板、拖放、窗口样式）、`powershell` / `netsh`（热点、网络修复）、Windows 命名互斥体（单实例）。这些**继续保留**，不要为了「将来可能跨平台」做抽象层。

## 阶段二决策（已定 / 未定）

已由作者拍板，不要反复征求意见，也不要私自推翻：

- **聊天可见性**：维持**公共频道**——一个实例内的所有设备共享同一份记录。这本来就是产品设计（同一局域网的人互相传话），不是新增多租户能力。不要引入分设备会话、登录、用户表。
- **存储**：**已迁移到 SQLite**（`sqlite3` 是标准库，不新增第三方依赖）。理由不是「多用户写放大」，而是**数据量增长**：消息与传输历史变多后，`chat_history.json` 每次全量重写会越来越慢，也无法分页/增量查询。聊天与传输历史进 `chat.db`，`config.json` 继续留作本机设置。
- **统计**：设备数、累计打开次数、传输容量汇总可以做，但**必须纯本地、只存在本机数据库**。禁止上报、禁止埋点、禁止任何联网回传（更新检查除外）。
- **平台范围**：**只发 Windows**。Linux 是「以后可能」，不是当前目标——发行版差异大、打包与托盘/热点适配工作量远超收益，**不要为 Linux 做任何提前重构**，也不要顺手加「为了跨平台」的抽象层。等作者明确说要做时再单独立项评估。

## 分发与平台

「分发给网友」的门槛不在服务器，而在下面这些现实问题。当前只发 Windows：

- **平台范围**：Windows-only。macOS 需要 `.app` + Gatekeeper 公证（$99/年），Linux 发行版碎片化，两者都需要重写托盘 / 热点 / 单实例 / 自启（现有实现全是 Windows API，见「项目定位」）。这些**不在当前计划内**。代码里的 `darwin` / `linux` / `ifconfig` / `xdg-open` 分支仍按历史残留处理，不要基于它们做设计。
- **不要加深平台绑定，但也不要提前抽象**：新功能能用 `os` / `pathlib` 等跨平台 API 就顺手用，但不要为了「将来可能跨平台」把现有 Windows 逻辑改造成适配层——那是纯浪费。真有 Linux 需求时再统一处理。
- **杀软误报**：PyInstaller 单文件 exe 未签名，被 Windows Defender / 国产杀软报毒是常态。缓解手段按成本排序：不加壳、避免敏感 API 组合、提供源码构建说明、申请代码签名证书。**不要为了「看起来干净」引入壳或加密工具**，那只会让误报更严重。
- **首次运行体验**：陌生用户会遇到防火墙弹窗、端口占用、不知道手机怎么连。这些必须在 UI 里有一句话解释，不能指望读 README。
- **更新清单**：`update.json` 目前只指向一个 Windows exe，**保持单平台结构**，不要提前加平台字段。
- **作者不承担内容责任**：每个实例的数据留在用户自己机器上，作者既不运营也不存储。README 要写清这一点，避免被当成「作者的网盘」。

## 同网段安全与健壮性底线

**明确不做**（都是公网托管才需要的东西，本项目形态不适用，不要以「开放给网友了」为理由重新引入）：

- 访问口令 / 邀请码 / 登录 / 用户表
- HTTPS、证书、CSP、反代头解析、可信代理校验
- 单设备配额、全局磁盘水位（GB 级）、上传并发限制、每 IP 限流
- 内容审核、举报入口、上传类型白名单

**必须做**（成本低、风险真实，属于「别让用户因为用了这个软件而中招」）：

- **设备身份继续用来源 IP**：每个实例只服务自己网段，IP 是最自然的标识，现有 [`_client_ip()`](file:///c:/typecode/chuanzhitiao/chuanzhitiao.py#L1472-L1473)、`devices.json` 按 IP 键控、头像文件名按 IP 哈希，全部保持现状。**不要**引入 cookie 令牌或设备注册——DHCP 换 IP 会显示成新设备，这是可接受的已知行为。接入反代才需要换标识，而本项目不接反代。
- **`/preview` 的 XSS 必须收口**：同网段里可能有不可信的设备（宿舍、办公室、公共 WiFi），一个恶意用户上传 `.html` / `.svg`，就能在所有人的浏览器里同源执行脚本，读取聊天、下载他人文件。所以：可执行类型（`text/html`、`image/svg+xml`、`application/xhtml+xml`、`text/xml` 等）一律强制 `Content-Disposition: attachment`，并对所有响应加 `X-Content-Type-Options: nosniff`。这是唯一需要认真对待的安全项。
- **路径与文件名**：`_sanitize_filename` / `_resolve_safe_path` / `_unique_filepath` 的现有防护不得削弱，这是防止用户误操作把文件写到别处，比防攻击更实际。
- **原子落盘与损坏备份**：`_atomic_write_json` / `_backup_corrupt_file` 对陌生用户更重要——他们的机器可能随时休眠、断电、被强杀，半截文件不能变成「软件坏了」。
- **隐私**：数据只在本机，不上传任何遥测。「复制诊断信息」之类的功能必须对 IP 做脱敏，因为用户会把它贴到公开的 issue 里。
- **日志**：`logger.append` 同时写界面与 `data/logs/app.log`，不需要为「事后追查」额外记录设备标识——作者不运营，没有追查这回事。文件通道是**全量**的（含 INFO），界面通道才是可降噪的地方（已有暂停 / 关键词 / 等级筛选）。只有「接收中 X MB」这类高频且已被进度条覆盖的日志用 `ui=False` 跳过界面，不要用「不写日志」来降噪。日志写失败必须静默降级，绝不能拖垮主程序。

## 目录结构

```
chuanzhitiao.py        Python 全部逻辑（GUI + FastAPI + 托盘 + 网络）
app_icon.ico           窗口图标 / 打包图标
app_icon.psd           图标设计源文件，gitignore，不参与打包
version.txt            版本号唯一来源，打包进 exe
update.json            发布清单，入库，客户端按 raw URL 拉取
requirements.txt
LICENSE  README.md
.gitee_token           Gitee 私人令牌，gitignore，由 tools\release.py 读写
static/                网页端静态资源，整体打进 exe 并挂到 /static
  index.html           网页端唯一页面（HTML + CSS + JS 全在里面）
  pdf/                 本地化 pdf.js，禁止改回 CDN
pic/                   README 预览图，由 tools/capture_previews.py 生成
tools/                 辅助脚本，不参与运行时
  release.py           打包 + 发布
  capture_previews.py  自动截图
  smoke_test.py        冒烟测试
data/                  全部运行时数据，gitignore；打包后在 exe 同级，开发时在仓库根
  config.json          运行时配置，首次运行生成
  chat.db              聊天与传输历史（SQLite，含 -wal/-shm），首次运行生成
  chat_history.json    旧版聊天记录，只在迁移时读取，导入成功后改名 chat_history.imported.json
  devices.json         设备昵称 / 头像 / 用量（按来源 IP 键控，见「同网段安全与健壮性底线」）
  avatars/             设备头像与本机头像 PNG（device_avatar_<IP哈希>.png、host_avatar.png）
  work/                默认工作目录（传输文件缓存），可随时清空
  logs/app.log         运行日志（按大小滚动 app.log.1 / app.log.2），首次写日志时生成
output/  build/        打包产物与中间缓存，gitignore，可随时删
```

- 顶层只放「应用入口 + 随包资源 + 仓库级元数据 + 运行时 `data/`」。新增脚本进 `tools/`，新增网页资源进 `static/`，新增预览图进 `pic/`。
- **源码顶层不要新增目录**（`src/`、`docs/`、`assets/` 之类）：项目小到多一层目录就是净负担。这条只约束源码与仓库结构，**运行时 `data/` 是唯一例外**。
- **运行时数据统一收进 `data/`**：`config.json`、`chat.db`（含 `-wal`/`-shm`）、`devices.json`、头像 PNG（`data/avatars/`）、传输缓存（`data/work/`）、日志（`data/logs/`）。打包后是 exe 同级的 `data/`，开发时是仓库根的 `data/`。不要让它们散落在程序目录：陌生用户下载单文件 exe 后，旁边一堆散文件会分不清哪些能删，头像按设备 IP 生成、数量无界，最需要收进子目录。所有路径从 `_config_dir()` 推导，不要在别处硬拼 `data/`。
- **老布局迁移必须一次做对**：`config.json` / `chat.db` / `devices.json` / 头像 PNG 从程序同级搬进 `data/`。迁移前先把 `work/` 里的文件物理搬进 `data/work/`——`_migrate_save_directory` 只改配置指向、不搬文件，光改路径会让历史文件在软件里「消失」而磁盘上还在；`host_avatar` 存的是绝对路径字符串，文件挪位后必须重写配置或让读取端「新位置优先」；旧 `device_avatar_*.png` 搬进 `data/avatars/`（文件名是 IP 哈希、无路径依赖，可直接搬）。迁移只执行一次，成功后不删除旧数据（留档，至少保证可回滚），并用 `smoke_test.py` 断言覆盖「迁移后 work 文件与头像仍可见」。
- **`data/` 建不出来时不能启动失败**：装在 `C:\Program Files` 这类不可写位置时回退到 `_user_data_dir()`。当前 `_user_data_dir()` 只兜底 work 目录，接入 `data/` 时要把这条回退链路真正补上，不要只靠 `mkdir` 抛异常。
- `.gitignore` 整个忽略 `data/`，不要逐文件写规则。
- **`config.json` / `devices.json` 与 `update.json` 不要合并**，它们生命周期完全不同：
  - `config.json`：本机设置，每次改设置整体重写，位于 `data/`。
  - `devices.json`：设备身份与昵称 / 头像 / 用量，清头像不影响聊天与设置，位于 `data/`。
  - `update.json`：发布清单，必须留在仓库根目录供客户端拉取，只在发版时由 `tools/release.py` 改写。
  合并会把设置写入与设备写入绑在一起（一次改设置重写整份设备资料），还会让「清头像」和配置互相拖累。聊天记录已独立进 `chat.db` 的 `messages` 表，不要塞回 JSON。
- SQLite 库文件 `data/chat.db` 与其余运行时数据同在 `data/`、gitignore；「清空聊天」只 `DELETE FROM messages` 并复位自增序号，不要 `DROP` 整库。
- 旧版 `data/chat_history.json` 读到即导入 `data/chat.db`，导入成功后改名 `data/chat_history.imported.json` 留档（不要删除，回滚靠改回文件名）；解析失败按损坏文件备份为 `data/chat_history.corrupt.json`。导入只发生在 `messages` 表为空时，避免重复导入。
- `version.txt` 也不要并入 `update.json`：它是开发期的工作版本号，`tools/release.py` 以它的提交历史判定递增基准；`update.json` 是已发布版本的快照。

## 代码结构约定

- **两个单文件，边界是语言而不是模块**：Python 全部逻辑在 `chuanzhitiao.py`；网页前端全部内容在 `static/index.html`。两者不参与彼此的调用链，跨文件成本接近零。
- `chuanzhitiao.py` 内部**不要拆成多模块**：vibecoding 场景下跨文件追踪 Python 调用链比单文件更容易漏。
- `static/index.html` **不要拆成 html/css/js 三个文件**：页面里的 CSS 与 JS 已经交织（JS 模板字符串里嵌 `<style>`、JS 动态插入节点被 CSS 选中），按语言拆会造出真正难追踪的跨文件依赖。
- 前后端只有三个显式接口，改动必须成对检查：
  - `__CHAT_POLL_MS__` 占位符，由 `chuanzhitiao.py` 的 `index()` 路由在响应时替换成轮询间隔。
  - `/static/pdf/*` 两个脚本路径。
  - 页面里所有 `fetch()` 打到的路由，必须能在 `chuanzhitiao.py` 的 API 路由区找到同名定义。
- 网页端页面在模块导入时由 `_load_index_html()` 读入内存（`MAIN_HTML`），请求时只做占位符替换；缺失 `static/index.html` 会记 ERROR 日志并返回提示页，不要改成每个请求都读盘。
- 版本号唯一来源是 `version.txt`，不要在别处硬编码版本号。
- `data/config.json` / `data/devices.json` 明文 JSON，与其余运行时数据同在 `data/`；改配置项必须走 `ConfigManager`，不要直接改文件。
- **运行时 JSON 一律用 `_atomic_write_json()` 落盘**（写 `.tmp` 再 `os.replace`），不要直接 `open(path, 'w')` 覆盖：写一半崩溃会留下半截文件，下次加载失败只能回退成默认值或空数据。加载失败时 `_backup_corrupt_file()` 会把原文件改名为 `*.corrupt.json` 留档，不要改成静默丢弃。
- 新增设置项的标准动作：`_default_config()` 加默认值 → 加 property（getter+setter，setter 里 `save()`）→ 设置页加控件。
- **聊天与传输历史只走 `ChatStore`（`chat.db`）**：`_append_chat` / `replace_chat_file` / `mark_file_deleted` / `clear_chat` 已全部改为单行 SQL，不要重新引入「整份历史序列化后覆盖」的写法。库文件损坏或目录不可写时 `ChatStore` 自动降级为内存模式（本次运行仍可聊天，只是不落盘），不要因此让程序启动失败。批量改文件名用单条 `UPDATE ... WHERE file_name IN (...)`（按 500 个一批切开，避开 SQLite 变量上限）。不要为它引入 ORM 或第三方驱动（如 SQLAlchemy、aiosqlite），`sqlite3` 标准库够用。
- 单实例由 `_acquire_single_instance()`（Windows 命名互斥体）保证；第二次启动会调 `_activate_existing_window()` 把已有窗口拉回前台后退出。不要删除这段，否则两个实例会抢同一个端口和同一个工作目录。

## 注释

- 通用注释原则见 User Rules（只写非显然信息、不复述代码、不留注释掉的旧代码）。
- 本项目的分节横幅（`# ==== 日志管理 ====`）是 7000 行单文件唯一的导航，必须保留。
- 原子落盘 / 路径穿越 / 编码 / 线程 / 平台差异这类容易踩坑处的说明必须保留。

## 上传 / 下载必须遵守

- **有两条上传路径，改一处必须同步另一处**：
  - `_make_upload_middleware`：`application/octet-stream`，网页前端实际走这条（流式直写磁盘）。
  - `upload_file`：`multipart/form-data`，FastAPI 会先把整个请求体缓冲完才调用该函数。
- 所有文件读写前必须过 `_sanitize_filename` / `_resolve_safe_path`，禁止直接拼路径。
- 文件名冲突用 `_unique_filepath`；工作目录只允许平铺文件，不支持子目录。
- **上传必须原子落盘**：先 `_make_part_path()` 写临时文件（隐藏名 `.czt-upload-*.part`，不会出现在文件列表），成功后 `_commit_part_file()` 在锁内取名并 `os.replace` 改名；任何异常路径都要 `_discard_part_file()` 清理。新增上传入口必须复用这套 helper，不要直接 `aiofiles.open(最终路径)`。
- **新增上传 / 下载入口必须复用上面的原子落盘 helper**，并沿用现有的单文件上限检查（`max_file_size`）。不需要按设备累计配额或限流。
- `/preview` 的内联渲染必须按「同网段安全与健壮性底线」收口：可执行类型强制 `attachment` + `nosniff`。

## UI 原则（作者明确要求，优先级高于「美观」）

**信息密度优先。** 在有限空间里放更多内容、展示更多信息。留白是成本，不是品味。AI 的默认审美（大 padding、独立卡片、说明性副标题、居中留白）在本项目里是错的，冲突时一律以本节为准。

**能不显示就不显示**——新增任何控件前依次尝试：

1. 合并进已有的一行（先想「加一列」，不要「新起一行」）
2. 降级到非 UI 位置：低频操作 → 托盘菜单 `TrayIcon._make_menu` 或右键菜单；一次性结果 → 状态栏或日志区；参数配置 → 设置页，不要出现在主页
3. 干脆不显示：日志里已有、或能从其他字段推导的，不要重复展示（端口号已在状态栏，设置页就不必再显示一次）
4. 用 tooltip / placeholder 替代说明文字

四条都不成立，才允许新增可见控件。

**间距沿用现有值，禁止发明新数值**：

- 页面外边距 `padx=16`；卡片内左右 `padx=14`
- 卡片之间 `pady=(0, 8)`；卡片内行间 `pady=(0, 2)` ~ `(0, 6)`
- 同行元素横向 `padx=(0, 4)` ~ `(0, 8)`
- `padx/pady >= 12` 的「呼吸空间」视为违规（页面外边距、分隔线两侧除外）
- 禁止用空 `CTkFrame` 占位造间距

**字号与尺寸沿用现有值**：页面标题 18-20 / 卡片标题 13 bold / 正文 12-13 / 元信息 10-11；按钮高度主操作 34、次操作 26；圆角统一 `corner_radius=4`。窗口基准 `760x680`（最小 `680x560`），新增内容不得在这个尺寸下撑出滚动条或被裁切。

**验收**：760x680 下主页首屏无横向滚动条、无裁切；每新增一个控件都要能回答「不显示它会丢失什么信息」，答不出来就删掉。本节无法脚本验证，只能靠自查 + 作者肉眼验收。

**网页端面向陌生用户，桌面端面向作者本人。** 上面的信息密度原则对两端都成立，网页端额外要求：

- **首次打开就能用**：陌生用户第一次打开网页，不知道这是干什么的、手机怎么连。首屏要能自解释（一句话说明用途与用法），不靠读 README。
- 出错必须给一句人话，不要只抛 `413` / `507` / `500`。用户看不懂状态码，只会觉得「软件坏了」。
- 保持移动优先：现有 430x900 截图是基线，新增内容不得撑出横向滚动。
- 同网段是共享空间：设备昵称、聊天、文件本来就对同网段所有人可见，这是产品设计，不要为了「隐私」做隐藏。

## GUI 约定

- 后台线程禁止直接操作 Tk 控件，一律 `self.root.after(0, ...)`。
- 托盘菜单由 `TrayIcon._make_menu` 统一生成，改完调用 `update_menu()`。
- 日志统一走 `logger.append(msg, level)`，不要 `print`。
- **聊天页里纯布局容器一律用 `_LayoutFrame`（原生 `tk.Frame` 子类），不要用 `fg_color="transparent"` 的 `CTkFrame`**：CTkFrame 单个创建约 1.6ms、原生 0.05ms，几百条消息时首屏与滚动重绘成本差一个数量级。`_LayoutFrame` 传的是主题色元组（`self.CHAT_BG` / `self.BG_CARD`），它自己注册了 `AppearanceModeTracker` 会跟住深浅色切换，不要手动 `configure(bg=...)`。真正需要圆角、边框、hover 的容器仍用 `CTkFrame`。
- `wm attributes -alpha` 只要执行过一次，窗口就永久带上 `WS_EX_LAYERED`（设回 `1.0` 也不摘），分层窗口拖动/滚动会留下拖影。任何把 `alpha` 设回 `1.0` 的地方（`_reveal_main_window`、`TrayIcon._restore_window`）后面都必须紧跟 `_clear_layered_style(root)`，新增显示窗口的入口同样要补。

## 依赖

- 新增第三方依赖前先询问作者。确认后同步更新 `requirements.txt`，并在 `tools/release.py` 的 PyInstaller 参数里补 `--hidden-import` / `--add-data`。
- 运行环境是仓库内的 `.venv`，系统 Python 可能没装依赖，命令行请用 `.\.venv\Scripts\python.exe`。
- 前端静态资源放在 `static/`，由 `_resolve_static_dir()` 定位后挂到 `/static`（兼容 `_MEIPASS`）。**首页禁止从外部 CDN 加载任何东西**：开热点无外网时页面和 PDF 缩略图必须照常可用。pdf.js 已本地化在 `static/pdf/`，不要改回 `cdnjs`。
- 改网页端只动 `static/index.html`；它已被 `--add-data {STATIC_DIR};static` 整目录带进 exe，无需在打包参数里单独加文件。`smoke_test.py` 的「首页可访问」「首页不依赖外网」「轮询间隔注入」三条断言会覆盖它。

## 每次改完必须验证

```powershell
.\.venv\Scripts\python.exe -m py_compile chuanzhitiao.py tools\release.py tools\capture_previews.py
.\.venv\Scripts\python.exe tools\smoke_test.py
```

- `smoke_test.py` 会真实起 uvicorn 并跑：首页与「不依赖外网」、网页轮询间隔注入、本地 pdf.js 资源、状态、两条上传路径、同名改名、下载、预览、缩略图、视图、纸条、删除、路径穿越、超限拒绝、打包下载、原子落盘、中断上传清理、并发同名上传、端口顺延、外部 socket 交给 uvicorn、配置原子写与聊天落库、旧聊天记录迁移到 SQLite、损坏 JSON 备份、关闭服务。
- 它全程使用临时目录，不会改动仓库里的 `data/`。
- 目前没有 `[KNOWN]` 项；若以后发现新的已知问题，用 `known_issue=True` 标记，修好后必须改成硬断言。
- 阶段二开始改造后，`smoke_test.py` 必须补一条安全断言：`/preview` 对 `text/html` / `image/svg+xml` 不返回可内联执行的响应（应为 `attachment` + `nosniff`）。**已由「可执行类型预览强制下载」覆盖**，不要退回成内联渲染。其余安全断言（口令、配额、限流、反代头）本项目不做，不要加。
- **改动了 GUI 时必须额外自查 UI 原则**：新增控件是否可合并/降级/省略、间距是否沿用基准值、`760x680` 下是否被撑出滚动条。这类问题脚本查不出来，只能人工看。

## 发布

- 版本号由 `tools/release.py` 自动判定，不要手改 `version.txt`。
- 版本号语义（作者定的，比 SemVer 严，别自称严格 SemVer）：
  - **major**：破坏性变更（新旧客户端无法互通 / 配置不兼容），或重大架构里程碑（即使兼容也算）。
  - **minor**：新增独立完整功能模块，向下兼容。
  - **patch**：bug 修复、性能优化、原有功能配套增强、UI 微调。
- 判定只看提交信息：major 认 `BREAKING CHANGE` / `不兼容` / `破坏性` / `里程碑` / `[major]` / `feat!:`；minor 认 `[minor]` / `新模块` / `独立模块`；**其余一律 patch，`feat:` 与「新增」不再自动升 minor**（否则配套增强会把次版本号烧光）。
- 判定为 patch 但存在疑似新功能的提交时，确认环节会提示并允许输入 `m` 改按 minor；`--yes` 与 `--dry-run` 不会询问，需改用 `--bump minor`。
- 版本号只能单调递增，不要为了「降回低位」把已发布的大版本改小，否则老客户端会判定为无新版本而收不到更新。
- 发布前先 `python tools\release.py --dry-run` 看版本号，确认后再执行 `python tools\release.py`（脚本也会在打包前要求回车确认）。
- `update.json` 与 `version.txt` 由脚本自动维护并推送。
- README 预览图由脚本自动维护：发布前 `tools/capture_previews.py` 会启动主窗口、切页截图并覆盖 `pic/picN.PNG`（用临时配置目录，不碰仓库里的 `data/`），随后 `tools/release.py` 按 `pic/` 目录同步 `<!-- preview:start -->` 与 `<!-- preview:end -->` 之间的行。**不要再手动截图或手删旧图**；改了 GUI 只需跑一次发布流程。
- 发布产物面向陌生用户，README 与 Release 说明要写清：Windows only（若未扩平台）、首次运行会有防火墙提示、数据只在本机。

### 发版脚本怎么维护（通用核心 + 项目配置）

- `tools/release.py` 是**生成产物，不要手改**：通用逻辑唯一一份在项目同级的 `_shared/release/core.py`（`../_shared/release/core.py`），项目差异全在 `tools/release.toml`（应用名 / 入口脚本 / 图标 / 产物名 / Gitee 与 GitHub 仓库 / 打包资源 / 体积上下限 / 预览图文案）。
- **改发版流程**：改 `core.py` → 在项目同级的 `_shared/release` 目录（`../_shared/release`）执行 `python sync.py`（`--only chuanzhitiao` 只同步本项目，`--check` 只检查是否落后、不写文件）→ 同步后跑 `tools\release.py --dry-run` 确认版本与计划。
- **只改本项目配置**（换图标、换仓库名、加打包资源）：只改 `tools/release.toml`，不用碰 `release.py`。
- **新项目接入**：`projects.txt` 加一行目录名 → 按 `release.toml.example` 写 `tools/release.toml` → `python sync.py --only <名字>`。
- `release.py` 与 `sync.py` 只用标准库，需要 Python 3.11+（`tomllib` 读 toml）。
