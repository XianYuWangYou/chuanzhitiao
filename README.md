# 局域网文件传输工具

这是一个使用Python和Qt开发的跨平台文件传输工具，允许电脑和其他设备之间通过https建立连接并传输文件。

## 预览图

### 主界面
![主界面](pic/screen1.PNG)

### 网页端界面
![网页端界面](pic/screen2.PNG)
![网页端界面](pic/screen3.PNG)
![网页端界面](pic/screen4.PNG)

## 使用方法
### 一、下载已打包好的可执行文件直接运行 [前往下载页](https://gitee.com/xianyuwangyou/file-transfer/releases)

### 二、源码运行
1. 克隆仓库
2. 安装依赖 pip install -r requirements.txt
3. 运行 python FileTransfer.py

## 注意事项
- 配置文件使用AES加密保护用户隐私，存储在软件根目录，密钥存储在同目录 `.key` 文件中，不要删除这2个文件。
- 确保电脑和待连接在同一个网络中
- 请允许此应用通过防火墙
- 默认端口随机，可自行指定未占用端口

## 许可证

本项目采用 GNU General Public License v3.0 开源许可证。详情请参见 [LICENSE](LICENSE) 文件。