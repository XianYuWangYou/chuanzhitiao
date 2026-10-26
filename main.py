"""
局域网文件传输工具 - 重构版
使用 FastAPI + 现代 Web 技术栈
功能更简洁、性能更好、代码更易维护
"""

import os
import sys
import re
import shutil
import signal
import socket
import tempfile
import zipfile
import asyncio
import time
import json
import argparse
import threading
import subprocess
from pathlib import Path
import urllib.parse
from urllib.parse import quote
from datetime import datetime
from contextlib import asynccontextmanager

import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import uvicorn
from fastapi import FastAPI, UploadFile, File, HTTPException, Request, BackgroundTasks
from fastapi.responses import HTMLResponse, FileResponse
import aiofiles
import qrcode

MAX_FILE_SIZE = 500 * 1024 * 1024  # 500MB

# ============================================================
# 日志管理
# ============================================================

class Logger:
    """线程安全的日志管理器"""
    
    def __init__(self):
        self.root = None
        self.log_text = None
        self.status_label = None
        self.log_lines = []
    
    def set_ui(self, root, log_text, status_label):
        """绑定UI组件"""
        self.root = root
        self.log_text = log_text
        self.status_label = status_label
    
    def append(self, message, level="INFO"):
        """追加日志（线程安全）"""
        def _do():
            timestamp = time.strftime("%H:%M:%S")
            self.log_text.config(state=tk.NORMAL)
            self.log_text.insert(tk.END, f"[{timestamp}] ", "TIME")
            self.log_text.insert(tk.END, f"[{level}] ", level)
            self.log_text.insert(tk.END, f"{message}\n", level)
            self.log_text.see(tk.END)
            self.log_text.config(state=tk.DISABLED)
            
            if self.status_label:
                self.status_label.config(text=message[:60])
            
            self.log_lines.append((timestamp, level, message))
        
        if self.root is None:
            print(f"[{level}] {message}")
            return
        
        if threading.current_thread() is threading.main_thread():
            _do()
        else:
            self.root.after(0, _do)

logger = Logger()

# ============================================================
# 配置管理 - 简化版，不再使用加密
# ============================================================

class ConfigManager:
    """简化的配置管理器，使用明文JSON存储"""
    
    def __init__(self, config_file: str = None):
        if config_file is None:
            # 使用可执行文件所在目录作为配置文件路径
            if getattr(sys, 'frozen', False):
                # 打包后的 EXE
                base_dir = Path(sys.executable).parent
            else:
                # 开发环境
                base_dir = Path(__file__).parent
            self.config_file = base_dir / "config.json"
        else:
            self.config_file = Path(config_file)
        self.config = self._load_config()
    
    def _load_config(self) -> dict:
        """加载配置文件"""
        if self.config_file.exists():
            try:
                with open(self.config_file, 'r', encoding='utf-8') as f:
                    return json.load(f)
            except Exception as e:
                logger.append(f"加载配置文件出错: {e}", "ERROR")
        return self._default_config()
    
    def _default_config(self) -> dict:
        """返回默认配置"""
        return {
            "save_directory": str(Path.home() / "Downloads" / "FileTransfer"),
            "fixed_port_enabled": False,
            "fixed_port": 8000
        }
    
    def save(self):
        """保存配置"""
        try:
            with open(self.config_file, 'w', encoding='utf-8') as f:
                json.dump(self.config, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.append(f"保存配置文件出错: {e}", "ERROR")
    
    @property
    def save_directory(self) -> str:
        return self.config.get("save_directory", str(Path.home() / "Downloads" / "FileTransfer"))
    
    @save_directory.setter
    def save_directory(self, value: str):
        self.config["save_directory"] = value
        self.save()
    
    @property
    def fixed_port_enabled(self) -> bool:
        return self.config.get("fixed_port_enabled", False)
    
    @fixed_port_enabled.setter
    def fixed_port_enabled(self, value: bool):
        self.config["fixed_port_enabled"] = value
        self.save()
    
    @property
    def fixed_port(self) -> int:
        port = self.config.get("fixed_port", 8000)
        if not (1 <= port <= 65535):
            return 8000
        return port
    
    @fixed_port.setter
    def fixed_port(self, value: int):
        if 1 <= value <= 65535:
            self.config["fixed_port"] = value
            self.save()

# ============================================================
# 全局状态管理
# ============================================================

class AppState:
    """应用状态管理"""
    
    def __init__(self):
        self._lock = threading.Lock()
        self.device_last_seen: dict[str, float] = {}  # ip -> timestamp
        self.config = ConfigManager()
        self._ensure_save_directory()
    
    @property
    def save_directory(self) -> str:
        """动态获取工作目录，确保始终使用最新配置"""
        return self.config.save_directory
    
    @save_directory.setter
    def save_directory(self, value: str):
        """设置工作目录时同步更新配置"""
        self.config.save_directory = value
    
    def _ensure_save_directory(self):
        """确保工作目录存在，并检查权限"""
        save_dir = self.save_directory
        try:
            os.makedirs(save_dir, exist_ok=True)
            test_file = os.path.join(save_dir, ".write_test")
            with open(test_file, 'w') as f:
                f.write("test")
            os.remove(test_file)
            logger.append(f"工作目录已就绪: {save_dir}", "INFO")
        except PermissionError:
            logger.append(f"工作目录 {save_dir} 没有写入权限，使用默认目录", "WARN")
            fallback_dir = str(Path.home() / "Downloads" / "FileTransfer")
            self.config.save_directory = fallback_dir
            os.makedirs(fallback_dir, exist_ok=True)
        except Exception as e:
            logger.append(f"创建工作目录失败: {e}，使用默认目录", "ERROR")
            fallback_dir = str(Path.home() / "FileTransfer")
            self.config.save_directory = fallback_dir
            os.makedirs(fallback_dir, exist_ok=True)
    
    def clear_files(self):
        """清空工作目录中的所有文件"""
        save_dir = self.save_directory
        if os.path.exists(save_dir):
            for f in os.listdir(save_dir):
                filepath = os.path.join(save_dir, f)
                if os.path.isfile(filepath) and not f.startswith('.'):
                    os.remove(filepath)
    
    def update_device_seen(self, ip: str):
        """更新设备最后在线时间（线程安全）"""
        with self._lock:
            self.device_last_seen[ip] = time.time()
    
    def get_connected_devices(self) -> list[str]:
        """获取当前连接的设备列表（6秒内有心跳的设备，线程安全）"""
        current_time = time.time()
        with self._lock:
            return [
                ip for ip, last_seen in self.device_last_seen.items()
                if current_time - last_seen < 6
            ]
    
    def cleanup_stale_devices(self):
        """清理超时设备（线程安全）"""
        current_time = time.time()
        with self._lock:
            stale_devices = [
                ip for ip, last_seen in self.device_last_seen.items()
                if current_time - last_seen >= 6
            ]
            for ip in stale_devices:
                del self.device_last_seen[ip]

# ============================================================
# FastAPI 应用
# ============================================================

app_state = AppState()

def _make_upload_middleware(app):
    """ASGI 中间件：将 /upload 的请求体直接流式写入磁盘，实现零临时拷贝。
    前端使用 application/octet-stream 直传时触发；multipart/form-data 走原 endpoint。"""
    
    async def middleware(scope, receive, send):
        if scope["type"] != "http" or scope.get("path") != "/upload":
            await app(scope, receive, send)
            return
        
        headers = dict((k.decode(), v.decode()) for k, v in scope.get("headers", []))
        ct = headers.get("content-type", "")
        if "application/octet-stream" not in ct:
            await app(scope, receive, send)
            return
        
        save_dir = app_state.save_directory
        real_save_dir = os.path.realpath(save_dir)
        os.makedirs(save_dir, exist_ok=True)
        
        qs = scope.get("query_string", b"").decode("utf-8")
        params = dict(urllib.parse.parse_qsl(qs))
        filename_raw = params.get("filename", "")
        total_size = int(params.get("size", "0"))
        
        if not filename_raw:
            await _json_response(send, 400, {"detail": "缺少 filename 参数"})
            return
        
        filename = _sanitize_filename(filename_raw)
        filepath = os.path.realpath(os.path.join(save_dir, filename))
        
        if not filepath.startswith(real_save_dir + os.sep) and filepath != real_save_dir:
            await _json_response(send, 403, {"detail": "非法的文件路径"})
            return
        
        if os.path.exists(filepath):
            name, ext = Path(filename).stem, Path(filename).suffix
            counter = 1
            while True:
                candidate = f"{name}_{counter}{ext}"
                candidate_path = os.path.join(save_dir, candidate)
                if not os.path.exists(candidate_path):
                    filename = candidate
                    filepath = candidate_path
                    break
                counter += 1
        
        received = 0
        last_log_mb = [0]
        first_chunk = True
        
        try:
            async with aiofiles.open(filepath, "wb") as out_f:
                while True:
                    message = await receive()
                    if message.get("type") != "http.request":
                        continue
                    
                    body = message.get("body", b"")
                    if body:
                        received += len(body)
                        await out_f.write(body)
                        
                        if first_chunk:
                            logger.append(f"开始接收: {filename}", "INFO")
                            first_chunk = False
                        
                        current_mb = received / (1024 * 1024)
                        if current_mb >= 1 and (current_mb - last_log_mb[0] >= 50 or last_log_mb[0] == 0):
                            total_mb = total_size / (1024 * 1024) if total_size else 0
                            if total_mb:
                                logger.append(f"接收中 {current_mb:.1f}MB / {total_mb:.1f}MB", "INFO")
                            else:
                                logger.append(f"接收中 {current_mb:.1f}MB", "INFO")
                            last_log_mb[0] = current_mb
                    
                    if not message.get("more_body", False):
                        break
            
            if received > MAX_FILE_SIZE:
                if os.path.exists(filepath):
                    os.remove(filepath)
                logger.append(f"文件过大已拒绝 ({filename})", "ERROR")
                await _json_response(send, 413, {"detail": f"文件大小超过限制 ({MAX_FILE_SIZE // 1024 // 1024}MB)"})
                return
            
            logger.append(f"已保存: {filename} ({received / 1024 / 1024:.2f}MB)", "SUCCESS")
            
            await _json_response(send, 200, {
                "status": "success",
                "message": "成功上传文件",
                "files": [filename],
                "size": received
            })
            
        except Exception as e:
            logger.append(f"写入失败: {e}", "ERROR")
            if os.path.exists(filepath):
                os.remove(filepath)
            await _json_response(send, 500, {"detail": f"写入失败: {str(e)}"})
    
    async def _json_response(send, status, data):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json; charset=utf-8"),
                (b"content-length", str(len(body)).encode()),
            ],
        })
        await send({"type": "http.response.body", "body": body, "more_body": False})
    
    return middleware

@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理"""
    logger.append("文件传输服务启动", "SUCCESS")
    logger.append(f"工作目录: {app_state.save_directory}", "INFO")
    
    cleanup_task = asyncio.create_task(periodic_cleanup())
    
    yield
    
    cleanup_task.cancel()
    try:
        await cleanup_task
    except asyncio.CancelledError:
        pass
    logger.append("文件传输服务关闭", "INFO")

async def periodic_cleanup():
    """定期清理过期设备"""
    while True:
        await asyncio.sleep(10)
        app_state.cleanup_stale_devices()

app = FastAPI(
    title="局域网文件传输",
    description="简单的局域网文件传输工具",
    version="2.0.0",
    lifespan=lifespan
)

# ============================================================
# HTML 模板 - 现代化设计
# ============================================================

MAIN_HTML = """
<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>文件传输</title>
    <style>
        * {
            margin: 0;
            padding: 0;
            box-sizing: border-box;
        }
        body {
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
            background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
            min-height: 100vh;
            padding: 20px;
        }
        .container {
            max-width: 800px;
            margin: 0 auto;
            background: white;
            border-radius: 16px;
            box-shadow: 0 20px 60px rgba(0,0,0,0.3);
            overflow: hidden;
        }
        .header {
            background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
            color: white;
            padding: 30px;
            text-align: center;
        }
        .header h1 {
            font-size: 28px;
            margin-bottom: 10px;
        }
        .tabs {
            display: flex;
            background: #f8f9fa;
            border-bottom: 2px solid #e9ecef;
        }
        .tab {
            flex: 1;
            padding: 15px;
            text-align: center;
            cursor: pointer;
            transition: all 0.3s;
            font-weight: 500;
        }
        .tab:hover {
            background: #e9ecef;
        }
        .tab.active {
            background: white;
            border-bottom: 3px solid #667eea;
            color: #667eea;
        }
        .tab-content {
            display: none;
            padding: 30px;
        }
        .tab-content.active {
            display: block;
        }
        .upload-zone {
            border: 3px dashed #667eea;
            border-radius: 12px;
            padding: 40px;
            text-align: center;
            transition: all 0.3s;
            cursor: pointer;
        }
        .upload-zone:hover, .upload-zone.dragover {
            background: #f0f4ff;
            border-color: #764ba2;
        }
        .upload-zone input[type="file"] {
            display: none;
        }
        .btn {
            background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
            color: white;
            border: none;
            padding: 12px 24px;
            border-radius: 8px;
            cursor: pointer;
            font-size: 16px;
            transition: transform 0.2s;
            margin: 10px 5px;
        }
        .btn:hover {
            transform: translateY(-2px);
        }
        .btn:disabled {
            opacity: 0.5;
            cursor: not-allowed;
            transform: none;
        }
        .progress-bar {
            width: 100%;
            height: 30px;
            background: #e9ecef;
            border-radius: 15px;
            overflow: hidden;
            margin: 20px 0;
            display: none;
        }
        .progress-fill {
            height: 100%;
            background: linear-gradient(90deg, #667eea 0%, #764ba2 100%);
            width: 0%;
            transition: width 0.3s;
            display: flex;
            align-items: center;
            justify-content: center;
            color: white;
            font-weight: bold;
        }
        .file-list {
            list-style: none;
            margin: 20px 0;
        }
        .file-list li {
            padding: 12px;
            margin: 8px 0;
            background: #f8f9fa;
            border-radius: 8px;
            display: flex;
            justify-content: space-between;
            align-items: center;
        }
        .file-list a {
            color: #667eea;
            text-decoration: none;
            font-weight: 500;
        }
        .file-list a:hover {
            text-decoration: underline;
        }
        .alert {
            padding: 15px;
            border-radius: 8px;
            margin: 15px 0;
        }
        .alert-info {
            background: #e7f3ff;
            border-left: 4px solid #2196F3;
        }
        .alert-success {
            background: #d4edda;
            border-left: 4px solid #28a745;
        }
        .alert-warning {
            background: #fff3cd;
            border-left: 4px solid #ffc107;
        }
        .stats {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
            gap: 15px;
            margin: 20px 0;
        }
        .stat-card {
            background: #f8f9fa;
            padding: 15px;
            border-radius: 8px;
            text-align: center;
        }
        .stat-card h3 {
            font-size: 24px;
            color: #667eea;
        }
        .stat-card p {
            color: #6c757d;
            font-size: 14px;
        }
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h1>📁 局域网文件传输</h1>
            <p>手机与电脑之间快速传输文件</p>
        </div>
        
        <div class="tabs">
            <div class="tab active" onclick="switchTab('upload', event)">📤 传到电脑</div>
            <div class="tab" onclick="switchTab('download', event)">📥 传到手机</div>
        </div>
        
        <div id="upload" class="tab-content active">
            <div class="upload-zone" id="dropZone" onclick="document.getElementById('fileInput').click()">
                <input type="file" id="fileInput" multiple onchange="handleFiles(this.files)">
                <h2>📤 选择文件传到电脑</h2>
                <p>文件将保存到电脑的工作目录</p>
            </div>
            
            <div class="progress-bar" id="progressBar">
                <div class="progress-fill" id="progressFill">0%</div>
            </div>
            
            <div id="uploadStatus"></div>
        </div>
        
        <div id="download" class="tab-content">
            <div class="stats">
                <div class="stat-card">
                    <h3 id="fileCount">0</h3>
                    <p>电脑中的文件</p>
                </div>
            </div>
            
            <ul class="file-list" id="fileList"></ul>
            
            <button class="btn" id="downloadAllBtn" onclick="downloadAll()" style="display:none;">
                📦 全部下载到手机
            </button>
            
            <div class="alert alert-info">
                💡 提示：这里显示的是电脑工作目录中的文件，点击即可下载到手机
            </div>
        </div>
    </div>
    
    <script>
        function switchTab(tabName, event) {
            document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
            document.querySelectorAll('.tab-content').forEach(c => c.classList.remove('active'));
            
            if (event) {
                event.target.classList.add('active');
            } else {
                document.querySelector(`.tab[onclick*="${tabName}"]`).classList.add('active');
            }
            document.getElementById(tabName).classList.add('active');
            
            if (tabName === 'download') {
                loadFileList();
            }
        }
        
        // 拖拽上传
        const dropZone = document.getElementById('dropZone');
        
        dropZone.addEventListener('dragover', (e) => {
            e.preventDefault();
            dropZone.classList.add('dragover');
        });
        
        dropZone.addEventListener('dragleave', () => {
            dropZone.classList.remove('dragover');
        });
        
        dropZone.addEventListener('drop', (e) => {
            e.preventDefault();
            dropZone.classList.remove('dragover');
            handleFiles(e.dataTransfer.files);
        });
        
        async function handleFiles(files) {
            if (files.length === 0) return;
            
            const progressBar = document.getElementById('progressBar');
            const progressFill = document.getElementById('progressFill');
            const status = document.getElementById('uploadStatus');
            
            progressBar.style.display = 'block';
            
            for (let i = 0; i < files.length; i++) {
                const file = files[i];
                progressFill.style.width = '0%';
                progressFill.textContent = '0%';
                
                await new Promise((resolve) => {
                    const xhr = new XMLHttpRequest();
                    const encodedName = encodeURIComponent(file.name);
                    xhr.open('POST', `/upload?filename=${encodedName}&size=${file.size}`);
                    xhr.setRequestHeader('Content-Type', 'application/octet-stream');
                    
                    xhr.upload.addEventListener('progress', (e) => {
                        if (e.lengthComputable) {
                            const percent = Math.round((e.loaded / e.total) * 100);
                            progressFill.style.width = percent + '%';
                            progressFill.textContent = percent + '%';
                        }
                    });
                    
                    xhr.addEventListener('load', () => {
                        if (xhr.status === 200) {
                            status.innerHTML = `<div class="alert alert-success">✅ (${i + 1}/${files.length}) ${file.name} 已上传</div>`;
                            if (i === files.length - 1) {
                                setTimeout(() => {
                                    progressBar.style.display = 'none';
                                    status.innerHTML = '<div class="alert alert-success">✅ 全部上传完成！</div>';
                                }, 1500);
                            }
                        } else {
                            try {
                                const data = JSON.parse(xhr.responseText);
                                status.innerHTML = `<div class="alert alert-warning">❌ ${file.name}: ${data.detail || '传输失败'}</div>`;
                            } catch {
                                status.innerHTML = `<div class="alert alert-warning">❌ ${file.name}: 传输失败</div>`;
                            }
                        }
                        resolve();
                    });
                    
                    xhr.addEventListener('error', () => {
                        status.innerHTML = `<div class="alert alert-warning">❌ ${file.name}: 网络错误</div>`;
                        resolve();
                    });
                    
                    xhr.send(file);
                });
            }
        }
        
        async function loadFileList() {
            try {
                const response = await fetch('/api/files');
                const data = await response.json();
                
                const fileList = document.getElementById('fileList');
                const fileCount = document.getElementById('fileCount');
                const downloadAllBtn = document.getElementById('downloadAllBtn');
                
                fileCount.textContent = data.files.length;
                
                if (data.files.length === 0) {
                    fileList.innerHTML = '<li style="text-align:center;color:#999;">暂无可用文件</li>';
                    downloadAllBtn.style.display = 'none';
                } else {
                    fileList.innerHTML = data.files.map(file => {
                        const size = formatFileSize(file.size);
                        return `<li>
                            <span>${file.name} <small style="color:#999;">(${size})</small></span>
                            <a href="${file.download_link}" download="${file.name}">下载</a>
                        </li>`;
                    }).join('');
                    downloadAllBtn.style.display = 'inline-block';
                }
            } catch (error) {
                console.error('加载文件列表失败:', error);
            }
        }
        
        function formatFileSize(bytes) {
            if (bytes === 0) return '0 B';
            const k = 1024;
            const sizes = ['B', 'KB', 'MB', 'GB'];
            const i = Math.floor(Math.log(bytes) / Math.log(k));
            return parseFloat((bytes / Math.pow(k, i)).toFixed(2)) + ' ' + sizes[i];
        }
        
        async function downloadAll() {
            window.location.href = '/download_all';
        }
        
        // 心跳保持连接
        setInterval(() => {
            fetch('/heartbeat', { method: 'POST' }).catch(() => {});
        }, 5000);
        
        // 页面加载时刷新文件列表
        window.addEventListener('load', loadFileList);
    </script>
</body>
</html>
"""

# ============================================================
# API 路由
# ============================================================

@app.get("/", response_class=HTMLResponse)
async def index():
    """主页"""
    return MAIN_HTML

@app.post("/upload")
async def upload_file(files: list[UploadFile] = File(...)):
    """接收上传的文件"""
    saved_files = []
    save_dir = app_state.save_directory
    real_save_dir = os.path.realpath(save_dir)
    
    try:
        total, used, free = shutil.disk_usage(save_dir)
        if free < 100 * 1024 * 1024:
            raise HTTPException(
                status_code=507,
                detail=f"磁盘空间不足（剩余 {free // 1024 // 1024}MB）"
            )
    except HTTPException:
        raise
    except Exception:
        pass
    
    for file in files:
        if not file.filename:
            continue
        
        os.makedirs(save_dir, exist_ok=True)
        
        filename = _sanitize_filename(file.filename)
        filepath = os.path.realpath(os.path.join(save_dir, filename))
        
        if not filepath.startswith(real_save_dir + os.sep) and filepath != real_save_dir:
            raise HTTPException(status_code=403, detail="非法的文件路径")
        
        if os.path.exists(filepath):
            name, ext = Path(filename).stem, Path(filename).suffix
            counter = 1
            while True:
                new_filename = f"{name}_{counter}{ext}"
                new_filepath = os.path.join(save_dir, new_filename)
                if not os.path.exists(new_filepath):
                    filename = new_filename
                    filepath = new_filepath
                    break
                counter += 1
        
        file_size = 0
        async with aiofiles.open(filepath, 'wb') as f:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                file_size += len(chunk)
                if file_size > MAX_FILE_SIZE:
                    await f.close()
                    if os.path.exists(filepath):
                        os.remove(filepath)
                    raise HTTPException(
                        status_code=413,
                        detail=f"文件大小超过限制 ({MAX_FILE_SIZE // 1024 // 1024}MB)"
                    )
                await f.write(chunk)
        
        saved_files.append(filename)
        logger.append(f"已保存: {filename} ({file_size / 1024 / 1024:.2f}MB)", "SUCCESS")
    
    return {
        "status": "success",
        "message": f"成功上传 {len(saved_files)} 个文件",
        "files": saved_files
    }

@app.get("/api/files")
async def get_files():
    """获取可下载文件列表"""
    save_dir = app_state.save_directory
    files = list_save_directory_files(save_dir)
    return {"files": files}

@app.get("/download/{filename}")
async def download_file(filename: str):
    """下载单个文件"""
    save_dir = app_state.save_directory
    
    # 防止路径遍历攻击：解析真实路径并验证是否在工作目录内
    filepath = os.path.normpath(os.path.join(save_dir, filename))
    real_save_dir = os.path.realpath(save_dir)
    real_filepath = os.path.realpath(filepath)
    
    if not real_filepath.startswith(real_save_dir + os.sep) and real_filepath != real_save_dir:
        raise HTTPException(status_code=403, detail="非法的文件路径")
    
    if not os.path.exists(real_filepath):
        raise HTTPException(status_code=404, detail="文件不存在")
    
    return FileResponse(
        real_filepath,
        filename=filename,
        media_type='application/octet-stream'
    )

@app.get("/download_all")
async def download_all(background_tasks: BackgroundTasks):
    """打包下载所有文件"""
    save_dir = app_state.save_directory
    
    if not os.path.exists(save_dir):
        raise HTTPException(status_code=404, detail="工作目录不存在")
    
    files_to_zip = [f["name"] for f in list_save_directory_files(save_dir)]
    
    if not files_to_zip:
        raise HTTPException(status_code=404, detail="没有可下载的文件")
    
    # 创建临时ZIP文件
    zip_fd, zip_path = tempfile.mkstemp(suffix='.zip')
    os.close(zip_fd)
    
    try:
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED, allowZip64=True) as zipf:
            for filename in files_to_zip:
                filepath = os.path.join(save_dir, filename)
                zipf.write(filepath, filename)
        
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        
        # 使用BackgroundTasks正确清理临时文件
        def cleanup_temp_file():
            if os.path.exists(zip_path):
                os.unlink(zip_path)
        
        background_tasks.add_task(cleanup_temp_file)
        
        return FileResponse(
            zip_path,
            filename=f"files_{timestamp}.zip",
            media_type='application/zip'
        )
    except Exception as e:
        if os.path.exists(zip_path):
            os.unlink(zip_path)
        raise HTTPException(status_code=500, detail=f"打包失败: {str(e)}")

@app.post("/heartbeat")
async def heartbeat(request: Request):
    """心跳接口"""
    client_ip = request.client.host
    app_state.update_device_seen(client_ip)
    return {"status": "ok"}

@app.post("/shutdown")
async def shutdown(request: Request):
    """关闭服务（仅允许本地访问）"""
    client_ip = request.client.host
    if client_ip not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(status_code=403, detail="仅允许本地访问")
    logger.append("收到关闭服务请求", "WARN")
    # 延迟关闭，让响应先返回
    asyncio.create_task(_delayed_shutdown())
    return {"status": "shutting down"}

async def _delayed_shutdown():
    """延迟关闭服务"""
    await asyncio.sleep(0.5)
    if sys.platform == 'win32':
        os._exit(0)
    else:
        os.kill(os.getpid(), signal.SIGTERM)

@app.get("/api/status")
async def get_status(request: Request):
    """获取服务状态"""
    client_ip = request.client.host
    app_state.update_device_seen(client_ip)
    
    save_dir = app_state.save_directory
    files = list_save_directory_files(save_dir)
    
    return {
        "connected_devices": len(app_state.get_connected_devices()),
        "pending_files": len(files),
        "save_directory": app_state.save_directory
    }

# ============================================================
# 工具函数
# ============================================================

_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

def _sanitize_filename(filename: str) -> str:
    """清理文件名中的路径分隔符和非法字符，防止路径遍历攻击"""
    filename = filename.replace('\\', '/')
    filename = os.path.basename(filename)
    filename = _INVALID_FILENAME_CHARS.sub('_', filename)
    filename = filename.strip('. ')
    if not filename:
        filename = "unnamed_file"
    return filename[:255]

def list_save_directory_files(save_dir: str) -> list[dict]:
    """获取工作目录中的文件列表（复用逻辑）"""
    files = []
    if not os.path.exists(save_dir):
        return files
    
    for filename in os.listdir(save_dir):
        filepath = os.path.join(save_dir, filename)
        if os.path.isfile(filepath) and not filename.startswith('.'):
            files.append({
                "name": filename,
                "download_link": f"/download/{quote(filename)}",
                "size": os.path.getsize(filepath)
            })
    
    return files

def get_qr_image(url: str):
    """生成二维码 PIL 图像"""
    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_L,
        box_size=10,
        border=2,
    )
    qr.add_data(url)
    qr.make(fit=True)
    return qr.make_image(fill_color="black", back_color="white").convert("RGB")

def _is_valid_lan_ip(ip: str) -> bool:
    if not ip or ':' in ip:
        return False
    if ip.startswith('127.') or ip.startswith('169.254.') or ip == '0.0.0.0':
        return False
    return True

def _ip_priority_key(ip: str) -> tuple:
    parts = list(map(int, ip.split('.')))
    if parts[0] == 192 and parts[1] == 168:
        rank = 0
    elif parts[0] == 10:
        rank = 1
    elif parts[0] == 172 and 16 <= parts[1] <= 31:
        rank = 2
    else:
        rank = 3
    return (rank, parts[0], parts[1], parts[2], parts[3])

def get_all_lan_ips() -> list[str]:
    """获取本机所有可用的局域网 IPv4 地址并按优先级排序"""
    ips = set()

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if _is_valid_lan_ip(ip):
                ips.add(ip)
    except Exception:
        pass

    try:
        candidates = [
            ("8.8.8.8", 80),
            ("114.114.114.114", 80),
            ("223.5.5.5", 80),
            ("1.1.1.1", 80),
        ]
        for target, port in candidates:
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.settimeout(1.0)
                s.connect((target, port))
                ip = s.getsockname()[0]
                s.close()
                if _is_valid_lan_ip(ip):
                    ips.add(ip)
            except Exception:
                continue
    except Exception:
        pass

    if sys.platform == 'win32':
        try:
            result = subprocess.run(
                ["netsh", "interface", "ipv4", "show", "addresses"],
                capture_output=True, text=True, timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
            for line in result.stdout.splitlines():
                m = re.search(r'IP 地址:\s*(\d+\.\d+\.\d+\.\d+)', line)
                if not m:
                    m = re.search(r'IP Address:\s*(\d+\.\d+\.\d+\.\d+)', line)
                if m:
                    ip = m.group(1)
                    if _is_valid_lan_ip(ip):
                        ips.add(ip)
        except Exception:
            pass

    if not ips:
        fallback = get_local_ip()
        if _is_valid_lan_ip(fallback):
            ips.add(fallback)
        elif fallback == "127.0.0.1":
            ips.add("127.0.0.1")

    return sorted(ips, key=_ip_priority_key)

def get_local_ip() -> str:
    """获取本机局域网IP（返回优先级最高的那个）"""
    ips = get_all_lan_ips()
    if ips:
        return ips[0]
    return "127.0.0.1"

def find_available_port() -> int:
    """查找一个可用的随机端口"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("0.0.0.0", 0))
        return s.getsockname()[1]

# ============================================================
# Tkinter UI
# ============================================================

class ServerUI:
    """服务端UI界面"""
    
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("局域网文件传输工具 v2.0")
        self.root.geometry("300x550")
        self.root.resizable(False, False)
        
        try:
            root_dir = os.path.dirname(os.path.abspath(__file__))
            icon_path = os.path.join(root_dir, 'app_icon.ico')
            if os.path.exists(icon_path):
                self.root.iconbitmap(icon_path)
        except Exception:
            pass
        
        self.server_thread = None
        self.server_running = False
        self.url = ""
        self.current_port = 0
        self.all_ips = []
        self.selected_ip_var = tk.StringVar()
        
        self.main_frame = tk.Frame(self.root)
        self.main_frame.pack(fill=tk.BOTH, expand=True, padx=5, pady=10)
        
        self.create_service_ui()
        
        self.create_status_bar()
        
        self.center_window()
        
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        
        self._start_server()
    
    def _truncate_path(self, path: str, max_len: int = 18) -> str:
        """截断路径显示，保持长度限制"""
        if len(path) <= max_len:
            return path
        # 保留开头和结尾
        head = path[:max_len // 2]
        tail = path[-(max_len // 2):]
        return f"{head}...{tail}"
    
    def create_service_ui(self):
        """服务界面"""
        url_frame = tk.LabelFrame(self.main_frame, text="访问地址", padx=5, pady=5)
        url_frame.pack(fill="x", padx=5, pady=5)
        
        ip_row = tk.Frame(url_frame)
        ip_row.pack(fill="x", pady=(0, 4))
        tk.Label(ip_row, text="IP:", width=3, anchor="w").pack(side="left")
        self.ip_combobox = ttk.Combobox(ip_row, textvariable=self.selected_ip_var, state="readonly", width=18)
        self.ip_combobox.pack(side="left", fill="x", expand=True)
        self.ip_combobox.bind("<<ComboboxSelected>>", lambda e: self._on_ip_selected())
        
        self.qr_container = tk.Frame(url_frame, width=120, height=120, bg="#f0f0f0")
        self.qr_container.pack(pady=2)
        self.qr_container.pack_propagate(False)
        
        self.qr_label = tk.Label(self.qr_container, text="启动服务后显示二维码", fg="#999", bg="#f0f0f0")
        self.qr_label.place(relx=0.5, rely=0.5, anchor="center")
        
        self.url_label = tk.Label(url_frame, text="服务正在启动...", font=("", 10), fg="#666", cursor="hand2")
        self.url_label.pack(pady=2)
        self.url_label.bind("<Button-1>", lambda e: self.copy_url())
        
        self.copy_hint = tk.Label(url_frame, text="", fg="#4CAF50", font=("", 8))
        self.copy_hint.pack()
        
        # 状态信息
        status_frame = tk.LabelFrame(self.main_frame, text="状态信息", padx=5, pady=5)
        status_frame.pack(fill="x", padx=5, pady=5)
        
        info_frame = tk.Frame(status_frame)
        info_frame.pack(fill="x")
        
        tk.Label(info_frame, text="保存目录:", width=10, anchor="w").grid(row=0, column=0, sticky="w", pady=1)
        self.dir_label = tk.Label(info_frame, text="", anchor="w")
        self.dir_label.grid(row=0, column=1, sticky="w", pady=1)
        tk.Button(info_frame, text="浏览", command=self.browse_directory, width=6).grid(row=0, column=2, sticky="w", pady=1, padx=2)
        
        # 初始化显示
        self.dir_label.config(text=self._truncate_path(app_state.config.save_directory))
        
        # 端口设置：复选框 + 文本框
        port_frame = tk.Frame(info_frame)
        port_frame.grid(row=1, column=0, columnspan=3, sticky="w", pady=1)
        
        self.port_enabled_var = tk.BooleanVar(value=app_state.config.fixed_port_enabled)
        tk.Checkbutton(port_frame, text="固定端口", variable=self.port_enabled_var, command=self._on_port_changed).pack(side="left")
        
        self.port_entry = tk.Entry(port_frame, width=8)
        self.port_entry.pack(side="left", padx=2)
        self.port_entry.insert(0, str(app_state.config.fixed_port))
        self.port_entry.bind("<KeyRelease>", lambda e: self._on_port_changed())
        self.port_entry.bind("<FocusOut>", lambda e: self._on_port_changed())
        self._toggle_port_input()
        
        tk.Label(info_frame, text="状态:", width=10, anchor="w").grid(row=2, column=0, sticky="w", pady=1)
        self.status_text = tk.Label(info_frame, text="未启动", fg="red", anchor="w")
        self.status_text.grid(row=2, column=1, sticky="w", pady=1)
        
        # 日志区域（嵌入状态信息框架）
        log_frame = tk.Frame(status_frame)
        log_frame.pack(fill=tk.BOTH, expand=True, pady=(5, 0))
        
        # tk.Label(log_frame, text="日志:", anchor="w").pack(anchor="w")
        
        log_scrollbar = tk.Scrollbar(log_frame)
        log_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        
        self.log_text = tk.Text(log_frame, height=10, yscrollcommand=log_scrollbar.set,
                                state=tk.DISABLED, wrap="word",
                                font=("Consolas", 8), bg="#1e1e1e", fg="#d4d4d4")
        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        log_scrollbar.config(command=self.log_text.yview)
        
        self.log_text.tag_configure("INFO", foreground="#d4d4d4")
        self.log_text.tag_configure("SUCCESS", foreground="#4ec9b0")
        self.log_text.tag_configure("WARN", foreground="#dcdcaa")
        self.log_text.tag_configure("ERROR", foreground="#f48771")
        self.log_text.tag_configure("TIME", foreground="#6a9955")
        
        logger.set_ui(self.root, self.log_text, None)
    
    def create_status_bar(self):
        """状态栏"""
        status_frame = tk.Frame(self.root, bd=1, relief=tk.SUNKEN)
        status_frame.pack(side=tk.BOTTOM, fill=tk.X)
        
        self.status_label = tk.Label(status_frame, text="就绪", anchor="w", padx=5)
        self.status_label.pack(side=tk.LEFT, fill=tk.X, expand=True)
        
        logger.status_label = self.status_label
    
    def center_window(self):
        """窗口居中"""
        self.root.update_idletasks()
        w = self.root.winfo_width()
        h = self.root.winfo_height()
        x = (self.root.winfo_screenwidth() // 2) - (w // 2)
        y = (self.root.winfo_screenheight() // 2) - (h // 2)
        self.root.geometry(f"{w}x{h}+{x}+{y}")
    
    def _toggle_port_input(self):
        """切换端口输入框状态"""
        if self.port_enabled_var.get():
            self.port_entry.config(state=tk.NORMAL)
        else:
            self.port_entry.config(state=tk.DISABLED)
    
    def _on_port_changed(self):
        """端口设置变更时保存配置"""
        self._toggle_port_input()
        app_state.config.fixed_port_enabled = self.port_enabled_var.get()
        try:
            port = int(self.port_entry.get())
            if 1 <= port <= 65535:
                app_state.config.fixed_port = port
        except ValueError:
            pass
    
    def browse_directory(self):
        """浏览选择目录"""
        dir_path = filedialog.askdirectory(initialdir=app_state.config.save_directory)
        if dir_path:
            app_state.config.save_directory = dir_path
            self.dir_label.config(text=self._truncate_path(dir_path))
            logger.append(f"工作目录已更改为: {dir_path}", "INFO")
    
    def copy_url(self):
        """复制URL到剪贴板"""
        if not self.url:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(self.url)
        self.root.update()
        self.copy_hint.config(text="已复制到剪贴板")
        self.root.after(1500, lambda: self.copy_hint.config(text=""))
        logger.append("地址已复制到剪贴板", "INFO")
    
    def _start_server(self):
        """自动启动服务"""
        if self.server_running:
            return
        
        if self.port_enabled_var.get():
            try:
                port = int(self.port_entry.get())
                if not (1 <= port <= 65535):
                    raise ValueError
            except ValueError:
                messagebox.showerror("错误", "端口必须在 1-65535 范围内")
                return
        else:
            port = find_available_port()
        
        local_ip = get_local_ip()
        self.current_port = port
        
        self.all_ips = get_all_lan_ips()
        self.ip_combobox["values"] = self.all_ips
        if local_ip in self.all_ips:
            self.selected_ip_var.set(local_ip)
        elif self.all_ips:
            self.selected_ip_var.set(self.all_ips[0])
        
        self._update_for_ip()
        
        if self.port_enabled_var.get():
            self.port_entry.config(state=tk.NORMAL)
            self.port_entry.delete(0, tk.END)
            self.port_entry.insert(0, str(port))
            self.port_entry.config(state=tk.DISABLED)
        
        logger.append(f"发现 {len(self.all_ips)} 个局域网 IP", "INFO")
        logger.append(f"正在启动服务: {self.url}", "INFO")
        
        self.server_thread = threading.Thread(target=self._run_server, args=(port,), daemon=True)
        self.server_thread.start()
        
        self.status_text.config(text="运行中", fg="green")
        self.server_running = True
    
    def _update_for_ip(self):
        """根据当前选中的 IP 更新 URL 显示和二维码"""
        ip = self.selected_ip_var.get()
        if not ip:
            return
        self.url = f"http://{ip}:{self.current_port}"
        self.url_label.config(text=self.url, fg="#000")
        self._show_qr_code(self.url)
    
    def _on_ip_selected(self):
        """下拉框切换 IP 时触发"""
        self._update_for_ip()
    
    def _run_server(self, port):
        """在后台线程运行服务"""
        try:
            uvicorn.run(
                app,
                host="0.0.0.0",
                port=port,
                log_level="warning",
                log_config=None
            )
        except Exception as e:
            logger.append(f"服务异常: {e}", "ERROR")
            self.root.after(0, self._on_server_error)
    
    def _on_server_error(self):
        """服务出错时的UI更新，尝试自动重启"""
        self.server_running = False
        self.status_text.config(text="异常，正在重启...", fg="orange")
        logger.append("服务异常，3 秒后自动重启...", "WARN")
        self.root.after(3000, self._start_server)
    
    def stop_server(self):
        """停止服务"""
        if not self.server_running:
            return
        
        logger.append("正在停止服务...", "WARN")
        
        import urllib.request
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{self.current_port}/shutdown", timeout=1)
        except Exception:
            pass
        
        self.server_running = False
        self.status_text.config(text="已停止", fg="red")
        self.url_label.config(text="服务已停止", fg="#666")
        self.qr_label.config(image="", text="服务已停止", fg="#999")
        self.qr_label.place(relx=0.5, rely=0.5, anchor="center")
        self.qr_label.image = None
        
        logger.append("服务已停止", "INFO")
    
    def _show_qr_code(self, url):
        """显示二维码"""
        try:
            qr_img = get_qr_image(url)
            
            # 缩放到合适大小
            qr_img = qr_img.resize((120, 120))
            
            # 转换为 tkinter 可用的格式
            from PIL import ImageTk
            qr_tk = ImageTk.PhotoImage(qr_img)
            
            self.qr_label.config(image=qr_tk, text="")
            self.qr_label.place(relx=0.5, rely=0.5, anchor="center")
            self.qr_label.image = qr_tk  # 保持引用
            
            logger.append("二维码已生成", "SUCCESS")
        except Exception as e:
            logger.append(f"生成二维码失败: {e}", "ERROR")
    
    def on_close(self):
        """关闭窗口"""
        if self.server_running:
            if messagebox.askokcancel("确认", "服务正在运行，确定要退出吗？"):
                self.stop_server()
                self.root.destroy()
        else:
            self.root.destroy()


app = _make_upload_middleware(app)


def main():
    """主函数"""
    parser = argparse.ArgumentParser(description='局域网文件传输工具')
    parser.add_argument('--dir', type=str, help='文件工作目录')
    parser.add_argument('--port', type=int, help='服务端口')
    args = parser.parse_args()
    
    if args.dir:
        app_state.config.save_directory = args.dir
    
    if args.port:
        app_state.config.fixed_port_enabled = True
        app_state.config.fixed_port = args.port
    
    ui = ServerUI()
    ui.root.mainloop()


if __name__ == "__main__":
    main()