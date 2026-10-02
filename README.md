# 局域网文件传输工具

这是一个使用 Python + FastAPI 开发的局域网文件传输工具，允许电脑和其他设备（手机、平板等）之间通过浏览器建立连接并快速传输文件。

## 预览图

### 主界面
![主界面](pic/screen1.PNG)

### 网页端界面
![网页端界面](pic/screen2.PNG)
![网页端界面](pic/screen3.PNG)
![网页端界面](pic/screen4.PNG)

## 特性

- 🚀 基于 FastAPI 构建，性能优异
- 📱 手机扫描 QR 码即可连接
- 📤 支持拖拽上传、批量上传
- 📥 支持单个下载、打包下载
- 🔧 配置通过命令行或配置文件管理
- 💻 服务端配置，客户端仅用于文件传输

## 使用方法

### 方法一：下载已打包好的可执行文件
直接下载已打包好的可执行文件运行 [前往下载页](https://gitee.com/xianyuwangyou/file-transfer/releases)

### 方法二：源码运行

1. 克隆仓库
2. 安装依赖：`pip install -r requirements.txt`
3. 运行程序：

**直接双击运行（推荐）：**
```bash
启动.bat
```

**命令行运行：**
```bash
# 使用默认配置（端口8000，保存目录见config.json）
python main.py

# 指定保存目录
python main.py --dir "E:\下载"

# 指定端口
python main.py --port 9000

# 同时指定目录和端口
python main.py --dir "E:\下载" --port 9000

# 查看帮助
python main.py --help
```

## 配置说明

### 配置文件
配置文件 `config.json` 存储在服务端（电脑端），包含以下设置：
```json
{
  "save_directory": "E:\\下载",
  "fixed_port_enabled": false,
  "fixed_port": 8000
}
```

### 命令行参数
启动时可通过命令行参数覆盖配置文件：
- `--dir`: 指定文件保存目录
- `--port`: 指定服务端口

### 架构说明
- **服务端（电脑端）**：负责配置管理、文件存储、服务运行
- **客户端（网页端）**：仅用于文件上传/下载，不包含设置功能

## 注意事项
- 配置文件使用明文 JSON 存储，请勿泄露敏感信息
- 确保电脑和待连接设备在同一个局域网中
- 请允许此应用通过防火墙
- 默认端口为 8000，可自行指定未占用端口
- 文件大小限制为 500MB

## 许可证

本项目采用 GNU General Public License v3.0 开源许可证。详情请参见 [LICENSE](LICENSE) 文件。