# 传纸条 · 局域网快传

> 扫码即传的局域网快传工具 · 作者：咸鱼网友（xianyuwangyou）

在电脑上启动，其他设备扫码或浏览器打开网址，即可在同一局域网内收发文字、图片与文件。

<!-- preview:start -->
![预览](pic/pic1.PNG)
![预览](pic/pic2.PNG)
![预览](pic/pic3.PNG)
![预览](pic/pic4.PNG)
![预览](pic/pic5.PNG)
![预览](pic/pic6.PNG)
![预览](pic/pic7.PNG)
<!-- preview:end -->

## 下载与运行

- **直接使用**：下载 [Releases](https://gitee.com/xianyuwangyou/chuanzhitiao/releases) 中的 exe，双击即用，仅支持 Windows 10/11，无需安装 Python
- **GitHub 镜像**：[GitHub Releases](https://github.com/XianYuWangYou/chuanzhitiao/releases) 与 Gitee 同步，Gitee 打不开时可用（国内速度较慢）
- **源码运行**：需 Python 3.10+

```bash
pip install -r requirements.txt
python chuanzhitiao.py
```

## 特性

- 所有传输都在聊天框里：文字、图片、文件都是消息，可回看、随时下载；多选发送的文件合成一张合集卡片，可展开预览、逐个打开或另存，也可一键另存全部
- 支持拖拽文件进窗口、Ctrl+V 粘贴截图发送；Enter 发送、Shift+Enter 换行，输入框随内容自适应长高
- 手机端只需浏览器，扫码即连：聊天页同样按批次合成卡片，文件列表按批次分组，可整组打包下载
- 工作目录只当缓存：可设置容量上限（MB / GB），超限从最旧的文件开始清理，填 0 则完全不清理；该上限同时作为单文件上传上限
- 打包下载、图片与 PDF 预览全部本地化，开热点无外网也能用

## 首次运行

- 首次启动 Windows 会弹出防火墙提示，勾选「专用网络」后点「允许访问」；若误点取消，左侧栏会出现黄色提示，点「修复」自动放行（需一次管理员确认）
- 手机需连到与电脑相同的 Wi-Fi（没有路由器时可用程序内置热点），再扫左侧二维码或手动输入地址
- exe 未签名，SmartScreen / 杀软可能拦截，属正常现象：点「更多信息 → 仍要运行」
- 聊天记录、传输文件与设置只保存在本机 exe 同级的 `data/` 目录，除检查更新外不联网

## 数据与隐私

所有数据都在运行程序的那台电脑上：`data/` 里是聊天与传输历史（`chat.db`）、设备昵称头像、设置项与文件缓存，删掉这个目录等于清空本机数据。软件不上报、不埋点、不收集任何信息；作者既不提供存储服务，也不对使用者传输的内容负责。

## 许可证

GPL v3.0 — 参见 [LICENSE](LICENSE)