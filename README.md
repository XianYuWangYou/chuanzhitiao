# 局域网文件传输

电脑启动服务，手机扫描二维码即可在同一局域网内快速上传/下载文件。

![预览](pic/screen1.PNG)

## 使用

**源码运行：**
```bash
pip install -r requirements.txt
python main.py                     # 默认
python main.py --dir "E:\下载"     # 指定保存目录
python main.py --port 9000         # 指定端口
```

**打包运行：** 下载 [Releases](https://gitee.com/xianyuwangyou/file-transfer/releases) 中的可执行文件。

## 特性

- FastAPI + uvicorn，低延迟
- ASGI 中间件零临时拷贝直传，边收边落盘
- 桌面 GUI 实时日志，支持拖拽/批量上传、打包下载
- 手机端仅需浏览器，扫码即连

## 要求

- Python 3.10+
- 设备需在同一局域网，防火墙放行对应端口

## 许可证

GPL v3.0 — 参见 [LICENSE](LICENSE)