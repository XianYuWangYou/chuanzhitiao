# 传纸条 · 项目规则（给 AI 的护栏）

## 协作流程（最高优先级）

- **用户提出想法时，不要直接动手执行。** 先研判再给结论，由作者决定是否落地。
- 研判流程：联网搜索同类问题 / 最佳实践 → 结合本项目现状（架构、约定、UI 原则、已有功能）综合评估 → 给出明确结论。
- 结论必须说清：是否可行、有没有更优的替代方案、潜在风险或对现有结构的影响、投入产出比。
- 只有作者明确确认「做」之后，才开始改代码；作者否定或未表态时，停在结论，不要自作主张落地。
- 例外：明确的 bug 修复、补漏、或作者已在上下文里反复确认过方向的延续性改动，可直接执行。

## 项目定位

- 个人自用的局域网文件快传小工具：Windows 桌面端（CustomTkinter）+ 内嵌网页端（手机浏览器）。
- 使用者只有作者本人，设备都在同一局域网且可信。**不要**主动加鉴权、访问口令、HTTPS、CSP、限流等安全加固——投入产出比不成立。
- 只跑 Windows。代码里的 `darwin` / `linux` / `ifconfig` / `xdg-open` 分支属于历史残留，不要基于它们做跨平台设计。

## 目录结构

```
chuanzhitiao.py        Python 全部逻辑（GUI + FastAPI + 托盘 + 网络）
app_icon.ico           窗口图标 / 打包图标
app_icon.psd           图标设计源文件，gitignore，不参与打包
version.txt            版本号唯一来源，打包进 exe
update.json            发布清单，入库，客户端按 raw URL 拉取
requirements.txt
LICENSE  README.md
release.bat            双击发版入口（调用 tools\release.py）
.gitee_token           Gitee 私人令牌，gitignore，由 tools\release.py 读写
static/                网页端静态资源，整体打进 exe 并挂到 /static
  index.html           网页端唯一页面（HTML + CSS + JS 全在里面）
  pdf/                 本地化 pdf.js，禁止改回 CDN
pic/                   README 预览图，由 tools/capture_previews.py 生成
tools/                 辅助脚本，不参与运行时
  release.py           打包 + 发布
  capture_previews.py  自动截图
  smoke_test.py        冒烟测试
config.json            运行时配置，gitignore，首次运行生成
chat_history.json      聊天记录，gitignore，首次运行生成
devices.json           设备昵称 / 头像标记（按来源 IP 键控），gitignore，首次运行生成
device_avatar_*.png    手机端上传的设备头像（文件名是 IP 的哈希），gitignore
host_avatar.png        本机头像，gitignore
work/                  默认工作目录（传输文件缓存），gitignore，可随时清空
output/  build/        打包产物与中间缓存，gitignore，可随时删
```

- 顶层只放「应用入口 + 随包资源 + 仓库级元数据」。新增脚本进 `tools/`，新增网页资源进 `static/`，新增预览图进 `pic/`。
- **不要新增顶层目录**（`src/`、`docs/`、`assets/` 之类）：项目小到多一层目录就是净负担。
- 运行时文件 `config.json` / `chat_history.json` / `devices.json` / 头像 PNG 始终与程序同级（打包后是 exe 目录），不要挪进子目录。
- **四个 JSON 不要合并**，它们生命周期完全不同：
  - `config.json`：本机设置，每次改设置整体重写，gitignore。
  - `chat_history.json`：聊天数据，每条消息整体重写、可单独清空，gitignore。
  - `devices.json`：设备昵称与头像标记，按来源 IP 键控，清头像不影响聊天与设置，gitignore。
  - `update.json`：发布清单，必须留在仓库根目录供客户端拉取，只在发版时由 `tools/release.py` 改写。
  合并会把设置写入与聊天写入绑在一起（一次聊天重写整份设置，一次改设置重写整份聊天），还会让「清空聊天」和配置互相拖累。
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
- `config.json` / `chat_history.json` / `devices.json` 与程序同级，明文 JSON；改配置项必须走 `ConfigManager`，不要直接改文件。四份 JSON 各司其职，不要合并（理由见「目录结构」）。
- **运行时 JSON 一律用 `_atomic_write_json()` 落盘**（写 `.tmp` 再 `os.replace`），不要直接 `open(path, 'w')` 覆盖：写一半崩溃会留下半截文件，下次加载失败只能回退成默认值或空数据。加载失败时 `_backup_corrupt_file()` 会把原文件改名为 `*.corrupt.json` 留档，不要改成静默丢弃。
- 新增设置项的标准动作：`_default_config()` 加默认值 → 加 property（getter+setter，setter 里 `save()`）→ 设置页加控件。
- 单实例由 `_acquire_single_instance()`（Windows 命名互斥体）保证；第二次启动会调 `_activate_existing_window()` 把已有窗口拉回前台后退出。不要删除这段，否则两个实例会抢同一个端口和同一个工作目录。

## 注释

- **只在非显然处写注释**：解释「为什么这么做」「有什么坑」「不这么写会怎样」。
- 不要写：
  - 复述代码的注释（`# 保存配置`、`"""获取文件列表"""`）
  - 装饰性分隔线、变更日志式注释（`# 2024-05-01 改成 xxx`）
  - 函数名 / 参数名 / 类型标注已经说清的内容
  - 注释掉的旧代码（直接删，git 里有历史）
- 保留：文件级 docstring（只写入口与不可见约定）、单文件里的分节横幅（`# ==== 日志管理 ====`，7000 行单文件唯一的导航）、涉及原子落盘 / 路径穿越 / 编码 / 线程 / 平台差异这类容易踩坑处的说明。
- 一行能说清的不要写成一段；docstring 超过 2 行时必须确实含非显然信息，否则压成一行或删掉。

## 上传 / 下载必须遵守

- **有两条上传路径，改一处必须同步另一处**：
  - `_make_upload_middleware`：`application/octet-stream`，网页前端实际走这条（流式直写磁盘）。
  - `upload_file`：`multipart/form-data`，FastAPI 会先把整个请求体缓冲完才调用该函数。
- 所有文件读写前必须过 `_sanitize_filename` / `_resolve_safe_path`，禁止直接拼路径。
- 文件名冲突用 `_unique_filepath`；工作目录只允许平铺文件，不支持子目录。
- **上传必须原子落盘**：先 `_make_part_path()` 写临时文件（隐藏名 `.czt-upload-*.part`，不会出现在文件列表），成功后 `_commit_part_file()` 在锁内取名并 `os.replace` 改名；任何异常路径都要 `_discard_part_file()` 清理。新增上传入口必须复用这套 helper，不要直接 `aiofiles.open(最终路径)`。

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

- `smoke_test.py` 会真实起 uvicorn 并跑：首页与「不依赖外网」、网页轮询间隔注入、本地 pdf.js 资源、状态、两条上传路径、同名改名、下载、预览、缩略图、视图、纸条、删除、路径穿越、超限拒绝、打包下载、原子落盘、中断上传清理、并发同名上传、端口顺延、外部 socket 交给 uvicorn、配置/聊天原子写、损坏 JSON 备份、关闭服务。
- 它全程使用临时目录，不会改动仓库里的 `config.json` / `chat_history.json` / `devices.json`。
- 目前没有 `[KNOWN]` 项；若以后发现新的已知问题，用 `known_issue=True` 标记，修好后必须改成硬断言。
- **改动了 GUI 时必须额外自查 UI 原则**：新增控件是否可合并/降级/省略、间距是否沿用基准值、`760x680` 下是否被撑出滚动条。这类问题脚本查不出来，只能人工看。

## 发布

- 版本号由 `tools/release.py` 自动判定，不要手改 `version.txt`。
- 发布前先 `python tools\release.py --dry-run` 看版本号，确认后再执行 `python tools\release.py`（脚本也会在打包前要求回车确认）。
- `update.json` 与 `version.txt` 由脚本自动维护并推送。
- README 预览图由脚本自动维护：发布前 `tools/capture_previews.py` 会启动主窗口、切页截图并覆盖 `pic/picN.PNG`（用临时配置目录，不碰仓库里的 `config.json`），随后 `tools/release.py` 按 `pic/` 目录同步 `<!-- preview:start -->` 与 `<!-- preview:end -->` 之间的行。**不要再手动截图或手删旧图**；改了 GUI 只需跑一次发布流程。