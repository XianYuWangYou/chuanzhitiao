# 传纸条 · 局域网快传

> 扫码即传的局域网快传工具 · 作者：咸鱼网友（xianyuwangyou）

主机启动服务，其他设备扫描二维码或浏览器打开网址即可在同一局域网内快速上传/下载文件。

<!-- preview:start -->
![预览](pic/pic1.PNG)
![预览](pic/pic2.PNG)
![预览](pic/pic3.PNG)
<!-- preview:end -->

## 使用

**源码运行：**
```bash
pip install -r requirements.txt
python chuanzhitiao.py
```

**直接运行：** 下载 [Releases](https://gitee.com/xianyuwangyou/chuanzhitiao/releases) 中的可执行文件。

## 特性

- 所有传输都在聊天框里：文字、图片、文件都作为消息出现，随时回看、随时下载
- 一次多选发送的多个文件在聊天框里合成一张合集卡片，可展开查看缩略图、逐个「打开/另存为」，也可一键「另存全部」到指定目录；点缩略图能在窗口内直接看大图
- 桌面端只保留一个按钮：输入框为空时显示「＋」，点一下就选文件；输入文字后自动变成发送按钮；文件也可直接拖进窗口或按 Ctrl+V 粘贴截图，同样按批次合成同一张卡片
- 聊天交互对齐主流聊天软件：Enter 发送、Shift+Enter 换行、输入框随内容自适应长高；连续消息自动合并、间隔较久插入时间分隔条；单张图片直接在气泡内预览，长文本默认折叠可展开，桌面端通过右键菜单复制、另存
- 桌面端只有「纸条 / 设置 / 日志」三页；纸条页从上到下依次是消息区、输入区、二维码与访问地址，三者左右边界对齐，热点开关留在左侧栏底部
- 手机端仅需浏览器，扫码即连，网页端只有「聊天 + 文件列表」两页；聊天页同样按批次合成卡片（缩略图可点开预览），文件列表按批次分组，可整组打包下载，不会混进历史老文件
- 工作目录只当缓存用，可设置容量上限（MB / GB），超限后从最旧的文件开始清理，填 0 则完全不清理；该上限同时作为单文件上传上限
- FastAPI + uvicorn，低延迟；打包下载、图片预览、PDF 预览全部本地化，无外网也能用

## 要求

- Python 3.10+
- 设备需在同一局域网，防火墙放行对应端口

## 发布

版本号由脚本自动判定，无需手动指定。双击 `release.bat`（或 `python tools\release.py`）即可完成
「判定版本 → 打包 → 上传 Gitee → 清理旧版本 → 更新清单 → 推送」全流程。

```bash
python tools\release.py                 # 全自动发布（推荐）
python tools\release.py --dry-run       # 只查看本次会用哪个版本号
python tools\release.py --pack-only     # 只打包，不上传（产物在 output 目录）
python tools\release.py --bump minor    # 强制按指定类型递增
python tools\release.py --no-build      # 不打包，直接发布 output 目录中已有的 exe
python tools\release.py --yes           # 跳过版本号确认（自动化场景）
```

发布前脚本会先打印自动判定的版本号并等待确认（直接回车即确认），确认后才开始打包上传。

版本递增规则依据上次发布以来的提交记录：

| 提交内容 | 递增 |
|---|---|
| 含 `BREAKING CHANGE`、`不兼容`、`破坏性`、`feat!:` | major |
| 以 `feat:` 开头，或含 `新功能`、`新增` | minor |
| 其余（修复类提交或没有新提交） | patch |

首次发布需准备 Gitee 私人令牌（「设置 → 私人令牌」，勾选 projects 权限），
脚本会提示输入并保存到 `.gitee_token`（已加入 `.gitignore`）。

每次发布后仓库只保留最新一个 Release，客户端通过根目录的 `update.json` 清单检查更新，
该清单记录版本号、下载地址与 SHA256，客户端下载完成后会做哈希校验。

## 许可证

GPL v3.0 — 参见 [LICENSE](LICENSE)