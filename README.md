# 传纸条 · 局域网快传

> 扫码即传的局域网文件传输工具 · 作者：咸鱼网友（xianyuwangyou）

主机启动服务，其他设备扫描二维码或浏览器打开网址即可在同一局域网内快速上传/下载文件。

![预览](pic/pic1.PNG)
![预览](pic/pic2.PNG)
![预览](pic/pic3.PNG)

## 使用

**源码运行：**
```bash
pip install -r requirements.txt
python filetransfer.py
```

**直接运行：** 下载 [Releases](https://gitee.com/xianyuwangyou/file-transfer/releases) 中的可执行文件。

## 特性

- FastAPI + uvicorn，低延迟
- 桌面 GUI 实时日志，支持拖拽/批量上传、打包下载
- 手机端仅需浏览器，扫码即连

## 要求

- Python 3.10+
- 设备需在同一局域网，防火墙放行对应端口

## 许可证

GPL v3.0 — 参见 [LICENSE](LICENSE)