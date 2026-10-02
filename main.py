"""
局域网文件传输工具 - 重构版
使用 FastAPI + 现代 Web 技术栈
功能更简洁、性能更好、代码更易维护
"""

import os
import socket
import tempfile
import zipfile
import asyncio
import time
import json
from pathlib import Path
from urllib.parse import quote
from datetime import datetime
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, UploadFile, File, HTTPException, Request, BackgroundTasks
from fastapi.responses import HTMLResponse, FileResponse
import aiofiles
import qrcode
import io
import base64

MAX_FILE_SIZE = 500 * 1024 * 1024  # 500MB

# ============================================================
# 配置管理 - 简化版，不再使用加密
# ============================================================

class ConfigManager:
    """简化的配置管理器，使用明文JSON存储"""
    
    def __init__(self, config_file: str = "config.json"):
        self.config_file = Path(config_file)
        self.config = self._load_config()
    
    def _load_config(self) -> dict:
        """加载配置文件"""
        if self.config_file.exists():
            try:
                with open(self.config_file, 'r', encoding='utf-8') as f:
                    return json.load(f)
            except Exception as e:
                print(f"加载配置文件出错: {e}")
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
            print(f"保存配置文件出错: {e}")
    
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
        # 验证端口范围
        if not (1 <= port <= 65535):
            print(f"警告: 端口 {port} 无效，使用默认端口 8000")
            self.fixed_port = 8000
            return 8000
        return port
    
    @fixed_port.setter
    def fixed_port(self, value: int):
        if not (1 <= value <= 65535):
            raise ValueError(f"端口必须在 1-65535 范围内，当前值: {value}")
        self.config["fixed_port"] = value
        self.save()

# ============================================================
# 全局状态管理
# ============================================================

class AppState:
    """应用状态管理"""
    
    def __init__(self):
        self.device_last_seen: dict[str, float] = {}  # ip -> timestamp
        self.config = ConfigManager()
        self._ensure_save_directory()
    
    @property
    def save_directory(self) -> str:
        """动态获取保存目录，确保始终使用最新配置"""
        return self.config.save_directory
    
    @save_directory.setter
    def save_directory(self, value: str):
        """设置保存目录时同步更新配置"""
        self.config.save_directory = value
    
    def _ensure_save_directory(self):
        """确保保存目录存在，并检查权限"""
        save_dir = self.save_directory
        try:
            os.makedirs(save_dir, exist_ok=True)
            test_file = os.path.join(save_dir, ".write_test")
            with open(test_file, 'w') as f:
                f.write("test")
            os.remove(test_file)
        except PermissionError:
            print(f"警告: 保存目录 {save_dir} 没有写入权限，使用默认目录")
            fallback_dir = str(Path.home() / "Downloads" / "FileTransfer")
            self.config.save_directory = fallback_dir
            os.makedirs(fallback_dir, exist_ok=True)
        except Exception as e:
            print(f"警告: 创建保存目录失败: {e}，使用默认目录")
            fallback_dir = str(Path.home() / "FileTransfer")
            self.config.save_directory = fallback_dir
            os.makedirs(fallback_dir, exist_ok=True)
    
    def clear_files(self):
        """清空保存目录中的所有文件"""
        save_dir = self.save_directory
        if os.path.exists(save_dir):
            for f in os.listdir(save_dir):
                filepath = os.path.join(save_dir, f)
                if os.path.isfile(filepath) and not f.startswith('.'):
                    os.remove(filepath)
    
    def update_device_seen(self, ip: str):
        """更新设备最后在线时间"""
        self.device_last_seen[ip] = time.time()
    
    def get_connected_devices(self) -> list[str]:
        """获取当前连接的设备列表（6秒内有心跳的设备）"""
        current_time = time.time()
        return [
            ip for ip, last_seen in self.device_last_seen.items()
            if current_time - last_seen < 6
        ]
    
    def cleanup_stale_devices(self):
        """清理超时设备"""
        current_time = time.time()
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

@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理"""
    # 启动时
    print(f"文件传输服务启动")
    print(f"保存目录: {app_state.save_directory}")
    
    # 启动设备清理任务
    cleanup_task = asyncio.create_task(periodic_cleanup())
    
    yield
    
    # 关闭时
    cleanup_task.cancel()
    try:
        await cleanup_task
    except asyncio.CancelledError:
        pass
    print("文件传输服务关闭")

async def periodic_cleanup():
    """定期清理过期设备"""
    while True:
        await asyncio.sleep(10)  # 每10秒清理一次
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
            <div class="tab" onclick="switchTab('settings', event)">⚙️ 设置</div>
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
        
        <div id="settings" class="tab-content">
            <h2 style="margin-bottom: 20px;">⚙️ 设置</h2>
            
            <div style="margin-bottom: 25px;">
                <label style="display:block; font-weight: 500; margin-bottom: 8px;">📂 保存目录</label>
                <div style="display: flex; gap: 10px;">
                    <input type="text" id="saveDirectory" style="flex:1; padding: 10px; border: 2px solid #e9ecef; border-radius: 8px; font-size: 14px;" readonly>
                    <button class="btn" onclick="browseDirectory()" style="margin: 0;">浏览</button>
                </div>
                <p style="color: #6c757d; font-size: 13px; margin-top: 8px;">上传的文件将保存到此目录</p>
                <button class="btn" onclick="saveSettings()" style="margin-top: 15px;">💾 保存设置</button>
                <div id="settingsStatus"></div>
            </div>
            
            <div style="margin-bottom: 25px;">
                <label style="display:block; font-weight: 500; margin-bottom: 8px;">🔌 端口设置</label>
                <div style="display: flex; align-items: center; gap: 15px;">
                    <label style="display: flex; align-items: center; gap: 5px; cursor: pointer;">
                        <input type="checkbox" id="fixedPortEnabled" onchange="togglePortInput()">
                        <span>使用固定端口</span>
                    </label>
                    <input type="number" id="fixedPort" min="1" max="65535" style="width: 100px; padding: 10px; border: 2px solid #e9ecef; border-radius: 8px; font-size: 14px;" disabled>
                </div>
                <p style="color: #6c757d; font-size: 13px; margin-top: 8px;">取消勾选将使用默认端口 8000</p>
            </div>
            
            <div style="margin-bottom: 25px;">
                <label style="display:block; font-weight: 500; margin-bottom: 8px;">📊 当前状态</label>
                <div class="stats">
                    <div class="stat-card">
                        <h3 id="deviceCount">0</h3>
                        <p>连接设备</p>
                    </div>
                    <div class="stat-card">
                        <h3 id="totalFiles">0</h3>
                        <p>文件数量</p>
                    </div>
                </div>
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
            
            const formData = new FormData();
            for (let file of files) {
                formData.append('files', file);
            }
            
            const progressBar = document.getElementById('progressBar');
            const progressFill = document.getElementById('progressFill');
            const status = document.getElementById('uploadStatus');
            
            progressBar.style.display = 'block';
            progressFill.style.width = '0%';
            progressFill.textContent = '0%';
            status.innerHTML = '';
            
            try {
                const xhr = new XMLHttpRequest();
                
                xhr.upload.addEventListener('progress', (e) => {
                    if (e.lengthComputable) {
                        const percent = Math.round((e.loaded / e.total) * 100);
                        progressFill.style.width = percent + '%';
                        progressFill.textContent = percent + '%';
                    }
                });
                
                xhr.addEventListener('load', () => {
                    if (xhr.status === 200) {
                        status.innerHTML = '<div class="alert alert-success">✅ 已传到电脑！</div>';
                        setTimeout(() => {
                            progressBar.style.display = 'none';
                        }, 2000);
                    } else {
                        status.innerHTML = '<div class="alert alert-warning">❌ 传输失败</div>';
                    }
                });
                
                xhr.open('POST', '/upload');
                xhr.send(formData);
            } catch (error) {
                status.innerHTML = '<div class="alert alert-warning">❌ 传输出错: ' + error.message + '</div>';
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
        
        // 设置相关函数
        async function loadSettings() {
            try {
                const response = await fetch('/api/settings');
                const data = await response.json();
                
                document.getElementById('saveDirectory').value = data.save_directory;
                document.getElementById('fixedPortEnabled').checked = data.fixed_port_enabled;
                document.getElementById('fixedPort').value = data.fixed_port;
                togglePortInput();
                
                // 更新状态显示
                document.getElementById('deviceCount').textContent = data.connected_devices;
                document.getElementById('totalFiles').textContent = data.pending_files;
            } catch (error) {
                console.error('加载设置失败:', error);
            }
        }
        
        function togglePortInput() {
            const checkbox = document.getElementById('fixedPortEnabled');
            const portInput = document.getElementById('fixedPort');
            portInput.disabled = !checkbox.checked;
        }
        
        function browseDirectory() {
            // 提示用户输入目录路径
            const currentDir = document.getElementById('saveDirectory').value;
            const newDir = prompt('请输入保存目录路径:', currentDir);
            if (newDir && newDir.trim()) {
                document.getElementById('saveDirectory').value = newDir.trim();
            }
        }
        
        async function saveSettings() {
            const saveDir = document.getElementById('saveDirectory').value.trim();
            const fixedPortEnabled = document.getElementById('fixedPortEnabled').checked;
            const fixedPort = parseInt(document.getElementById('fixedPort').value);
            
            if (!saveDir) {
                showSettingsStatus('❌ 保存目录不能为空', 'warning');
                return;
            }
            
            if (fixedPortEnabled && (fixedPort < 1 || fixedPort > 65535)) {
                showSettingsStatus('❌ 端口必须在 1-65535 范围内', 'warning');
                return;
            }
            
            try {
                const response = await fetch('/api/settings', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        save_directory: saveDir,
                        fixed_port_enabled: fixedPortEnabled,
                        fixed_port: fixedPortEnabled ? fixedPort : 8000
                    })
                });
                
                const data = await response.json();
                
                if (response.ok) {
                    showSettingsStatus('✅ 设置已保存，重启服务后生效', 'success');
                } else {
                    showSettingsStatus('❌ ' + data.detail, 'warning');
                }
            } catch (error) {
                showSettingsStatus('❌ 保存失败: ' + error.message, 'warning');
            }
        }
        
        function showSettingsStatus(message, type) {
            const status = document.getElementById('settingsStatus');
            status.innerHTML = `<div class="alert alert-${type}" style="margin-top: 15px;">${message}</div>`;
            setTimeout(() => {
                status.innerHTML = '';
            }, 5000);
        }
        
        // 切换到设置页时加载设置
        const originalSwitchTab = switchTab;
        switchTab = function(tabName, event) {
            originalSwitchTab(tabName, event);
            if (tabName === 'settings') {
                loadSettings();
            }
        };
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
    
    for file in files:
        if not file.filename:
            continue
        
        # 确保保存目录存在
        os.makedirs(save_dir, exist_ok=True)
        
        # 处理文件名冲突
        filename = file.filename
        filepath = os.path.join(save_dir, filename)
        existing_files = [f for f in os.listdir(save_dir) if os.path.isfile(os.path.join(save_dir, f))]
        
        if filename in existing_files:
            name, ext = Path(filename).stem, Path(filename).suffix
            counter = 1
            while filename in existing_files:
                filename = f"{name}_{counter}{ext}"
                filepath = os.path.join(save_dir, filename)
                counter += 1
        
        # 流式写入文件，避免大文件内存溢出
        file_size = 0
        async with aiofiles.open(filepath, 'wb') as f:
            while True:
                chunk = await file.read(1024 * 1024)  # 每次读取1MB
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
        print(f"✓ 已保存: {filename} ({file_size / 1024 / 1024:.2f}MB)")
    
    return {
        "status": "success",
        "message": f"成功上传 {len(saved_files)} 个文件",
        "files": saved_files
    }

@app.get("/api/files")
async def get_files():
    """获取可下载文件列表"""
    files = []
    save_dir = app_state.save_directory
    
    if os.path.exists(save_dir):
        for filename in os.listdir(save_dir):
            filepath = os.path.join(save_dir, filename)
            if os.path.isfile(filepath) and not filename.startswith('.'):
                files.append({
                    "name": filename,
                    "download_link": f"/download/{quote(filename)}",
                    "size": os.path.getsize(filepath)
                })
    
    return {"files": files}

@app.get("/download/{filename}")
async def download_file(filename: str):
    """下载单个文件"""
    save_dir = app_state.save_directory
    filepath = os.path.join(save_dir, filename)
    
    if not os.path.exists(filepath):
        raise HTTPException(status_code=404, detail="文件不存在")
    
    return FileResponse(
        filepath,
        filename=filename,
        media_type='application/octet-stream'
    )

@app.get("/download_all")
async def download_all(background_tasks: BackgroundTasks):
    """打包下载所有文件"""
    save_dir = app_state.save_directory
    
    if not os.path.exists(save_dir):
        raise HTTPException(status_code=404, detail="保存目录不存在")
    
    files_to_zip = [
        f for f in os.listdir(save_dir)
        if os.path.isfile(os.path.join(save_dir, f)) and not f.startswith('.')
    ]
    
    if not files_to_zip:
        raise HTTPException(status_code=404, detail="没有可下载的文件")
    
    # 创建临时ZIP文件
    zip_fd, zip_path = tempfile.mkstemp(suffix='.zip')
    os.close(zip_fd)
    
    try:
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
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

@app.get("/api/status")
async def get_status(request: Request):
    """获取服务状态"""
    client_ip = request.client.host
    app_state.update_device_seen(client_ip)
    
    save_dir = app_state.save_directory
    file_count = 0
    if os.path.exists(save_dir):
        file_count = len([
            f for f in os.listdir(save_dir)
            if os.path.isfile(os.path.join(save_dir, f)) and not f.startswith('.')
        ])
    
    return {
        "connected_devices": len(app_state.get_connected_devices()),
        "pending_files": file_count,
        "save_directory": app_state.save_directory
    }

@app.get("/api/settings")
async def get_settings():
    """获取设置"""
    save_dir = app_state.save_directory
    file_count = 0
    if os.path.exists(save_dir):
        file_count = len([
            f for f in os.listdir(save_dir)
            if os.path.isfile(os.path.join(save_dir, f)) and not f.startswith('.')
        ])
    
    return {
        "save_directory": app_state.config.save_directory,
        "fixed_port_enabled": app_state.config.fixed_port_enabled,
        "fixed_port": app_state.config.fixed_port,
        "connected_devices": len(app_state.get_connected_devices()),
        "pending_files": file_count
    }

@app.post("/api/settings")
async def update_settings(request: Request):
    """更新设置"""
    try:
        data = await request.json()
        
        # 验证并更新保存目录
        if "save_directory" in data:
            new_dir = data["save_directory"].strip()
            if not new_dir:
                raise HTTPException(status_code=400, detail="保存目录不能为空")
            
            # 尝试创建目录并测试写入权限
            try:
                os.makedirs(new_dir, exist_ok=True)
                test_file = os.path.join(new_dir, ".write_test")
                with open(test_file, 'w') as f:
                    f.write("test")
                os.remove(test_file)
                app_state.config.save_directory = new_dir
            except PermissionError:
                raise HTTPException(status_code=400, detail="没有写入权限，请选择其他目录")
            except Exception as e:
                raise HTTPException(status_code=400, detail=f"目录无效: {str(e)}")
        
        # 验证并更新端口设置
        if "fixed_port_enabled" in data:
            app_state.config.fixed_port_enabled = bool(data["fixed_port_enabled"])
        
        if "fixed_port" in data:
            port = int(data["fixed_port"])
            if not (1 <= port <= 65535):
                raise HTTPException(status_code=400, detail="端口必须在 1-65535 范围内")
            app_state.config.fixed_port = port
        
        return {
            "status": "success",
            "message": "设置已保存，重启服务后生效"
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"设置更新失败: {str(e)}")

# ============================================================
# 工具函数
# ============================================================

def get_local_ip() -> str:
    """获取本机局域网IP"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"

def print_qr_code(url: str):
    """在终端中打印可视化二维码"""
    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_L,
        box_size=1,
        border=2,
    )
    qr.add_data(url)
    qr.make(fit=True)
    
    # 使用 Unicode 字符在终端中绘制二维码
    # 黑色方块和白色方块
    BLACK = "██"
    WHITE = "  "
    
    matrix = qr.modules
    size = len(matrix)
    
    # 打印二维码（每行终端字符对应二维码的两行，使用上下半块）
    for y in range(0, size, 2):
        line = ""
        for x in range(size):
            # 上半部分
            top = matrix[y][x]
            # 下半部分（如果存在）
            if y + 1 < size:
                bottom = matrix[y + 1][x]
            else:
                bottom = False
            
            if top and bottom:
                line += BLACK
            elif top and not bottom:
                line += "▀▀"
            elif not top and bottom:
                line += "▄▄"
            else:
                line += WHITE
        print(line)

# ============================================================
# 启动入口
# ============================================================

def main():
    """主函数"""
    config = app_state.config
    
    # 确定端口
    if config.fixed_port_enabled:
        port = config.fixed_port
    else:
        port = 8000  # 默认端口
    
    local_ip = get_local_ip()
    url = f"http://{local_ip}:{port}"
    
    print("=" * 60)
    print("📁 局域网文件传输工具 v2.0")
    print("=" * 60)
    print(f"🌐 访问地址: {url}")
    print(f"📂 保存目录: {app_state.save_directory}")
    print(f"📱 手机扫描下方QR码或浏览器访问上述地址")
    print("=" * 60)
    print()
    
    # 在终端中打印可视化二维码
    print_qr_code(url)
    print()
    
    # 启动服务
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=port,
        log_level="info"
    )

if __name__ == "__main__":
    main()