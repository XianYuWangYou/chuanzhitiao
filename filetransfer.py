import os
import sys
import re
import random
import string
import shutil
import signal
import socket
import tempfile
import zipfile
import asyncio
import time
import json
import io
import mimetypes
import argparse
import threading
import subprocess
import webbrowser
from pathlib import Path
import urllib.parse
from urllib.parse import quote
from datetime import datetime
from contextlib import asynccontextmanager

import tkinter as tk
from tkinter import filedialog, messagebox
import customtkinter as ctk

import requests
import uvicorn
from fastapi import FastAPI, UploadFile, File, HTTPException, Request, BackgroundTasks
from fastapi.responses import HTMLResponse, FileResponse, Response
import aiofiles
import qrcode
from PIL import Image

import pystray
import winreg

MAX_FILE_SIZE_MB_DEFAULT = 500
MAX_FILE_SIZE_MB_LIMIT = 10240
APP_VERSION = "20261121"
APP_NAME = "FileTransfer"
GITEE_OWNER = "xianyuwangyou"
GITEE_REPO = "file-transfer"
GITEE_RELEASE_API = f"https://gitee.com/api/v5/repos/{GITEE_OWNER}/{GITEE_REPO}/releases/latest"
GITEE_COMMITS_API = f"https://gitee.com/api/v5/repos/{GITEE_OWNER}/{GITEE_REPO}/commits"
GITEE_REPO_URL = f"https://gitee.com/{GITEE_OWNER}/{GITEE_REPO}"


def _extract_date_from_filename(filename):
    match = re.search(r'(\d{8})', os.path.basename(filename))
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y%m%d").date()
    except ValueError:
        return None


def _get_current_version_date():
    try:
        return datetime.strptime(APP_VERSION, "%Y%m%d").date()
    except ValueError:
        return datetime.now().date()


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
            self.log_text.configure(state="normal")
            self.log_text.insert("end", f"[{timestamp}] ", "TIME")
            self.log_text.insert("end", f"[{level}] ", level)
            self.log_text.insert("end", f"{message}\n", level)
            self.log_text.see("end")
            self.log_text.configure(state="disabled")
            
            if self.status_label:
                self.status_label.configure(text=message[:60])
            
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
        """加载配置文件（以默认配置为基底，合并已保存的项，保证新增字段始终存在）"""
        config = self._default_config()
        if self.config_file.exists():
            try:
                with open(self.config_file, 'r', encoding='utf-8') as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    config.update(loaded)
            except Exception as e:
                logger.append(f"加载配置文件出错: {e}", "ERROR")
        return config
    
    def _default_config(self) -> dict:
        return {
            "save_directory": str(Path.home() / "Downloads" / "FileTransfer"),
            "fixed_port_enabled": False,
            "fixed_port": 8000,
            "auto_update_enabled": True,
            "update_last_check": "",
            "max_file_size_mb": MAX_FILE_SIZE_MB_DEFAULT,
            "view_mode": "large",
            "auto_start_server": False,
            "hotspot_enabled": False,
            "hotspot_ssid": "",
            "hotspot_password": "",
            "minimize_to_tray_on_close": True,
            "auto_start_windows": False,
            "show_main_window_on_start": True
        }

    _VALID_VIEW_MODES = ("large", "medium", "small", "details")
    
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
    
    @property
    def auto_update_enabled(self) -> bool:
        return self.config.get("auto_update_enabled", True)
    
    @auto_update_enabled.setter
    def auto_update_enabled(self, value: bool):
        self.config["auto_update_enabled"] = value
        self.save()
    
    @property
    def update_last_check(self) -> str:
        return self.config.get("update_last_check", "")
    
    @update_last_check.setter
    def update_last_check(self, value: str):
        self.config["update_last_check"] = value
        self.save()
    
    @property
    def max_file_size_mb(self) -> int:
        size = self.config.get("max_file_size_mb", MAX_FILE_SIZE_MB_DEFAULT)
        try:
            size = int(size)
        except (TypeError, ValueError):
            return MAX_FILE_SIZE_MB_DEFAULT
        if not (1 <= size <= MAX_FILE_SIZE_MB_LIMIT):
            return MAX_FILE_SIZE_MB_DEFAULT
        return size
    
    @max_file_size_mb.setter
    def max_file_size_mb(self, value: int):
        try:
            value = int(value)
        except (TypeError, ValueError):
            return
        if 1 <= value <= MAX_FILE_SIZE_MB_LIMIT:
            self.config["max_file_size_mb"] = value
            self.save()
    
    @property
    def view_mode(self) -> str:
        mode = self.config.get("view_mode", "large")
        return mode if mode in self._VALID_VIEW_MODES else "large"
    
    @view_mode.setter
    def view_mode(self, value: str):
        if value in self._VALID_VIEW_MODES:
            self.config["view_mode"] = value
            self.save()
    
    @property
    def auto_start_server(self) -> bool:
        return self.config.get("auto_start_server", False)
    
    @auto_start_server.setter
    def auto_start_server(self, value: bool):
        self.config["auto_start_server"] = value
        self.save()

    @property
    def hotspot_enabled(self) -> bool:
        return self.config.get("hotspot_enabled", False)

    @hotspot_enabled.setter
    def hotspot_enabled(self, value: bool):
        self.config["hotspot_enabled"] = value
        self.save()

    @property
    def hotspot_ssid(self) -> str:
        v = self.config.get("hotspot_ssid", "") or ""
        if not v:
            suffix = "".join(random.choices(string.ascii_uppercase + string.digits, k=4))
            v = f"FileTransfer-{suffix}"
            self.config["hotspot_ssid"] = v
            self.save()
        return v

    @hotspot_ssid.setter
    def hotspot_ssid(self, value: str):
        value = (value or "").strip()
        if 1 <= len(value) <= 32:
            self.config["hotspot_ssid"] = value
            self.save()

    @property
    def hotspot_password(self) -> str:
        v = self.config.get("hotspot_password", "") or ""
        if not v or len(v) < 8:
            v = "".join(random.choices(string.ascii_letters + string.digits, k=10))
            self.config["hotspot_password"] = v
            self.save()
        return v

    @hotspot_password.setter
    def hotspot_password(self, value: str):
        value = value or ""
        if 8 <= len(value) <= 63:
            self.config["hotspot_password"] = value
            self.save()

    @property
    def minimize_to_tray_on_close(self) -> bool:
        return self.config.get("minimize_to_tray_on_close", True)

    @minimize_to_tray_on_close.setter
    def minimize_to_tray_on_close(self, value: bool):
        self.config["minimize_to_tray_on_close"] = bool(value)
        self.save()

    @property
    def auto_start_windows(self) -> bool:
        return self.config.get("auto_start_windows", False)

    @auto_start_windows.setter
    def auto_start_windows(self, value: bool):
        self.config["auto_start_windows"] = bool(value)
        self.save()

    @property
    def show_main_window_on_start(self) -> bool:
        return self.config.get("show_main_window_on_start", True)

    @show_main_window_on_start.setter
    def show_main_window_on_start(self, value: bool):
        self.config["show_main_window_on_start"] = bool(value)
        self.save()

# ============================================================
# 全局状态管理
# ============================================================

class AppState:
    """应用状态管理"""
    
    def __init__(self):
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
    
    @property
    def max_file_size_bytes(self) -> int:
        """动态获取单个文件大小上限（字节）"""
        return self.config.max_file_size_mb * 1024 * 1024
    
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
        max_size = app_state.max_file_size_bytes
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
            
            if received > max_size:
                if os.path.exists(filepath):
                    os.remove(filepath)
                logger.append(f"文件过大已拒绝 ({filename})", "ERROR")
                await _json_response(send, 413, {"detail": f"文件大小超过限制 ({app_state.config.max_file_size_mb}MB)"})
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
    
    yield
    
    logger.append("文件传输服务关闭", "INFO")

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
        .view-switcher {
            display: flex;
            align-items: center;
            gap: 6px;
            margin: 16px 0;
            padding: 8px 12px;
            background: #f8f9fa;
            border-radius: 8px;
            flex-wrap: wrap;
        }
        .view-switcher-label {
            font-size: 13px;
            color: #6c757d;
            margin-right: 4px;
        }
        .view-btn {
            padding: 6px 12px;
            border: 1px solid #dee2e6;
            background: white;
            border-radius: 6px;
            cursor: pointer;
            font-size: 13px;
            color: #495057;
            transition: all 0.2s;
            display: flex;
            align-items: center;
            gap: 4px;
        }
        .view-btn:hover {
            background: #e9ecef;
        }
        .view-btn.active {
            background: #667eea;
            color: white;
            border-color: #667eea;
        }
        .file-area {
            min-height: 200px;
        }
        .file-empty {
            text-align: center;
            color: #999;
            padding: 40px 20px;
        }
        .file-list {
            list-style: none;
            margin: 0;
            padding: 0;
        }
        .file-list a {
            color: #667eea;
            text-decoration: none;
            font-weight: 500;
        }
        .file-list a:hover {
            text-decoration: underline;
        }
        /* 大图标视图 */
        .file-area.view-large .file-list {
            display: grid;
            grid-template-columns: repeat(auto-fill, minmax(130px, 1fr));
            gap: 12px;
        }
        .file-area.view-large .file-list li {
            display: flex;
            flex-direction: column;
            align-items: center;
            padding: 12px 8px;
            background: #f8f9fa;
            border-radius: 10px;
            cursor: pointer;
            transition: all 0.2s;
            text-align: center;
        }
        .file-area.view-large .file-list li:hover {
            background: #eef2ff;
            transform: translateY(-2px);
        }
        .file-area.view-large .file-thumb {
            width: 96px;
            height: 96px;
            display: flex;
            align-items: center;
            justify-content: center;
            margin-bottom: 8px;
            border-radius: 8px;
            overflow: hidden;
            background: white;
        }
        .file-area.view-large .file-thumb img {
            width: 100%;
            height: 100%;
            object-fit: cover;
        }
        .file-area.view-large .file-thumb .emoji-icon {
            font-size: 56px;
        }
        .file-area.view-large .file-name {
            font-size: 13px;
            width: 100%;
            overflow: hidden;
            text-overflow: ellipsis;
            display: -webkit-box;
            -webkit-line-clamp: 2;
            -webkit-box-orient: vertical;
            word-break: break-all;
            line-height: 1.3;
        }
        .file-area.view-large .file-meta {
            font-size: 11px;
            color: #999;
            margin-top: 4px;
        }
        .file-area.view-large .file-actions {
            margin-top: 6px;
        }
        .file-area.view-large .icon-download {
            font-size: 12px;
            padding: 3px 10px;
            background: #667eea;
            color: white;
            border-radius: 4px;
            text-decoration: none;
            display: inline-block;
        }
        .file-area.view-large .icon-download:hover {
            background: #764ba2;
        }
        /* 中图标视图 */
        .file-area.view-medium .file-list {
            display: grid;
            grid-template-columns: repeat(auto-fill, minmax(100px, 1fr));
            gap: 10px;
        }
        .file-area.view-medium .file-list li {
            display: flex;
            flex-direction: column;
            align-items: center;
            padding: 10px 6px;
            background: #f8f9fa;
            border-radius: 8px;
            cursor: pointer;
            transition: all 0.2s;
            text-align: center;
        }
        .file-area.view-medium .file-list li:hover {
            background: #eef2ff;
            transform: translateY(-2px);
        }
        .file-area.view-medium .file-thumb {
            width: 64px;
            height: 64px;
            display: flex;
            align-items: center;
            justify-content: center;
            margin-bottom: 6px;
            border-radius: 6px;
            overflow: hidden;
            background: white;
        }
        .file-area.view-medium .file-thumb img {
            width: 100%;
            height: 100%;
            object-fit: cover;
        }
        .file-area.view-medium .file-thumb .emoji-icon {
            font-size: 40px;
        }
        .file-area.view-medium .file-name {
            font-size: 12px;
            width: 100%;
            overflow: hidden;
            text-overflow: ellipsis;
            display: -webkit-box;
            -webkit-line-clamp: 2;
            -webkit-box-orient: vertical;
            word-break: break-all;
            line-height: 1.3;
        }
        .file-area.view-medium .file-actions {
            margin-top: 4px;
        }
        .file-area.view-medium .icon-download {
            font-size: 11px;
            padding: 2px 8px;
            background: #667eea;
            color: white;
            border-radius: 4px;
            text-decoration: none;
            display: inline-block;
        }
        .file-area.view-medium .icon-download:hover {
            background: #764ba2;
        }
        /* 小图标视图 */
        .file-area.view-small .file-list {
            display: grid;
            grid-template-columns: repeat(auto-fill, minmax(80px, 1fr));
            gap: 6px;
        }
        .file-area.view-small .file-list li {
            display: flex;
            flex-direction: column;
            align-items: center;
            padding: 6px 4px;
            background: #f8f9fa;
            border-radius: 6px;
            cursor: pointer;
            transition: background 0.2s;
            text-align: center;
        }
        .file-area.view-small .file-list li:hover {
            background: #eef2ff;
        }
        .file-area.view-small .file-thumb {
            width: 40px;
            height: 40px;
            display: flex;
            align-items: center;
            justify-content: center;
            margin-bottom: 4px;
            border-radius: 4px;
            overflow: hidden;
            background: white;
        }
        .file-area.view-small .file-thumb img {
            width: 100%;
            height: 100%;
            object-fit: cover;
        }
        .file-area.view-small .file-thumb .emoji-icon {
            font-size: 24px;
        }
        .file-area.view-small .file-name {
            font-size: 11px;
            width: 100%;
            overflow: hidden;
            text-overflow: ellipsis;
            white-space: nowrap;
        }
        .file-area.view-small .file-actions {
            margin-top: 2px;
        }
        .file-area.view-small .icon-download {
            font-size: 14px;
            padding: 1px 4px;
            background: #667eea;
            color: white;
            border-radius: 4px;
            text-decoration: none;
            display: inline-block;
            line-height: 1;
        }
        .file-area.view-small .icon-download:hover {
            background: #764ba2;
        }
        /* 详细信息视图 */
        .file-area.view-details .file-list li {
            padding: 10px 12px;
            margin: 4px 0;
            background: #f8f9fa;
            border-radius: 6px;
            display: grid;
            grid-template-columns: 48px 1fr 100px 150px 80px;
            align-items: center;
            gap: 12px;
            transition: background 0.2s;
        }
        .file-area.view-details .file-list li:hover {
            background: #eef2ff;
        }
        .file-area.view-details .file-thumb {
            width: 40px;
            height: 40px;
            display: flex;
            align-items: center;
            justify-content: center;
            border-radius: 4px;
            overflow: hidden;
            background: white;
        }
        .file-area.view-details .file-thumb img {
            width: 100%;
            height: 100%;
            object-fit: cover;
        }
        .file-area.view-details .file-thumb .emoji-icon {
            font-size: 24px;
        }
        .file-area.view-details .file-name {
            overflow: hidden;
            text-overflow: ellipsis;
            white-space: nowrap;
            cursor: pointer;
        }
        .file-area.view-details .file-name:hover {
            color: #667eea;
        }
        .file-area.view-details .file-size {
            color: #6c757d;
            font-size: 13px;
            text-align: right;
        }
        .file-area.view-details .file-date {
            color: #6c757d;
            font-size: 13px;
        }
        .file-area.view-details .file-actions {
            display: flex;
            gap: 8px;
            justify-content: flex-end;
        }
        .file-list-header {
            display: grid;
            grid-template-columns: 48px 1fr 100px 150px 80px;
            gap: 12px;
            padding: 8px 12px;
            font-size: 12px;
            font-weight: 600;
            color: #6c757d;
            border-bottom: 2px solid #e9ecef;
            margin-bottom: 6px;
        }
        .file-actions {
            display: flex;
            gap: 10px;
            align-items: center;
        }
        .btn-delete {
            display: inline-flex;
            align-items: center;
            justify-content: center;
            padding: 3px 10px;
            background: #f44336;
            color: white;
            border-radius: 4px;
            text-decoration: none;
            font-size: 12px;
            cursor: pointer;
            border: none;
            transition: background 0.2s;
        }
        .btn-delete:hover {
            background: #d32f2f;
        }
        .file-area.view-small .btn-delete {
            font-size: 14px;
            padding: 1px 4px;
            line-height: 1;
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
        .preview-modal {
            display: none;
            position: fixed;
            top: 0;
            left: 0;
            width: 100%;
            height: 100%;
            background: rgba(0,0,0,0.85);
            z-index: 9999;
            justify-content: center;
            align-items: center;
            flex-direction: column;
        }
        .preview-modal.active {
            display: flex;
        }
        .preview-header {
            width: 90%;
            max-width: 1000px;
            display: flex;
            justify-content: space-between;
            align-items: center;
            color: white;
            padding: 12px 0;
            gap: 12px;
        }
        .preview-title {
            font-size: 16px;
            word-break: break-all;
            flex: 1;
        }
        .preview-close {
            background: #f44336;
            color: white;
            border: none;
            width: 36px;
            height: 36px;
            border-radius: 50%;
            font-size: 18px;
            cursor: pointer;
            flex-shrink: 0;
        }
        .preview-content {
            width: 90%;
            max-width: 1000px;
            max-height: 85vh;
            background: white;
            border-radius: 8px;
            overflow: auto;
            display: flex;
            align-items: center;
            justify-content: center;
            padding: 10px;
        }
        .preview-content img {
            max-width: 100%;
            max-height: 82vh;
            object-fit: contain;
        }
        .preview-content iframe {
            width: 100%;
            height: 82vh;
            border: none;
        }
        .preview-content video {
            width: 100%;
            max-height: 82vh;
            border: none;
        }
        .preview-content audio {
            width: 100%;
            border: none;
        }
        .preview-content pre {
            width: 100%;
            max-height: 82vh;
            margin: 0;
            padding: 16px;
            white-space: pre-wrap;
            word-break: break-all;
            font-family: 'Consolas', 'Monaco', monospace;
            font-size: 13px;
            line-height: 1.5;
            text-align: left;
            background: #f8f9fa;
            border-radius: 6px;
            overflow: auto;
        }
        .preview-unsupported {
            text-align: center;
            padding: 40px 20px;
            color: #666;
        }
        .preview-unsupported .icon {
            font-size: 64px;
            margin-bottom: 16px;
        }
        .preview-loading {
            color: #667eea;
            font-size: 16px;
            padding: 40px;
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

            <div class="view-switcher">
                <span class="view-switcher-label">视图：</span>
                <button class="view-btn active" data-view="large" onclick="switchView('large')">🖼️ 大图标</button>
                <button class="view-btn" data-view="medium" onclick="switchView('medium')">🗔 中图标</button>
                <button class="view-btn" data-view="small" onclick="switchView('small')">⊞ 小图标</button>
                <button class="view-btn" data-view="details" onclick="switchView('details')">☷ 详细信息</button>
            </div>

            <div class="file-area view-large" id="fileArea">
                <ul class="file-list" id="fileList"></ul>
            </div>

            <button class="btn" id="downloadAllBtn" onclick="downloadAll()" style="display:none;">
                📦 全部下载到手机
            </button>

            <div class="alert alert-info">
                💡 提示：这里显示的是电脑工作目录中的文件，点击图标/文件名可预览，点击下载保存到手机
            </div>
        </div>
    </div>

    <div class="preview-modal" id="previewModal" onclick="closePreview(event)">
        <div class="preview-header">
            <span class="preview-title" id="previewTitle"></span>
            <button class="preview-close" onclick="closePreview()">✕</button>
        </div>
        <div class="preview-content" id="previewContent" onclick="event.stopPropagation()">
            <div class="preview-loading">加载中...</div>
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
        
        let currentView = 'large';

        function switchView(view) {
            currentView = view;
            localStorage.setItem('fileView', view);
            fetch('/api/view', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ view: view })
            }).catch(() => {});
            const fileArea = document.getElementById('fileArea');
            fileArea.className = 'file-area view-' + view;
            document.querySelectorAll('.view-btn').forEach(btn => {
                btn.classList.toggle('active', btn.dataset.view === view);
            });
            renderFileList();
        }

        function getFileIcon(name) {
            const ext = name.split('.').pop().toLowerCase();
            const imageExts = ['jpg', 'jpeg', 'png', 'gif', 'bmp', 'webp', 'svg', 'ico'];
            const pdfExts = ['pdf'];
            const textExts = ['txt', 'md', 'markdown', 'json', 'csv', 'log', 'xml', 'html', 'htm', 'css', 'js', 'py', 'java', 'c', 'cpp', 'h', 'sh', 'bat', 'ini', 'conf', 'yml', 'yaml', 'sql', 'rtf'];
            const audioExts = ['mp3', 'wav', 'ogg', 'm4a', 'aac', 'flac'];
            const videoExts = ['mp4', 'webm', 'ogg', 'mov', 'm4v'];
            const archiveExts = ['zip', 'rar', '7z', 'tar', 'gz', 'bz2'];
            const docExts = ['doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx'];

            if (imageExts.includes(ext)) return '🖼️';
            if (pdfExts.includes(ext)) return '📕';
            if (textExts.includes(ext)) return '📝';
            if (audioExts.includes(ext)) return '🎵';
            if (videoExts.includes(ext)) return '🎬';
            if (archiveExts.includes(ext)) return '🗜️';
            if (docExts.includes(ext)) return '📄';
            return '📎';
        }

        function isImageFile(name) {
            const ext = name.split('.').pop().toLowerCase();
            return ['jpg', 'jpeg', 'png', 'gif', 'bmp', 'webp', 'svg', 'ico'].includes(ext);
        }

        function formatDate(timestamp) {
            if (!timestamp) return '';
            const d = new Date(timestamp * 1000);
            const pad = (n) => String(n).padStart(2, '0');
            return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
        }

        let cachedFiles = [];

        async function loadFileList() {
            try {
                const response = await fetch('/api/files');
                const data = await response.json();
                cachedFiles = data.files || [];

                const fileCount = document.getElementById('fileCount');
                const downloadAllBtn = document.getElementById('downloadAllBtn');

                fileCount.textContent = cachedFiles.length;

                if (cachedFiles.length === 0) {
                    document.getElementById('fileList').innerHTML = '<li class="file-empty">暂无可用文件</li>';
                    downloadAllBtn.style.display = 'none';
                } else {
                    downloadAllBtn.style.display = 'inline-block';
                    renderFileList();
                }
            } catch (error) {
                console.error('加载文件列表失败:', error);
            }
        }

        function renderFileList() {
            const fileList = document.getElementById('fileList');
            if (cachedFiles.length === 0) {
                fileList.innerHTML = '<li class="file-empty">暂无可用文件</li>';
                return;
            }

            if (currentView === 'details') {
                fileList.innerHTML = `
                    <li class="file-list-header">
                        <span></span>
                        <span>名称</span>
                        <span style="text-align:right;">大小</span>
                        <span>修改时间</span>
                        <span style="text-align:right;">操作</span>
                    </li>
                ` + cachedFiles.map(file => {
                    const size = formatFileSize(file.size);
                    const date = formatDate(file.mtime);
                    const safeName = file.name.replace(/'/g, "\\'");
                    const previewUrl = file.preview_link || `/preview/${encodeURIComponent(file.name)}`;
                    const thumbUrl = file.thumbnail_link || previewUrl;
                    const thumb = file.is_image
                        ? `<img src="${thumbUrl}" alt="${file.name}" loading="lazy" onerror="this.parentNode.innerHTML='<span class=\\'emoji-icon\\'>${getFileIcon(file.name)}</span>'">`
                        : `<span class="emoji-icon">${getFileIcon(file.name)}</span>`;
                    return `<li>
                        <div class="file-thumb" onclick="previewFile('${safeName}', '${previewUrl}')" title="${file.name}">${thumb}</div>
                        <span class="file-name" onclick="previewFile('${safeName}', '${previewUrl}')" title="${file.name}">${file.name}</span>
                        <span class="file-size">${size}</span>
                        <span class="file-date">${date}</span>
                        <span class="file-actions">
                            <a href="${file.download_link}" download="${file.name}">下载</a>
                            <button class="btn-delete" onclick="deleteFile('${safeName}')" title="删除">删除</button>
                        </span>
                    </li>`;
                }).join('');
                return;
            }

            // 大图标 / 中图标 / 小图标 视图
            const dlText = currentView === 'small' ? '⬇️' : '⬇️ 下载';
            const delText = currentView === 'small' ? '✕' : '删除';
            fileList.innerHTML = cachedFiles.map(file => {
                const size = formatFileSize(file.size);
                const safeName = file.name.replace(/'/g, "\\'");
                const previewUrl = file.preview_link || `/preview/${encodeURIComponent(file.name)}`;
                const thumbUrl = file.thumbnail_link || previewUrl;
                const thumb = file.is_image
                    ? `<img src="${thumbUrl}" alt="${file.name}" loading="lazy" onerror="this.parentNode.innerHTML='<span class=\\'emoji-icon\\'>${getFileIcon(file.name)}</span>'">`
                    : `<span class="emoji-icon">${getFileIcon(file.name)}</span>`;
                return `<li onclick="previewFile('${safeName}', '${previewUrl}')" title="${file.name}">
                    <div class="file-thumb">${thumb}</div>
                    <span class="file-name">${file.name}</span>
                    <span class="file-meta">${size}</span>
                    <span class="file-actions" onclick="event.stopPropagation()">
                        <a href="${file.download_link}" download="${file.name}" class="icon-download" title="下载">${dlText}</a>
                        <button class="btn-delete" onclick="deleteFile('${safeName}')" title="删除">${delText}</button>
                    </span>
                </li>`;
            }).join('');
        }

        function formatFileSize(bytes) {
            if (bytes === 0) return '0 B';
            const k = 1024;
            const sizes = ['B', 'KB', 'MB', 'GB'];
            const i = Math.floor(Math.log(bytes) / Math.log(k));
            return parseFloat((bytes / Math.pow(k, i)).toFixed(2)) + ' ' + sizes[i];
        }

        function getFileType(name) {
            const ext = name.split('.').pop().toLowerCase();
            const imageExts = ['jpg', 'jpeg', 'png', 'gif', 'bmp', 'webp', 'svg', 'ico'];
            const pdfExts = ['pdf'];
            const textExts = ['txt', 'md', 'markdown', 'json', 'csv', 'log', 'xml', 'html', 'htm', 'css', 'js', 'py', 'java', 'c', 'cpp', 'h', 'sh', 'bat', 'ini', 'conf', 'yml', 'yaml', 'sql', 'rtf'];
            const audioExts = ['mp3', 'wav', 'ogg', 'm4a', 'aac', 'flac'];
            const videoExts = ['mp4', 'webm', 'ogg', 'mov', 'm4v'];

            if (imageExts.includes(ext)) return 'image';
            if (pdfExts.includes(ext)) return 'pdf';
            if (textExts.includes(ext)) return 'text';
            if (audioExts.includes(ext)) return 'audio';
            if (videoExts.includes(ext)) return 'video';
            return 'unsupported';
        }

        async function previewFile(name, url) {
            const modal = document.getElementById('previewModal');
            const title = document.getElementById('previewTitle');
            const content = document.getElementById('previewContent');
            const type = getFileType(name);

            title.textContent = name;
            content.innerHTML = '<div class="preview-loading">加载中...</div>';
            modal.classList.add('active');

            if (type === 'image') {
                content.innerHTML = `<img src="${url}" alt="${name}" onerror="previewError()">`;
            } else if (type === 'pdf') {
                content.innerHTML = `<iframe src="${url}"></iframe>`;
            } else if (type === 'audio') {
                content.innerHTML = `<audio controls src="${url}"></audio>`;
            } else if (type === 'video') {
                content.innerHTML = `<video controls src="${url}"></video>`;
            } else if (type === 'text') {
                try {
                    const resp = await fetch(url);
                    if (!resp.ok) throw new Error('加载失败');
                    const text = await resp.text();
                    content.innerHTML = `<pre></pre>`;
                    content.querySelector('pre').textContent = text;
                } catch (e) {
                    previewError();
                }
            } else {
                content.innerHTML = `
                    <div class="preview-unsupported">
                        <div class="icon">📄</div>
                        <p>该文件类型暂不支持在线预览</p>
                        <p style="margin-top:8px;color:#999;font-size:13px;">请点击「下载」查看文件内容</p>
                    </div>`;
            }
        }

        function previewError() {
            const content = document.getElementById('previewContent');
            content.innerHTML = `
                <div class="preview-unsupported">
                    <div class="icon">⚠️</div>
                    <p>预览加载失败</p>
                </div>`;
        }

        function closePreview(event) {
            if (event && event.target.closest('.preview-content')) return;
            const modal = document.getElementById('previewModal');
            modal.classList.remove('active');
            const content = document.getElementById('previewContent');
            content.innerHTML = '<div class="preview-loading">加载中...</div>';
        }

        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape') closePreview();
        });

        async function deleteFile(name) {
            if (!confirm(`确定要删除文件「${name}」吗？此操作不可撤销。`)) {
                return;
            }
            try {
                const response = await fetch(`/files/${encodeURIComponent(name)}`, {
                    method: 'DELETE'
                });
                const data = await response.json();
                if (response.ok) {
                    await loadFileList();
                } else {
                    alert(`删除失败：${data.detail || '未知错误'}`);
                }
            } catch (error) {
                alert(`删除失败：${error.message}`);
            }
        }

        async function downloadAll() {
            window.location.href = '/download_all';
        }

        // 页面加载时从服务器获取保存的视图并刷新文件列表
        window.addEventListener('load', async () => {
            try {
                const resp = await fetch('/api/view');
                const data = await resp.json();
                if (data.view) {
                    currentView = data.view;
                }
            } catch (e) {
                currentView = localStorage.getItem('fileView') || 'large';
            }
            switchView(currentView);
            loadFileList();
        });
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
    max_size = app_state.max_file_size_bytes
    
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
                if file_size > max_size:
                    await f.close()
                    if os.path.exists(filepath):
                        os.remove(filepath)
                    raise HTTPException(
                        status_code=413,
                        detail=f"文件大小超过限制 ({app_state.config.max_file_size_mb}MB)"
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

@app.delete("/files/{filename}")
async def delete_file(filename: str):
    """删除工作目录中的指定文件"""
    save_dir = app_state.save_directory
    real_save_dir = os.path.realpath(save_dir)

    filepath = os.path.normpath(os.path.join(save_dir, filename))
    real_filepath = os.path.realpath(filepath)

    if not real_filepath.startswith(real_save_dir + os.sep) and real_filepath != real_save_dir:
        raise HTTPException(status_code=403, detail="非法的文件路径")

    if not os.path.exists(real_filepath):
        raise HTTPException(status_code=404, detail="文件不存在")

    if not os.path.isfile(real_filepath):
        raise HTTPException(status_code=400, detail="只能删除文件")

    try:
        os.remove(real_filepath)
        logger.append(f"已删除文件: {filename}", "WARN")
        return {"status": "success", "message": f"已删除 {filename}"}
    except PermissionError:
        raise HTTPException(status_code=500, detail="没有权限删除该文件")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"删除失败: {str(e)}")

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

@app.get("/preview/{filename}")
async def preview_file(filename: str):
    """预览单个文件（内联显示，浏览器可直接渲染图片/PDF/文本等）"""
    save_dir = app_state.save_directory

    filepath = os.path.normpath(os.path.join(save_dir, filename))
    real_save_dir = os.path.realpath(save_dir)
    real_filepath = os.path.realpath(filepath)

    if not real_filepath.startswith(real_save_dir + os.sep) and real_filepath != real_save_dir:
        raise HTTPException(status_code=403, detail="非法的文件路径")

    if not os.path.exists(real_filepath):
        raise HTTPException(status_code=404, detail="文件不存在")

    mime_type, _ = mimetypes.guess_type(real_filepath)
    if mime_type is None:
        mime_type = "application/octet-stream"

    return FileResponse(
        real_filepath,
        media_type=mime_type
    )

_thumbnail_cache = {}
_THUMBNAIL_MAX_SIZE = 256

@app.get("/thumbnail/{filename}")
async def thumbnail_file(filename: str):
    """生成图片缩略图（用于图标视图快速预览）"""
    save_dir = app_state.save_directory

    filepath = os.path.normpath(os.path.join(save_dir, filename))
    real_save_dir = os.path.realpath(save_dir)
    real_filepath = os.path.realpath(filepath)

    if not real_filepath.startswith(real_save_dir + os.sep) and real_filepath != real_save_dir:
        raise HTTPException(status_code=403, detail="非法的文件路径")

    if not os.path.exists(real_filepath):
        raise HTTPException(status_code=404, detail="文件不存在")

    ext = os.path.splitext(filename)[1].lower()
    if ext not in ('.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp', '.ico'):
        raise HTTPException(status_code=415, detail="非图片文件")

    try:
        stat = os.stat(real_filepath)
        cache_key = (real_filepath, stat.st_mtime, stat.st_size)
        cached = _thumbnail_cache.get(cache_key)
        if cached is not None:
            return Response(content=cached, media_type="image/jpeg")

        with Image.open(real_filepath) as img:
            img.thumbnail((_THUMBNAIL_MAX_SIZE, _THUMBNAIL_MAX_SIZE))
            if img.mode in ("RGBA", "P", "LA"):
                img = img.convert("RGB")
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=80)
            data = buf.getvalue()

        if len(_thumbnail_cache) > 200:
            _thumbnail_cache.pop(next(iter(_thumbnail_cache)))
        _thumbnail_cache[cache_key] = data
        return Response(content=data, media_type="image/jpeg")
    except Exception:
        raise HTTPException(status_code=500, detail="缩略图生成失败")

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
    try:
        loop = asyncio.get_event_loop()
        loop.stop()
    except Exception:
        pass

@app.get("/api/status")
async def get_status():
    """获取服务状态"""
    save_dir = app_state.save_directory
    files = list_save_directory_files(save_dir)

    return {
        "pending_files": len(files),
        "save_directory": app_state.save_directory
    }

@app.get("/api/view")
async def get_view_mode():
    """获取当前文件视图模式"""
    return {"view": app_state.config.view_mode}

@app.post("/api/view")
async def set_view_mode(request: Request):
    """设置文件视图模式并持久化到配置文件"""
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="请求体必须是JSON")
    view = data.get("view", "")
    if not view:
        raise HTTPException(status_code=400, detail="缺少 view 参数")
    if view not in ConfigManager._VALID_VIEW_MODES:
        raise HTTPException(status_code=400, detail=f"无效的视图模式: {view}")
    app_state.config.view_mode = view
    logger.append(f"视图模式已更改为: {view}", "INFO")
    return {"status": "ok", "view": app_state.config.view_mode}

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
    
    image_exts = {'.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp', '.ico'}
    
    for filename in os.listdir(save_dir):
        filepath = os.path.join(save_dir, filename)
        if os.path.isfile(filepath) and not filename.startswith('.'):
            stat = os.stat(filepath)
            ext = os.path.splitext(filename)[1].lower()
            entry = {
                "name": filename,
                "download_link": f"/download/{quote(filename)}",
                "preview_link": f"/preview/{quote(filename)}",
                "size": stat.st_size,
                "mtime": stat.st_mtime,
                "is_image": ext in image_exts
            }
            if entry["is_image"]:
                entry["thumbnail_link"] = f"/thumbnail/{quote(filename)}"
            files.append(entry)
    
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

def _circled_index(n: int) -> str:
    """返回带圈数字序号（1→①），超过 20 回退为普通数字"""
    if 1 <= n <= 20:
        return chr(0x2460 + n - 1)
    return str(n)

def get_local_ip() -> str:
    """获取本机局域网IP（默认路由对应的主 IP）"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"

def _is_valid_lan_ip(ip: str) -> bool:
    """判断是否为可用的局域网 IPv4（排除回环、链路本地、IPv6、0.0.0.0）"""
    if not ip or ":" in ip:
        return False
    parts = ip.split(".")
    if len(parts) != 4:
        return False
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return False
    if any(n < 0 or n > 255 for n in nums):
        return False
    if nums[0] == 127:
        return False
    if nums[0] == 169 and nums[1] == 254:
        return False
    if nums[0] == 0:
        return False
    return True

def _get_ips_from_platform_cmd() -> list[str]:
    """通过解析平台命令输出补充获取本机 IP（多网卡场景）"""
    ips: list[str] = []
    ip_re = re.compile(r"(\d{1,3}(?:\.\d{1,3}){3})")
    try:
        if sys.platform == "win32":
            out = subprocess.run(["ipconfig"], capture_output=True, text=True, timeout=3).stdout
            for line in out.splitlines():
                if "IPv4" in line:
                    m = ip_re.search(line)
                    if m and _is_valid_lan_ip(m.group(1)):
                        ips.append(m.group(1))
        elif sys.platform == "darwin":
            out = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=3).stdout
            for line in out.splitlines():
                m = re.search(r"inet\s+(\d{1,3}(?:\.\d{1,3}){3})", line)
                if m and _is_valid_lan_ip(m.group(1)):
                    ips.append(m.group(1))
        else:
            try:
                out = subprocess.run(["ip", "-4", "-o", "addr", "show"], capture_output=True, text=True, timeout=3).stdout
            except Exception:
                out = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=3).stdout
            for line in out.splitlines():
                m = re.search(r"inet\s+(\d{1,3}(?:\.\d{1,3}){3})", line)
                if m and _is_valid_lan_ip(m.group(1)):
                    ips.append(m.group(1))
    except Exception:
        pass
    return ips

def get_all_local_ips() -> list[str]:
    """获取本机所有局域网 IPv4 地址（支持多网卡）。
    去重后返回，默认路由对应的主 IP 排在最前。"""
    primary = get_local_ip()
    found: list[str] = []

    try:
        import netifaces  # type: ignore
        for iface in netifaces.interfaces():
            addrs = netifaces.ifaddresses(iface).get(netifaces.AF_INET, [])
            for a in addrs:
                ip = a.get("addr")
                if ip and _is_valid_lan_ip(ip):
                    found.append(ip)
    except Exception:
        pass

    if not found:
        try:
            import psutil  # type: ignore
            for addrs in psutil.net_if_addrs().values():
                for a in addrs:
                    if a.family == socket.AF_INET and _is_valid_lan_ip(a.address):
                        found.append(a.address)
        except Exception:
            pass

    try:
        _, _, addrlist = socket.gethostbyname_ex(socket.gethostname())
        for ip in addrlist:
            if _is_valid_lan_ip(ip):
                found.append(ip)
    except Exception:
        pass

    found.extend(_get_ips_from_platform_cmd())

    seen: set[str] = set()
    result: list[str] = []
    for ip in [primary] + found:
        if ip and ip not in seen and _is_valid_lan_ip(ip):
            seen.add(ip)
            result.append(ip)
    return result

def find_available_port() -> int:
    """查找一个可用的随机端口"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("0.0.0.0", 0))
        return s.getsockname()[1]

# ============================================================
# 移动热点管理（Windows 10/11 原生 API，无需管理员权限）
# ============================================================

HOTSPOT_PS_SCRIPT = r'''param(
    [string]$Mode = "",
    [string]$Ssid = "",
    [string]$Passphrase = ""
)
$ErrorActionPreference = "Stop"
try {
    [void][Windows.Networking.Connectivity.NetworkInformation, Windows.Networking.Connectivity, ContentType=WindowsRuntime]
    [void][Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager, Windows.Networking.NetworkOperators, ContentType=WindowsRuntime]
    [void][Windows.Networking.NetworkOperators.NetworkOperatorTetheringAccessPointConfiguration, Windows.Networking.NetworkOperators, ContentType=WindowsRuntime]
} catch {
    Write-Output "ERR:winrt_unavailable"
    exit 0
}
function Wait-Async($op) {
    while ($op.Status -eq 0) { Start-Sleep -Milliseconds 100 }
    if ($op.Status -eq 2) { throw "canceled" }
    if ($op.Status -eq 3) {
        $e = $op.ErrorCode
        if ($e) { throw $e.Message } else { throw "failed" }
    }
}
function Get-Mgr {
    $p = [Windows.Networking.Connectivity.NetworkInformation]::GetInternetConnectionProfile()
    if ($null -eq $p) { return $null }
    return [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::CreateFromConnectionProfile($p)
}
function Get-Hotspot-IP {
    $ips = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object {
        $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" -and $_.PrefixOrigin -ne "WellKnown"
    }
    foreach ($ip in $ips) {
        $ad = Get-NetAdapter -InterfaceIndex $ip.InterfaceIndex -ErrorAction SilentlyContinue
        if ($ad -and $ad.InterfaceDescription -match "Wi-Fi Direct|Hosted Network|Direct Virtual Adapter") {
            return $ip.IPAddress
        }
    }
    return $null
}
try {
    switch ($Mode) {
        "probe" {
            $m = Get-Mgr
            if ($null -eq $m) { Write-Output "ERR:no_profile"; exit 0 }
            Write-Output ("STATE:" + $m.TetheringOperationalState.ToString())
            $ip = Get-Hotspot-IP
            if ($ip) { Write-Output ("IP:" + $ip) }
            Write-Output "OK"
        }
        "start" {
            $m = Get-Mgr
            if ($null -eq $m) { Write-Output "ERR:no_profile"; exit 0 }
            if ($Ssid -and $Passphrase) {
                $cfg = New-Object Windows.Networking.NetworkOperators.NetworkOperatorTetheringAccessPointConfiguration
                $cfg.Ssid = $Ssid
                $cfg.Passphrase = $Passphrase
                Wait-Async ($m.ConfigureAccessPointAsync($cfg))
            }
            Wait-Async ($m.StartTetheringAsync())
            $ip = $null
            for ($i = 0; $i -lt 30; $i++) {
                Start-Sleep -Milliseconds 500
                $st = (Get-Mgr).TetheringOperationalState.ToString()
                if ($st -eq "On") {
                    $ip = Get-Hotspot-IP
                    if ($ip) { break }
                }
            }
            if ($ip) {
                Write-Output ("IP:" + $ip)
                Write-Output "OK"
            } else {
                Write-Output ("STATE:" + (Get-Mgr).TetheringOperationalState.ToString())
                Write-Output "ERR:no_ip"
            }
        }
        "stop" {
            $m = Get-Mgr
            if ($null -eq $m) { Write-Output "ERR:no_profile"; exit 0 }
            Wait-Async ($m.StopTetheringAsync())
            for ($i = 0; $i -lt 20; $i++) {
                Start-Sleep -Milliseconds 300
                if ((Get-Mgr).TetheringOperationalState.ToString() -ne "On") { break }
            }
            Write-Output ("STATE:" + (Get-Mgr).TetheringOperationalState.ToString())
            Write-Output "OK"
        }
        "ip" {
            $ip = Get-Hotspot-IP
            if ($ip) { Write-Output ("IP:" + $ip); Write-Output "OK" } else { Write-Output "ERR:no_ip" }
        }
        default { Write-Output "ERR:bad_mode" }
    }
} catch {
    Write-Output ("ERR:" + $_.Exception.Message)
}
'''


class HotspotManager:
    """通过 Windows 原生移动热点 API（WinRT）控制本机热点。
    仅支持 Windows 10/11，无需管理员权限。启停通过 PowerShell 调用 WinRT 实现。"""

    SUPPORTED = sys.platform == "win32"

    _ERROR_MSGS = {
        "winrt_unavailable": "系统不支持移动热点 API（需要 Windows 10/11）",
        "no_profile": "未检测到可用的网络连接，无法开启热点",
        "no_ip": "热点已开启但未能获取到热点地址，请检查无线网卡是否支持",
        "unsupported_platform": "热点功能仅支持 Windows 系统",
        "bad_mode": "内部错误：无效的热点指令",
    }

    def __init__(self):
        self._script_path: str | None = None
        self._lock = threading.Lock()

    def _ensure_script(self) -> str:
        if self._script_path and os.path.exists(self._script_path):
            return self._script_path
        path = os.path.join(tempfile.gettempdir(), f"{APP_NAME}_hotspot.ps1")
        # 以带 BOM 的 UTF-8 写入，避免 PowerShell 5.1 在中文系统上按 GBK 解码导致乱码
        with open(path, "w", encoding="utf-8-sig") as f:
            f.write(HOTSPOT_PS_SCRIPT)
        self._script_path = path
        return path

    def _run(self, mode: str, ssid: str = "", passphrase: str = "", timeout: int = 45) -> dict:
        result = {"ok": False, "state": "", "ip": "", "error": ""}
        if not self.SUPPORTED:
            result["error"] = "unsupported_platform"
            return result
        try:
            script = self._ensure_script()
        except Exception as e:
            result["error"] = f"写入辅助脚本失败: {e}"
            return result
        args = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", script, "-Mode", mode]
        if ssid:
            args += ["-Ssid", ssid]
        if passphrase:
            args += ["-Passphrase", passphrase]
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.run(args, capture_output=True, text=True,
                                  timeout=timeout, creationflags=creationflags)
        except subprocess.TimeoutExpired:
            result["error"] = "操作超时"
            return result
        except Exception as e:
            result["error"] = f"调用 PowerShell 失败: {e}"
            return result
        for line in (proc.stdout or "").splitlines():
            line = line.strip()
            if not line:
                continue
            if line.startswith("ERR:"):
                result["error"] = line[4:]
            elif line.startswith("STATE:"):
                result["state"] = line[6:]
            elif line.startswith("IP:"):
                result["ip"] = line[3:]
            elif line == "OK":
                result["ok"] = True
        return result

    def _translate_error(self, error: str) -> str:
        if not error:
            return "未知错误"
        return self._ERROR_MSGS.get(error, error)

    def probe(self) -> dict:
        return self._run("probe")

    def start(self, ssid: str, passphrase: str) -> tuple[bool, str]:
        """开启热点。返回 (是否成功, 成功时为热点 IP，失败时为错误信息)。"""
        with self._lock:
            r = self._run("start", ssid=ssid, passphrase=passphrase)
            if r["ok"] and r["ip"]:
                return True, r["ip"]
            return False, self._translate_error(r["error"])

    def stop(self) -> bool:
        with self._lock:
            r = self._run("stop", timeout=30)
            return r["ok"]

    def get_ip(self) -> str:
        r = self._run("ip", timeout=15)
        return r["ip"] if r["ok"] else ""

# ============================================================
# 开机自启管理（Windows 注册表）
# ============================================================

_RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
_REG_VALUE_NAME = APP_NAME

def _get_startup_command() -> str:
    """获取开机自启时运行的命令行"""
    if getattr(sys, 'frozen', False):
        return f'"{sys.executable}"'
    return f'"{sys.executable}" "{os.path.abspath(__file__)}"'

def is_auto_start_enabled() -> bool:
    if sys.platform != "win32":
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY_PATH, 0, winreg.KEY_READ) as key:
            winreg.QueryValueEx(key, _REG_VALUE_NAME)
            return True
    except FileNotFoundError:
        return False
    except OSError:
        return False

def set_auto_start(enabled: bool) -> bool:
    if sys.platform != "win32":
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, _REG_VALUE_NAME, 0, winreg.REG_SZ, _get_startup_command())
            else:
                try:
                    winreg.DeleteValue(key, _REG_VALUE_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError as e:
        logger.append(f"设置开机自启失败: {e}", "ERROR")
        return False

# ============================================================
# 系统托盘
# ============================================================

def _resolve_app_icon_path():
    """查找应用图标文件路径，兼容开发环境与 PyInstaller 打包环境"""
    candidates = []
    if getattr(sys, 'frozen', False):
        meipass = getattr(sys, '_MEIPASS', None)
        if meipass:
            candidates.append(os.path.join(meipass, 'app_icon.ico'))
        try:
            candidates.append(os.path.join(os.path.dirname(sys.executable), 'app_icon.ico'))
        except Exception:
            pass
    try:
        candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'app_icon.ico'))
    except Exception:
        pass
    for path in candidates:
        if path and os.path.exists(path):
            return path
    return None


class TrayIcon:
    """系统托盘图标管理"""

    def __init__(self, ui):
        self.ui = ui
        self.icon = None
        self._thread = None
        self._running = False
        self._menu = None
        self._qr_window = None
        self._qr_index = 0
        self._qr_img_label = None
        self._qr_url_label = None
        self._qr_prev_btn = None
        self._qr_next_btn = None

    def _create_icon_image(self):
        size = 64
        icon_path = _resolve_app_icon_path()
        if icon_path:
            try:
                img = Image.open(icon_path)
                img = img.convert("RGBA")
                if img.size != (size, size):
                    img = img.resize((size, size), Image.LANCZOS)
                return img
            except Exception:
                pass
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        from PIL import ImageDraw
        draw = ImageDraw.Draw(img)
        draw.ellipse((4, 4, size - 4, size - 4), fill=(0x00, 0x78, 0xd7))
        draw.rectangle((20, 14, 44, 20), fill="white")
        draw.rectangle((16, 18, 48, 48), fill="white")
        draw.rectangle((24, 26, 40, 38), fill=(0x00, 0x78, 0xd7))
        return img

    def _make_menu(self):
        is_running = self.ui.server_running
        status_text = "运行中" if is_running else "未启动"

        items = []
        items.append(pystray.MenuItem(
            lambda item: f"状态: {status_text}",
            None, enabled=False,
        ))
        if is_running and self.ui.urls:
            for url in self.ui.urls:
                items.append(pystray.MenuItem(
                    lambda item, u=url: f"  {u}",
                    (lambda u: lambda icon, item: self.ui.root.after(
                        0, lambda: self._tray_copy_url(u)))(url),
                ))
        items.append(pystray.Menu.SEPARATOR)
        items.append(pystray.MenuItem("显示二维码", self._on_show_qr))
        items.append(pystray.MenuItem("显示主窗口", self._on_show_window, default=True))
        items.append(pystray.MenuItem(
            lambda item: "停止服务" if is_running else "启动服务",
            self._on_toggle_server,
        ))
        items.append(pystray.MenuItem("打开保存目录", self._on_open_dir))
        items.append(pystray.MenuItem("设置保存目录", self._on_set_dir))
        items.append(pystray.MenuItem("设置", self._on_settings))
        items.append(pystray.Menu.SEPARATOR)
        items.append(pystray.MenuItem("退出", self._on_quit))

        return pystray.Menu(*items)

    def _tray_copy_url(self, url):
        try:
            self.ui.copy_url(url)
            self.notify(f"已复制: {url}", APP_NAME)
        except Exception:
            pass

    def update_menu(self):
        if not self.icon:
            return
        try:
            self.icon.menu = self._make_menu()
        except Exception as e:
            logger.append(f"更新托盘菜单失败: {e}", "ERROR")

    def update_tooltip(self):
        if not self.icon:
            return
        try:
            if self.ui.server_running and self.ui.url:
                self.icon.title = f"{APP_NAME} - 运行中: {self.ui.url}"
            else:
                self.icon.title = f"{APP_NAME} - 未启动"
        except Exception:
            pass

    def start(self):
        if self._running:
            return
        try:
            image = self._create_icon_image()
            self.icon = pystray.Icon(APP_NAME, image, f"{APP_NAME} - 未启动", self._make_menu())
            self._running = True
            self._thread = threading.Thread(target=self.icon.run, daemon=True)
            self._thread.start()
            logger.append("系统托盘已启动", "INFO")
        except Exception as e:
            logger.append(f"启动托盘失败: {e}", "ERROR")
            self._running = False
            self.icon = None

    def stop(self):
        if self.icon:
            try:
                self.icon.stop()
            except Exception:
                pass
        self._running = False
        self.icon = None

    def _on_show_window(self, icon=None, item=None):
        self.ui.root.after(0, self._restore_window)

    def _restore_window(self):
        try:
            self.ui.root.attributes('-alpha', 1.0)
            self.ui.root.deiconify()
            self.ui.root.lift()
            self.ui.root.focus_force()
            self.ui.root.attributes('-topmost', True)
            self.ui.root.after(200, lambda: self.ui.root.attributes('-topmost', False))
        except Exception:
            pass

    def _on_toggle_server(self, icon=None, item=None):
        self.ui.root.after(0, self._do_toggle_server)

    def _do_toggle_server(self):
        if self.ui.server_running:
            self.ui.stop_server()
        else:
            self.ui.start_server()
        if self._qr_window and self._qr_window.winfo_exists():
            self._refresh_qr_window()

    def _on_open_dir(self, icon=None, item=None):
        self.ui.root.after(0, self.ui.open_directory)

    def _on_set_dir(self, icon=None, item=None):
        self.ui.root.after(0, self.ui.browse_directory)

    def _on_settings(self, icon=None, item=None):
        self.ui.root.after(0, self._open_settings)

    def _open_settings(self):
        self._restore_window()
        self.ui._show_page("settings")

    def _on_show_qr(self, icon=None, item=None):
        self.ui.root.after(0, self._show_or_refresh_qr)

    def _show_or_refresh_qr(self):
        if self._qr_window and self._qr_window.winfo_exists():
            self._qr_window.lift()
            self._qr_window.focus_force()
            self._refresh_qr_window()
        else:
            self._show_qr_popup()

    def _show_qr_popup(self):
        win = ctk.CTkToplevel(self.ui.root)
        self._qr_window = win
        win.title(f"{APP_NAME}")
        win.resizable(False, False)
        win.attributes('-topmost', True)
        win.transient(self.ui.root)

        qr_size = 160
        btn_size = 28
        outer_pad = 4
        gap = 2
        url_h = 28
        w = outer_pad * 2 + btn_size * 2 + qr_size + gap * 2 + 4
        h = outer_pad * 2 + qr_size + url_h + 4
        win.geometry(f"{w}x{h}")
        win.minsize(w, h)

        win.update_idletasks()
        sw = win.winfo_screenwidth()
        sh = win.winfo_screenheight()
        x = sw - w - 16
        y = sh - h - 60
        if x < 0:
            x = (sw - w) // 2
        win.geometry(f"+{x}+{y}")

        self._qr_prev_btn = ctk.CTkButton(
            win, text="‹", width=btn_size, height=btn_size,
            font=ctk.CTkFont(family="Segoe UI", size=20, weight="bold"),
            fg_color="transparent", hover_color=("#e0e0e0", "#3a3a3a"),
            text_color=self.ui.TEXT_PRIMARY, corner_radius=btn_size // 2,
            command=lambda: self._qr_go(-1),
        )
        self._qr_prev_btn.grid(row=0, column=0, padx=(outer_pad, gap), pady=(outer_pad, 0), sticky="w")

        qr_box = ctk.CTkFrame(win, width=qr_size, height=qr_size, corner_radius=6,
                              fg_color=("#f5f5f5", "#2e2e2e"))
        qr_box.grid(row=0, column=1, padx=gap, pady=(outer_pad, 0))
        qr_box.grid_propagate(False)

        self._qr_img_label = ctk.CTkLabel(qr_box, text="")
        self._qr_img_label.pack(expand=True)

        self._qr_next_btn = ctk.CTkButton(
            win, text="›", width=btn_size, height=btn_size,
            font=ctk.CTkFont(family="Segoe UI", size=20, weight="bold"),
            fg_color="transparent", hover_color=("#e0e0e0", "#3a3a3a"),
            text_color=self.ui.TEXT_PRIMARY, corner_radius=btn_size // 2,
            command=lambda: self._qr_go(1),
        )
        self._qr_next_btn.grid(row=0, column=2, padx=(gap, outer_pad), pady=(outer_pad, 0), sticky="e")

        self._qr_url_label = ctk.CTkLabel(
            win, text="", anchor="center", justify="center",
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            text_color=self.ui.ACCENT_COLOR, cursor="hand2", wraplength=qr_size,
        )
        self._qr_url_label.grid(row=1, column=0, columnspan=3, sticky="ew",
                                padx=outer_pad, pady=(outer_pad, outer_pad))
        self._qr_url_label.bind("<Button-1>", lambda e: self._qr_copy_url())

        win.grid_columnconfigure(0, weight=0)
        win.grid_columnconfigure(1, weight=0)
        win.grid_columnconfigure(2, weight=0)

        win.protocol("WM_DELETE_WINDOW", lambda: win.destroy())

        self._qr_index = 0
        self._refresh_qr_window()

    def _qr_go(self, delta):
        urls = self.ui.urls if self.ui.server_running else []
        if not urls:
            return
        self._qr_index = (self._qr_index + delta) % len(urls)
        self._refresh_qr_content()

    def _qr_copy_url(self):
        urls = self.ui.urls if self.ui.server_running else []
        if urls and 0 <= self._qr_index < len(urls):
            self.ui.copy_url(urls[self._qr_index])
            orig = self._qr_url_label.cget("text_color")
            self._qr_url_label.configure(text_color="#27ae60")
            self._qr_window.after(1200, lambda: self._qr_url_label.configure(text_color=orig))

    def _refresh_qr_window(self):
        if not (self._qr_window and self._qr_window.winfo_exists()):
            return
        self._refresh_qr_content()

    def _refresh_qr_content(self):
        if not (self._qr_window and self._qr_window.winfo_exists()):
            return

        is_running = self.ui.server_running
        urls = self.ui.urls if is_running else []
        total = len(urls)

        if is_running and total > 0:
            if self._qr_index >= total:
                self._qr_index = 0

            url = urls[self._qr_index]

            try:
                qr_img = get_qr_image(url).resize((160, 160))
                qr_ctk = ctk.CTkImage(light_image=qr_img, dark_image=qr_img, size=(160, 160))
                self._qr_img_label.configure(image=qr_ctk, text="")
                self._qr_img_label.image = qr_ctk
            except Exception:
                self._qr_img_label.configure(image=None, text="二维码\n生成失败",
                                             text_color=self.ui.TEXT_SECONDARY)

            self._qr_url_label.configure(text=url)
            self._qr_prev_btn.configure(state="normal" if total > 1 else "disabled")
            self._qr_next_btn.configure(state="normal" if total > 1 else "disabled")
        else:
            self._qr_img_label.configure(image=None, text="服务未启动",
                                         text_color=self.ui.TEXT_SECONDARY,
                                         font=ctk.CTkFont(family="Segoe UI", size=12))
            self._qr_url_label.configure(text="")
            self._qr_prev_btn.configure(state="disabled")
            self._qr_next_btn.configure(state="disabled")

    def _on_quit(self, icon=None, item=None):
        self.ui.root.after(0, self.ui._force_quit_from_tray)

    def notify(self, message, title=None):
        if not self.icon or not self._running:
            return
        try:
            self.icon.notify(message, title or APP_NAME)
        except Exception:
            pass

    def show_notification(self):
        if self.ui.server_running and self.ui.url:
            self.notify("已最小化到托盘，服务继续运行", f"{APP_NAME} - 运行中")
        else:
            self.notify("已最小化到托盘", APP_NAME)

# ============================================================
# Tkinter UI
# ============================================================

class ServerUI:
    
    ACCENT_COLOR = "#0078d7"
    ACCENT_HOVER = "#106ebe"
    BG_CONTENT = ("#f3f3f3", "#202020")
    BG_SIDEBAR = ("#fafafa", "#2b2b2b")
    BG_CARD = ("#ffffff", "#2d2d2d")
    BG_NAV_HOVER = ("#e5e5e5", "#3a3a3a")
    BG_NAV_ACTIVE = ("#e5f1fb", "#2a3f4f")
    TEXT_PRIMARY = ("#000000", "#ffffff")
    TEXT_SECONDARY = ("#616161", "#a0a0a0")

    def __init__(self):
        ctk.set_appearance_mode("system")
        ctk.set_default_color_theme("blue")

        self.root = ctk.CTk()
        self.root.attributes('-alpha', 0.0)
        self.root.title(f"{APP_NAME} v{APP_VERSION}")
        self.root.geometry("760x680")
        self.root.minsize(680, 560)

        try:
            icon_path = _resolve_app_icon_path()
            if icon_path:
                self.root.iconbitmap(icon_path)
        except Exception:
            pass

        self.server_thread = None
        self._server = None
        self.server_running = False
        self.url = ""
        self.urls: list[str] = []
        self.current_port = 0
        self.update_available = False
        self.latest_release_data = None
        self.current_version_date = _get_current_version_date()

        self._nav_buttons = {}
        self._pages = {}
        self._current_page = None

        self.hotspot_manager = HotspotManager()
        self.hotspot_started_by_us = False

        self._tray = TrayIcon(self)

        self._build_layout()

        self.create_service_page()
        self.create_settings_page()
        self.create_log_area()
        self.create_status_bar()

        self._show_page("service")

        self.center_window()

        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.bind("<Unmap>", self._on_window_minimized)

        self.root.after(100, self._maybe_start_tray)
        self.root.after(500, self._start_update_check)
        self.root.after(800, self._maybe_auto_start_server)

        if app_state.config.show_main_window_on_start:
            self.root.attributes('-alpha', 1.0)
        else:
            self.root.after(150, self._start_hidden_to_tray)

    def _build_layout(self):
        self.root.configure(fg_color=self.BG_CONTENT)

        body = ctk.CTkFrame(self.root, fg_color="transparent")
        body.pack(fill=tk.BOTH, expand=True)

        self.sidebar = ctk.CTkFrame(body, width=180, corner_radius=0, fg_color=self.BG_SIDEBAR)
        self.sidebar.pack(side=tk.LEFT, fill=tk.Y)
        self.sidebar.pack_propagate(False)

        brand = ctk.CTkFrame(self.sidebar, fg_color="transparent", height=44)
        brand.pack(fill=tk.X, pady=(10, 4))
        ctk.CTkLabel(
            brand,
            text="FileTransfer",
            font=ctk.CTkFont(family="Segoe UI", size=15, weight="bold"),
            text_color=self.TEXT_PRIMARY,
        ).pack(anchor="w", padx=18)

        self.nav_container = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        self.nav_container.pack(fill=tk.X, pady=(4, 0))

        self.content_frame = ctk.CTkFrame(body, fg_color="transparent")
        self.content_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.header = ctk.CTkFrame(self.content_frame, fg_color="transparent", height=44)
        self.header.pack(fill=tk.X, padx=16, pady=(10, 0))
        self.header.pack_propagate(False)

        self.page_title = ctk.CTkLabel(
            self.header,
            text="",
            font=ctk.CTkFont(family="Segoe UI", size=18, weight="bold"),
            text_color=self.TEXT_PRIMARY,
            anchor="w",
        )
        self.page_title.pack(side=tk.LEFT, anchor="s")

        self.page_container = ctk.CTkFrame(self.content_frame, fg_color="transparent")
        self.page_container.pack(fill=tk.BOTH, expand=True, padx=16, pady=(8, 8))

    def _add_nav_item(self, key, label, icon):
        btn = ctk.CTkButton(
            self.nav_container,
            text=f"  {icon}   {label}",
            anchor="w",
            height=36,
            corner_radius=4,
            fg_color="transparent",
            hover_color=self.BG_NAV_HOVER,
            text_color=self.TEXT_PRIMARY,
            font=ctk.CTkFont(family="Segoe UI", size=13),
            command=lambda: self._show_page(key),
        )
        btn.pack(fill=tk.X, padx=8, pady=1)
        self._nav_buttons[key] = btn

    def _show_page(self, key):
        for k, frame in self._pages.items():
            frame.pack_forget()
        for k, btn in self._nav_buttons.items():
            if k == key:
                btn.configure(fg_color=self.BG_NAV_ACTIVE, text_color=self.ACCENT_COLOR)
            else:
                btn.configure(fg_color="transparent", text_color=self.TEXT_PRIMARY)
        if key in self._pages:
            self._pages[key].pack(fill=tk.BOTH, expand=True)
        titles = {"service": "服务", "settings": "设置", "log": "日志"}
        self.page_title.configure(text=titles.get(key, ""))
        self._current_page = key
        if key == "service":
            self._refresh_main_hotspot_display()

    def _make_card(self, parent, title=None):
        card = ctk.CTkFrame(parent, fg_color=self.BG_CARD, corner_radius=6, border_width=1, border_color=("#e5e5e5", "#404040"))
        card.pack(fill=tk.X, pady=(0, 8))
        if title:
            ctk.CTkLabel(
                card,
                text=title,
                font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
                text_color=self.TEXT_PRIMARY,
            ).pack(anchor="w", padx=14, pady=(9, 3))
        return card

    def _bind_tooltip(self, widget, text):
        if not hasattr(self, "_tip"):
            self._tip = {"win": None, "after": None, "text": None}
            self.root.bind_all("<ButtonPress>", lambda e: self._hide_tooltip(), add="+")
            self.root.bind_all("<MouseWheel>", lambda e: self._hide_tooltip(), add="+")

        def _show():
            self._tip["after"] = None
            try:
                x = self.root.winfo_pointerx() + 14
                y = self.root.winfo_pointery() + 14
            except Exception:
                return
            src = self._tip.get("text")
            t = src() if callable(src) else src
            if not t:
                return
            tw = tk.Toplevel(self.root)
            tw.wm_overrideredirect(True)
            try:
                tw.attributes("-topmost", True)
            except Exception:
                pass
            lbl = ctk.CTkLabel(
                tw, text=t, anchor="w", justify="left",
                fg_color="#2b2b2b", text_color="#ffffff",
                corner_radius=4, padx=8, pady=4,
                font=ctk.CTkFont(family="Segoe UI", size=12),
            )
            lbl.pack()
            tw.update_idletasks()
            w = tw.winfo_reqwidth()
            h = tw.winfo_reqheight()
            sw = self.root.winfo_screenwidth()
            sh = self.root.winfo_screenheight()
            if x + w > sw - 4:
                x = sw - w - 4
            if y + h > sh - 4:
                y = self.root.winfo_pointery() - h - 8
            tw.geometry(f"+{x}+{y}")
            self._tip["win"] = tw

        def _enter(event):
            self._hide_tooltip()
            self._tip["text"] = text
            self._tip["after"] = self.root.after(350, _show)

        def _leave(event):
            self._hide_tooltip()

        widget.bind("<Enter>", _enter, add="+")
        widget.bind("<Leave>", _leave, add="+")

    def _hide_tooltip(self):
        if getattr(self, "_tip", None):
            if self._tip.get("after"):
                try:
                    self.root.after_cancel(self._tip["after"])
                except Exception:
                    pass
                self._tip["after"] = None
            if self._tip.get("win"):
                self._tip["win"].destroy()
                self._tip["win"] = None

    def _truncate_path(self, path: str, max_len: int = 14) -> str:
        if len(path) <= max_len:
            return path
        head = path[:max_len // 2]
        tail = path[-(max_len // 2):]
        return f"{head}...{tail}"
    
    def create_service_page(self):
        self._add_nav_item("service", "服务", "📁")
        page = ctk.CTkScrollableFrame(self.page_container, fg_color="transparent", corner_radius=0)
        self._pages["service"] = page

        control_card = self._make_card(page, "服务控制")
        ctrl_row = ctk.CTkFrame(control_card, fg_color="transparent")
        ctrl_row.pack(fill=tk.X, padx=14, pady=8)
        self.start_button = ctk.CTkButton(ctrl_row, text="启动服务", command=self.start_server, width=120, height=34, corner_radius=4, font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"), fg_color="#27ae60", hover_color="#219a52")
        self.start_button.pack(side=tk.LEFT, padx=(0, 10))
        self.stop_button = ctk.CTkButton(ctrl_row, text="停止服务", command=self.stop_server, width=120, height=34, corner_radius=4, font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"), fg_color="#e74c3c", hover_color="#c0392b", state="disabled")
        self.stop_button.pack(side=tk.LEFT)
        ctrl_status = ctk.CTkFrame(ctrl_row, fg_color="transparent")
        ctrl_status.pack(side=tk.RIGHT)
        ctk.CTkLabel(ctrl_status, text="运行状态", anchor="e", font=ctk.CTkFont(family="Segoe UI", size=13), text_color=self.TEXT_PRIMARY).pack(side=tk.LEFT, padx=(0, 6))
        self.status_text = ctk.CTkLabel(ctrl_status, text="未启动", text_color="#e74c3c", anchor="w", font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"))
        self.status_text.pack(side=tk.LEFT)

        url_card = self._make_card(page, "访问地址")
        qr_row = ctk.CTkFrame(url_card, fg_color="transparent")
        qr_row.pack(fill=tk.X, padx=14, pady=(2, 6))

        self.qr_container = ctk.CTkFrame(qr_row, fg_color="transparent")
        self.qr_container.pack(side=tk.LEFT, padx=(0, 14))

        url_col = ctk.CTkFrame(qr_row, fg_color="transparent")
        url_col.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.url_list_box = ctk.CTkFrame(url_col, fg_color="transparent")
        self.url_list_box.pack(fill=tk.X, anchor="w", pady=(4, 0))
        self._bind_tooltip(qr_row, "手机扫描二维码，或点击地址复制后在浏览器中打开")

        self._show_qr_placeholder()
        self._show_url_placeholder()

        config_card = self._make_card(page, "服务设置")

        row1 = ctk.CTkFrame(config_card, fg_color="transparent")
        row1.pack(fill=tk.X, padx=14, pady=4)
        ctk.CTkLabel(row1, text="保存目录", width=80, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=13), text_color=self.TEXT_PRIMARY).pack(side=tk.LEFT)
        self.dir_label = ctk.CTkLabel(row1, text=self._truncate_path(app_state.config.save_directory, 24), anchor="w", text_color=self.TEXT_SECONDARY, font=ctk.CTkFont(family="Segoe UI", size=13))
        self.dir_label.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self._bind_tooltip(self.dir_label, lambda: app_state.save_directory)
        ctk.CTkButton(row1, text="浏览", command=self.browse_directory, width=60, height=26, corner_radius=4, font=ctk.CTkFont(family="Segoe UI", size=12), fg_color=("#f0f0f0", "#3a3a3a"), hover_color=self.BG_NAV_HOVER, text_color=self.TEXT_PRIMARY).pack(side=tk.RIGHT, padx=(4, 0))
        ctk.CTkButton(row1, text="打开", command=self.open_directory, width=60, height=26, corner_radius=4, font=ctk.CTkFont(family="Segoe UI", size=12), fg_color=self.ACCENT_COLOR, hover_color=self.ACCENT_HOVER).pack(side=tk.RIGHT)

        hotspot_card = self._make_card(page, "热点模式")

        self.hotspot_disabled_frame = ctk.CTkFrame(hotspot_card, fg_color="transparent")
        self.hotspot_disabled_frame.pack(fill=tk.X, padx=14, pady=(2, 8))
        ctk.CTkLabel(self.hotspot_disabled_frame, text="未开启热点模式",
                     text_color=self.TEXT_SECONDARY,
                     font=ctk.CTkFont(family="Segoe UI", size=13), anchor="w").pack(anchor="w")
        self._bind_tooltip(self.hotspot_disabled_frame, "可在「设置」页开启热点模式")

        self.hotspot_enabled_frame = ctk.CTkFrame(hotspot_card, fg_color="transparent")
        hs_row = ctk.CTkFrame(self.hotspot_enabled_frame, fg_color="transparent")
        hs_row.pack(fill=tk.X, padx=14, pady=(2, 2))
        ctk.CTkLabel(hs_row, text="热点名称", width=70, anchor="w",
                     font=ctk.CTkFont(family="Segoe UI", size=13), text_color=self.TEXT_PRIMARY).pack(side=tk.LEFT)
        self.hotspot_main_ssid_label = ctk.CTkLabel(hs_row, text=app_state.config.hotspot_ssid, anchor="w",
                     font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"), text_color=self.TEXT_PRIMARY)
        self.hotspot_main_ssid_label.pack(side=tk.LEFT, padx=8)
        self.hotspot_status_label = ctk.CTkLabel(
            hs_row, text="未开启", text_color=self.TEXT_SECONDARY,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
        )
        self.hotspot_status_label.pack(side=tk.RIGHT)

        hs_row2 = ctk.CTkFrame(self.hotspot_enabled_frame, fg_color="transparent")
        hs_row2.pack(fill=tk.X, padx=14, pady=(0, 6))
        ctk.CTkLabel(hs_row2, text="热点密码", width=70, anchor="w",
                     font=ctk.CTkFont(family="Segoe UI", size=13), text_color=self.TEXT_PRIMARY).pack(side=tk.LEFT)
        self.hotspot_main_pwd_var = tk.StringVar(value="••••••••")
        self.hotspot_main_pwd_label = ctk.CTkLabel(hs_row2, textvariable=self.hotspot_main_pwd_var, anchor="w",
                     font=ctk.CTkFont(family="Consolas", size=13), text_color=self.TEXT_PRIMARY)
        self.hotspot_main_pwd_label.pack(side=tk.LEFT, padx=8)
        self.hotspot_main_show_var = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(hs_row2, text="显示", variable=self.hotspot_main_show_var,
                        command=self._toggle_main_pwd, width=24,
                        checkbox_width=16, checkbox_height=16,
                        font=ctk.CTkFont(family="Segoe UI", size=11)).pack(side=tk.LEFT, padx=(8, 0))

        self._refresh_main_hotspot_display()
    
    def create_settings_page(self):
        self._add_nav_item("settings", "设置", "⚙️")
        page = ctk.CTkScrollableFrame(self.page_container, fg_color="transparent", corner_radius=0)
        self._pages["settings"] = page

        settings_card = self._make_card(page)

        def _section(title):
            ctk.CTkLabel(settings_card, text=title, anchor="w",
                         font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
                         text_color=self.TEXT_PRIMARY).pack(fill=tk.X, padx=14, pady=(6, 1))

        _section("热点")
        hs_toggle_row = ctk.CTkFrame(settings_card, fg_color="transparent")
        hs_toggle_row.pack(fill=tk.X, padx=14, pady=(0, 1))
        self.hotspot_enabled_var = tk.BooleanVar(value=app_state.config.hotspot_enabled)
        self.hotspot_enabled_check = ctk.CTkCheckBox(
            hs_toggle_row,
            text="启动服务时自动开启热点，其他设备直接连接本机热点",
            variable=self.hotspot_enabled_var,
            command=self._on_hotspot_toggle,
            font=ctk.CTkFont(family="Segoe UI", size=13),
            checkbox_width=18,
            checkbox_height=18,
        )
        self.hotspot_enabled_check.pack(side=tk.LEFT)
        self._bind_tooltip(self.hotspot_enabled_check, "开启后仅展示热点对应的单个二维码；停止服务时自动关闭热点（仅支持 Windows 10/11）")

        hs_row1 = ctk.CTkFrame(settings_card, fg_color="transparent")
        hs_row1.pack(fill=tk.X, padx=14, pady=(1, 1))
        ctk.CTkLabel(hs_row1, text="热点名称", width=70, anchor="w",
                     font=ctk.CTkFont(family="Segoe UI", size=13), text_color=self.TEXT_PRIMARY).pack(side=tk.LEFT)
        self.hotspot_ssid_var = tk.StringVar(value=app_state.config.hotspot_ssid)
        self.hotspot_ssid_entry = ctk.CTkEntry(
            hs_row1, width=200, height=28, corner_radius=4,
            textvariable=self.hotspot_ssid_var, font=ctk.CTkFont(family="Segoe UI", size=13))
        self.hotspot_ssid_entry.pack(side=tk.LEFT, padx=8)
        self.hotspot_ssid_entry.bind("<KeyRelease>", lambda e: self._on_hotspot_credentials_changed())
        self.hotspot_ssid_entry.bind("<FocusOut>", lambda e: self._on_hotspot_credentials_changed())

        hs_row2 = ctk.CTkFrame(settings_card, fg_color="transparent")
        hs_row2.pack(fill=tk.X, padx=14, pady=(1, 1))
        ctk.CTkLabel(hs_row2, text="热点密码", width=70, anchor="w",
                     font=ctk.CTkFont(family="Segoe UI", size=13), text_color=self.TEXT_PRIMARY).pack(side=tk.LEFT)
        self.hotspot_pwd_var = tk.StringVar(value=app_state.config.hotspot_password)
        self.hotspot_pwd_entry = ctk.CTkEntry(
            hs_row2, width=200, height=28, corner_radius=4,
            textvariable=self.hotspot_pwd_var, show="*", font=ctk.CTkFont(family="Segoe UI", size=13))
        self.hotspot_pwd_entry.pack(side=tk.LEFT, padx=8)
        self.hotspot_pwd_entry.bind("<KeyRelease>", lambda e: self._on_hotspot_credentials_changed())
        self.hotspot_pwd_entry.bind("<FocusOut>", lambda e: self._on_hotspot_credentials_changed())
        self.hotspot_show_var = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(hs_row2, text="显示密码", variable=self.hotspot_show_var,
                        command=self._toggle_hotspot_pwd_visibility, width=24,
                        checkbox_width=16, checkbox_height=16,
                        font=ctk.CTkFont(family="Segoe UI", size=11)).pack(side=tk.LEFT, padx=(8, 0))
        _cred_tip = "名称 1-32 个字符，密码 8-63 个字符。首次启用会自动生成默认凭据，可在此修改；服务运行中修改会在下次开启热点时生效。"
        self._bind_tooltip(self.hotspot_ssid_entry, _cred_tip)
        self._bind_tooltip(self.hotspot_pwd_entry, _cred_tip)

        _section("服务端口")
        port_row = ctk.CTkFrame(settings_card, fg_color="transparent")
        port_row.pack(fill=tk.X, padx=14, pady=(0, 4))
        ctk.CTkLabel(port_row, text="固定端口", width=110, anchor="w",
                     font=ctk.CTkFont(family="Segoe UI", size=13),
                     text_color=self.TEXT_PRIMARY).pack(side=tk.LEFT)
        self.port_enabled_var = tk.BooleanVar(value=app_state.config.fixed_port_enabled)
        ctk.CTkCheckBox(port_row, text="", variable=self.port_enabled_var,
                        command=self._on_port_changed, width=24,
                        checkbox_width=18, checkbox_height=18).pack(side=tk.LEFT)
        self.port_entry = ctk.CTkEntry(port_row, width=90, height=28, corner_radius=4,
                                       font=ctk.CTkFont(family="Segoe UI", size=13))
        self.port_entry.pack(side=tk.LEFT, padx=8)
        self.port_entry.insert(0, str(app_state.config.fixed_port))
        self.port_entry.bind("<KeyRelease>", lambda e: self._on_port_changed())
        self.port_entry.bind("<FocusOut>", lambda e: self._on_port_changed())
        self._toggle_port_input()
        self._bind_tooltip(port_row, "启用后服务将使用固定端口，否则自动分配空闲端口")

        _section("传输限制")
        limit_row = ctk.CTkFrame(settings_card, fg_color="transparent")
        limit_row.pack(fill=tk.X, padx=14, pady=(0, 1))
        ctk.CTkLabel(limit_row, text="单个文件大小上限", anchor="w", font=ctk.CTkFont(family="Segoe UI", size=13), text_color=self.TEXT_PRIMARY).pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.max_size_var = tk.StringVar(value=str(app_state.config.max_file_size_mb))
        self.max_size_spin = ctk.CTkEntry(
            limit_row, width=90, height=28, corner_radius=4,
            textvariable=self.max_size_var, font=ctk.CTkFont(family="Segoe UI", size=13))
        self.max_size_spin.pack(side=tk.LEFT, padx=(8, 6))
        self.max_size_spin.bind("<KeyRelease>", lambda e: self._on_max_size_changed())
        self.max_size_spin.bind("<FocusOut>", lambda e: self._on_max_size_focus_out())
        ctk.CTkLabel(limit_row, text="MB", anchor="w", font=ctk.CTkFont(family="Segoe UI", size=13), text_color=self.TEXT_SECONDARY).pack(side=tk.LEFT)
        self._bind_tooltip(self.max_size_spin, f"超过该上限的文件将被拒绝上传（1-{MAX_FILE_SIZE_MB_LIMIT}MB）")

        _section("启动")
        self.auto_start_var = tk.BooleanVar(value=app_state.config.auto_start_server)
        self.auto_start_check = ctk.CTkCheckBox(
            settings_card,
            text="打开软件时自动启动服务",
            variable=self.auto_start_var,
            command=self._on_auto_start_toggle,
            font=ctk.CTkFont(family="Segoe UI", size=13),
            checkbox_width=18,
            checkbox_height=18,
        )
        self.auto_start_check.pack(fill=tk.X, padx=14, pady=(0, 2))

        if sys.platform == "win32":
            self.auto_start_windows_var = tk.BooleanVar(value=is_auto_start_enabled())
            self.auto_start_windows_check = ctk.CTkCheckBox(
                settings_card,
                text="开机自启动软件",
                variable=self.auto_start_windows_var,
                command=self._on_auto_start_windows_toggle,
                font=ctk.CTkFont(family="Segoe UI", size=13),
                checkbox_width=18,
                checkbox_height=18,
            )
            self.auto_start_windows_check.pack(fill=tk.X, padx=14, pady=(1, 2))

        self.show_main_window_var = tk.BooleanVar(value=app_state.config.show_main_window_on_start)
        self.show_main_window_check = ctk.CTkCheckBox(
            settings_card,
            text="启动时显示主窗口",
            variable=self.show_main_window_var,
            command=self._on_show_main_window_toggle,
            font=ctk.CTkFont(family="Segoe UI", size=13),
            checkbox_width=18,
            checkbox_height=18,
        )
        self.show_main_window_check.pack(fill=tk.X, padx=14, pady=(1, 2))
        self._bind_tooltip(self.show_main_window_check, "关闭后软件启动时将直接隐藏到系统托盘，可通过托盘图标菜单恢复窗口")

        _section("窗口行为")
        close_row = ctk.CTkFrame(settings_card, fg_color="transparent")
        close_row.pack(fill=tk.X, padx=14, pady=(0, 2))
        ctk.CTkLabel(close_row, text="点击关闭按钮时", width=110, anchor="w",
                     font=ctk.CTkFont(family="Segoe UI", size=13),
                     text_color=self.TEXT_PRIMARY).pack(side=tk.LEFT)

        self.close_action_var = tk.BooleanVar(value=app_state.config.minimize_to_tray_on_close)
        close_radio_frame = ctk.CTkFrame(close_row, fg_color="transparent")
        close_radio_frame.pack(side=tk.LEFT, padx=4)
        ctk.CTkRadioButton(
            close_radio_frame, text="最小化到托盘",
            variable=self.close_action_var, value=True,
                command=lambda: self._on_close_action_toggle(True),
                font=ctk.CTkFont(family="Segoe UI", size=13),
                radiobutton_width=18, radiobutton_height=18,
            ).pack(side=tk.LEFT, padx=(0, 12))
        ctk.CTkRadioButton(
            close_radio_frame, text="直接退出程序",
            variable=self.close_action_var, value=False,
            command=lambda: self._on_close_action_toggle(False),
            font=ctk.CTkFont(family="Segoe UI", size=13),
            radiobutton_width=18, radiobutton_height=18,
        ).pack(side=tk.LEFT)
        self._bind_tooltip(close_row, "最小化到托盘后可通过托盘图标菜单恢复窗口或退出程序")

        _section("自动更新")
        self.auto_update_var = tk.BooleanVar(value=app_state.config.auto_update_enabled)
        upd_row = ctk.CTkFrame(settings_card, fg_color="transparent")
        upd_row.pack(fill=tk.X, padx=14, pady=(0, 1))
        self.auto_update_check = ctk.CTkCheckBox(
            upd_row,
            text="启动时自动检查更新",
            variable=self.auto_update_var,
            command=self._on_auto_update_toggle,
            font=ctk.CTkFont(family="Segoe UI", size=13),
            checkbox_width=18,
            checkbox_height=18,
        )
        self.auto_update_check.pack(side=tk.LEFT)
        self.check_update_btn = ctk.CTkButton(upd_row, text="立即检查更新", command=self._check_update_async, height=28, corner_radius=4, font=ctk.CTkFont(family="Segoe UI", size=12), fg_color=self.ACCENT_COLOR, hover_color=self.ACCENT_HOVER)
        self.check_update_btn.pack(side=tk.LEFT, padx=(12, 0))
        self._bind_tooltip(self.check_update_btn, f"当前版本: {APP_VERSION}")
        last_check = app_state.config.update_last_check
        last_label_text = f"上次检查: {last_check}" if last_check else "上次检查: 从未"
        self.update_last_check_label = ctk.CTkLabel(upd_row, text=last_label_text, text_color=self.TEXT_SECONDARY, font=ctk.CTkFont(family="Segoe UI", size=11))
        self.update_last_check_label.pack(side=tk.RIGHT)
        link_row = ctk.CTkFrame(settings_card, fg_color="transparent")
        link_row.pack(fill=tk.X, padx=14, pady=(4, 8))
        repo_link = ctk.CTkLabel(link_row, text="查看项目主页 →", text_color=self.ACCENT_COLOR, cursor="hand2", font=ctk.CTkFont(family="Segoe UI", size=12, underline=True))
        repo_link.pack(side=tk.LEFT)
        repo_link.bind("<Button-1>", lambda e: webbrowser.open(GITEE_REPO_URL))

    def create_log_area(self):
        self._add_nav_item("log", "日志", "📄")
        page = ctk.CTkFrame(self.page_container, fg_color="transparent")
        self._pages["log"] = page

        self.log_text = ctk.CTkTextbox(page, wrap="word",
                                state="disabled",
                                font=ctk.CTkFont(family="Consolas", size=11),
                                fg_color=("#1e1e1e", "#1e1e1e"),
                                text_color="#d4d4d4",
                                corner_radius=6,
                                border_width=1,
                                border_color=("#404040", "#404040"))
        self.log_text.pack(fill=tk.BOTH, expand=True)

        self.log_text._textbox.tag_configure("INFO", foreground="#d4d4d4")
        self.log_text._textbox.tag_configure("SUCCESS", foreground="#4ec9b0")
        self.log_text._textbox.tag_configure("WARN", foreground="#dcdcaa")
        self.log_text._textbox.tag_configure("ERROR", foreground="#f48771")
        self.log_text._textbox.tag_configure("TIME", foreground="#6a9955")

        logger.set_ui(self.root, self.log_text, None)
    
    def create_status_bar(self):
        status_frame = ctk.CTkFrame(self.root, height=28, corner_radius=0, fg_color=("#e5e5e5", "#1a1a1a"), border_width=1, border_color=("#d0d0d0", "#333333"))
        status_frame.pack(side=tk.BOTTOM, fill=tk.X)

        self.status_label = ctk.CTkLabel(status_frame, text="就绪", anchor="w", padx=14, font=ctk.CTkFont(family="Segoe UI", size=11), text_color=self.TEXT_SECONDARY)
        self.status_label.pack(side=tk.LEFT, fill=tk.X, expand=True)

        logger.status_label = self.status_label
    
    def center_window(self):
        self.root.update_idletasks()
        self.root.update()
        w = self.root.winfo_width()
        h = self.root.winfo_height()

        scale = self.root._get_window_scaling()
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()

        work_x, work_y, work_w, work_h = 0, 0, screen_w, screen_h
        if sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes

                class RECT(ctypes.Structure):
                    _fields_ = [
                        ("left", wintypes.LONG),
                        ("top", wintypes.LONG),
                        ("right", wintypes.LONG),
                        ("bottom", wintypes.LONG),
                    ]

                user32 = ctypes.windll.user32
                work_rect = RECT()
                SPI_GETWORKAREA = 0x0030
                if user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(work_rect), 0):
                    work_x = work_rect.left
                    work_y = work_rect.top
                    work_w = work_rect.right - work_rect.left
                    work_h = work_rect.bottom - work_rect.top
            except Exception:
                pass

        center_x = work_x + work_w // 2
        center_y = work_y + work_h // 2
        x = int(center_x - (w * scale) // 2)
        y = int(center_y - (h * scale) // 2)

        self.root.geometry(f"{w}x{h}+{x}+{y}")
    
    def _toggle_port_input(self):
        if self.port_enabled_var.get():
            self.port_entry.configure(state="normal")
        else:
            self.port_entry.configure(state="disabled")
    
    def _on_port_changed(self):
        self._toggle_port_input()
        app_state.config.fixed_port_enabled = self.port_enabled_var.get()
        try:
            port = int(self.port_entry.get())
            if 1 <= port <= 65535:
                app_state.config.fixed_port = port
        except ValueError:
            pass
    
    def _on_max_size_changed(self):
        try:
            size = int(self.max_size_var.get())
        except ValueError:
            return
        if not (1 <= size <= MAX_FILE_SIZE_MB_LIMIT):
            return
        if size != app_state.config.max_file_size_mb:
            app_state.config.max_file_size_mb = size
            logger.append(f"文件大小上限已更改为: {size}MB", "INFO")
    
    def _on_max_size_focus_out(self):
        self._on_max_size_changed()
        try:
            size = int(self.max_size_var.get())
        except ValueError:
            size = 0
        if not (1 <= size <= MAX_FILE_SIZE_MB_LIMIT):
            self.max_size_var.set(str(app_state.config.max_file_size_mb))
    
    def browse_directory(self):
        dir_path = filedialog.askdirectory(initialdir=app_state.config.save_directory)
        if dir_path:
            app_state.config.save_directory = dir_path
            self.dir_label.configure(text=self._truncate_path(dir_path))
            logger.append(f"工作目录已更改为: {dir_path}", "INFO")
    
    def open_directory(self):
        dir_path = app_state.save_directory
        if not os.path.isdir(dir_path):
            messagebox.showerror("错误", f"工作目录不存在:\n{dir_path}")
            return
        try:
            if sys.platform == "win32":
                os.startfile(dir_path)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", dir_path])
            else:
                subprocess.Popen(["xdg-open", dir_path])
            logger.append(f"已打开工作目录: {dir_path}", "INFO")
        except Exception as e:
            logger.append(f"打开工作目录失败: {e}", "ERROR")
            messagebox.showerror("错误", f"打开工作目录失败:\n{e}")
    
    def copy_url(self, url: str = None):
        target = url or self.url
        if not target:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(target)
        self.root.update()
        logger.append(f"地址已复制到剪贴板: {target}", "INFO")

    def _refresh_hotspot_input_state(self):
        if hasattr(self, "hotspot_ssid_entry"):
            self.hotspot_ssid_entry.configure(state="normal")
        if hasattr(self, "hotspot_pwd_entry"):
            self.hotspot_pwd_entry.configure(state="normal")

    def _on_hotspot_toggle(self):
        app_state.config.hotspot_enabled = self.hotspot_enabled_var.get()
        self._refresh_hotspot_input_state()
        self._refresh_main_hotspot_display()
        if self.hotspot_enabled_var.get() and not HotspotManager.SUPPORTED:
            messagebox.showwarning("热点模式", "热点功能仅支持 Windows 10/11 系统，当前系统不可用")

    def _toggle_hotspot_pwd_visibility(self):
        self.hotspot_pwd_entry.configure(show="" if self.hotspot_show_var.get() else "*")

    def _update_main_pwd_label(self):
        if not hasattr(self, "hotspot_main_pwd_var"):
            return
        if self.hotspot_main_show_var.get():
            self.hotspot_main_pwd_var.set(app_state.config.hotspot_password)
        else:
            self.hotspot_main_pwd_var.set("••••••••")

    def _toggle_main_pwd(self):
        self._update_main_pwd_label()

    def _refresh_main_hotspot_display(self):
        if not hasattr(self, "hotspot_disabled_frame"):
            return
        if app_state.config.hotspot_enabled:
            self.hotspot_disabled_frame.pack_forget()
            self.hotspot_enabled_frame.pack(fill=tk.X)
            self.hotspot_main_ssid_label.configure(text=app_state.config.hotspot_ssid)
            self._update_main_pwd_label()
        else:
            self.hotspot_enabled_frame.pack_forget()
            self.hotspot_disabled_frame.pack(fill=tk.X, padx=14, pady=(2, 8))

    def _on_hotspot_credentials_changed(self):
        ssid = self.hotspot_ssid_var.get().strip()
        pwd = self.hotspot_pwd_var.get()
        if ssid and 1 <= len(ssid) <= 32:
            app_state.config.hotspot_ssid = ssid
        if pwd and 8 <= len(pwd) <= 63:
            app_state.config.hotspot_password = pwd
        self._refresh_main_hotspot_display()

    def _try_start_hotspot(self):
        """开启热点，返回 (是否成功, 成功时为热点 IP)。失败时回退到普通局域网模式。"""
        if not HotspotManager.SUPPORTED:
            messagebox.showwarning("热点模式", "热点功能仅支持 Windows 10/11 系统，将使用普通局域网模式")
            logger.append("当前系统不支持热点，使用普通局域网模式", "WARN")
            return False, None
        ssid = self.hotspot_ssid_var.get().strip()
        pwd = self.hotspot_pwd_var.get()
        if not ssid or len(ssid) > 32:
            messagebox.showerror("错误", "热点名称不能为空且不超过 32 个字符")
            return False, None
        if not pwd or len(pwd) < 8 or len(pwd) > 63:
            messagebox.showerror("错误", "热点密码需为 8-63 个字符")
            return False, None
        app_state.config.hotspot_ssid = ssid
        app_state.config.hotspot_password = pwd
        self.status_text.configure(text="正在开启热点...", text_color="#f39c12")
        self.root.update()
        ok, result = self.hotspot_manager.start(ssid, pwd)
        if ok:
            ip = result
            self.hotspot_started_by_us = True
            self.hotspot_status_label.configure(text=f"已开启 · {ssid}", text_color="#27ae60")
            logger.append(f"热点已开启：{ssid}（{ip}）", "SUCCESS")
            return True, ip
        self.hotspot_status_label.configure(text="开启失败", text_color="#e74c3c")
        messagebox.showerror("开启热点失败", result + "\n\n将自动回退到普通局域网模式（如有可用网络）。")
        logger.append(f"开启热点失败：{result}", "ERROR")
        return False, None

    def _cleanup_hotspot(self):
        if getattr(self, "hotspot_started_by_us", False):
            logger.append("正在关闭热点...", "WARN")
            self.hotspot_manager.stop()
            self.hotspot_started_by_us = False
            if hasattr(self, "hotspot_status_label"):
                self.hotspot_status_label.configure(text="未开启", text_color=self.TEXT_SECONDARY)
            logger.append("热点已关闭", "INFO")

    def start_server(self):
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
        
        if self.hotspot_enabled_var.get():
            ok, hotspot_ip = self._try_start_hotspot()
            if ok and hotspot_ip:
                local_ips = [hotspot_ip]
            else:
                local_ips = get_all_local_ips()
                if not local_ips:
                    local_ips = [get_local_ip()]
        else:
            local_ips = get_all_local_ips()
            if not local_ips:
                local_ips = [get_local_ip()]
        self.urls = [f"http://{ip}:{port}" for ip in local_ips]
        self.url = self.urls[0]
        self.current_port = port
        
        self._show_url_list(self.urls)
        self.dir_label.configure(text=self._truncate_path(app_state.config.save_directory))
        
        if self.port_enabled_var.get():
            self.port_entry.configure(state="normal")
            self.port_entry.delete(0, tk.END)
            self.port_entry.insert(0, str(port))
            self.port_entry.configure(state="disabled")
        
        logger.append(f"正在启动服务: {'  '.join(self.urls)}", "INFO")
        
        self._server = None
        self.server_thread = threading.Thread(target=self._run_server, args=(port,), daemon=True)
        self.server_thread.start()
        
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.status_text.configure(text="运行中", text_color="#27ae60")
        self.server_running = True
        
        self._show_qr_codes(self.urls)

        self._tray.update_menu()
        self._tray.update_tooltip()
    
    def _run_server(self, port):
        try:
            config = uvicorn.Config(
                app,
                host="0.0.0.0",
                port=port,
                log_level="warning",
                log_config=None,
            )
            server = uvicorn.Server(config)
            self._server = server
            server.run()
        except Exception as e:
            logger.append(f"服务异常: {e}", "ERROR")
            self.root.after(0, self._on_server_error)
    
    def _on_server_error(self):
        self.server_running = False
        self.start_button.configure(state="normal")
        self.stop_button.configure(state="disabled")
        self.status_text.configure(text="已停止", text_color="#e74c3c")
        self._show_url_placeholder()
        self._show_qr_placeholder()
        self._tray.update_menu()
        self._tray.update_tooltip()
    
    def stop_server(self):
        if not self.server_running:
            return
        
        logger.append("正在停止服务...", "WARN")
        
        if self._server is not None:
            try:
                self._server.should_exit = True
            except Exception:
                pass
        
        if self.server_thread is not None:
            self.server_thread.join(timeout=3)
        
        self._server = None
        self.server_thread = None
        self.server_running = False
        self.start_button.configure(state="normal")
        self.stop_button.configure(state="disabled")
        self.status_text.configure(text="已停止", text_color="#e74c3c")
        self._show_url_placeholder()
        self._show_qr_placeholder()

        self._cleanup_hotspot()

        logger.append("服务已停止", "INFO")

        self._tray.update_menu()
        self._tray.update_tooltip()
    
    def _show_url_placeholder(self):
        for w in self.url_list_box.winfo_children():
            w.destroy()
        ctk.CTkLabel(self.url_list_box, text="点击「启动服务」开始", font=ctk.CTkFont(family="Segoe UI", size=14, weight="bold"), text_color=self.ACCENT_COLOR, anchor="w").pack(anchor="w")
    
    def _show_url_list(self, urls: list[str]):
        for w in self.url_list_box.winfo_children():
            w.destroy()
        for idx, url in enumerate(urls, start=1):
            lbl = ctk.CTkLabel(self.url_list_box, text=f"{_circled_index(idx)} {url}", font=ctk.CTkFont(family="Segoe UI", size=14, weight="bold"), text_color=("black", "white"), cursor="hand2", anchor="w")
            lbl.pack(anchor="w", pady=1)
            lbl.bind("<Button-1>", lambda e, u=url: self.copy_url(u))
            self._bind_tooltip(lbl, "点击复制到剪贴板")
    
    def _reset_qr_container(self):
        for w in self.qr_container.winfo_children():
            w.destroy()
    
    def _show_qr_placeholder(self):
        self._reset_qr_container()
        box = ctk.CTkFrame(self.qr_container, width=120, height=150, corner_radius=6, fg_color=("#f0f0f0", "#3a3a3a"))
        box.pack(side=tk.LEFT)
        box.pack_propagate(False)
        ctk.CTkLabel(box, text="启动服务后\n显示二维码", text_color=self.TEXT_SECONDARY, font=ctk.CTkFont(family="Segoe UI", size=11)).place(relx=0.5, rely=0.5, anchor="center")
    
    def _show_qr_codes(self, urls: list[str]):
        self._reset_qr_container()
        for idx, url in enumerate(urls, start=1):
            ip = url.split("//")[-1].split(":")[0]
            box = ctk.CTkFrame(self.qr_container, width=120, height=150, corner_radius=6, fg_color=("#f0f0f0", "#3a3a3a"))
            box.pack(side=tk.LEFT, padx=(0, 10))
            box.pack_propagate(False)
            try:
                qr_img = get_qr_image(url).resize((112, 112))
                qr_ctk = ctk.CTkImage(light_image=qr_img, dark_image=qr_img, size=(112, 112))
                lbl = ctk.CTkLabel(box, image=qr_ctk, text="")
                lbl.image = qr_ctk
                lbl.pack(pady=(6, 0))
            except Exception as e:
                logger.append(f"生成二维码失败: {e}", "ERROR")
            ctk.CTkLabel(
                box,
                text=f"{_circled_index(idx)} {ip}",
                font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
                text_color=self.TEXT_PRIMARY,
            ).pack(pady=(4, 0))
        logger.append(f"二维码已生成（共 {len(urls)} 个）", "SUCCESS")
    
    def _on_auto_update_toggle(self):
        app_state.config.auto_update_enabled = self.auto_update_var.get()
    
    def _on_auto_start_toggle(self):
        app_state.config.auto_start_server = self.auto_start_var.get()

    def _on_auto_start_windows_toggle(self):
        enabled = self.auto_start_windows_var.get()
        ok = set_auto_start(enabled)
        if ok:
            app_state.config.auto_start_windows = enabled
            logger.append(f"开机自启动已{'开启' if enabled else '关闭'}", "INFO")
        else:
            self.auto_start_windows_var.set(not enabled)
            messagebox.showerror("设置失败", "无法设置开机自启动，请检查系统权限")

    def _on_show_main_window_toggle(self):
        app_state.config.show_main_window_on_start = self.show_main_window_var.get()

    def _on_close_action_toggle(self, value):
        app_state.config.minimize_to_tray_on_close = value

    def _maybe_start_tray(self):
        self._tray.start()

    def _start_hidden_to_tray(self):
        """启动时将主窗口隐藏到系统托盘（仅在托盘可用时）"""
        if self._tray._running:
            self._hide_to_tray()
        else:
            self.root.attributes('-alpha', 1.0)

    def _on_window_minimized(self, event):
        if not (app_state.config.minimize_to_tray_on_close and self._tray._running):
            return
        try:
            if self.root.state() == "iconic":
                self.root.after(0, self._minimize_to_tray)
        except Exception:
            pass

    def _minimize_to_tray(self):
        try:
            self.root.deiconify()
            self.root.update_idletasks()
            self.root.withdraw()
            self._tray.update_menu()
            self._tray.update_tooltip()
            self._tray.show_notification()
        except Exception:
            pass

    def _hide_to_tray(self):
        try:
            self.root.withdraw()
            self._tray.update_menu()
            self._tray.update_tooltip()
        except Exception:
            pass

    def _force_quit_from_tray(self):
        if self.server_running:
            self.stop_server()
        self._cleanup_hotspot()
        self._tray.stop()
        try:
            self.root.destroy()
        except Exception:
            pass

    def _should_check_update(self):
        last_check = app_state.config.update_last_check
        if not last_check:
            return True
        try:
            last_date = datetime.strptime(last_check, "%Y-%m-%d").date()
            return (datetime.now().date() - last_date).days >= 7
        except Exception:
            return True
    
    def _mark_update_checked(self):
        today_str = datetime.now().date().strftime("%Y-%m-%d")
        app_state.config.update_last_check = today_str
        def _update_label():
            if hasattr(self, "update_last_check_label"):
                self.update_last_check_label.configure(text=f"上次检查: {today_str}")
        self.root.after(0, _update_label)
    
    def _start_update_check(self):
        if app_state.config.auto_update_enabled and self._should_check_update():
            threading.Thread(target=self._check_update_thread, daemon=True).start()
    
    def _maybe_auto_start_server(self):
        if app_state.config.auto_start_server and not self.server_running:
            logger.append("已开启自动启动，正在启动服务...", "INFO")
            self.start_server()
    
    def _check_update_async(self):
        threading.Thread(target=self._check_update_thread, args=(True,), daemon=True).start()
    
    def _fetch_latest_release(self):
        try:
            resp = requests.get(GITEE_RELEASE_API, timeout=15)
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            return resp.json()
        except Exception:
            return None
    
    def _fetch_latest_commit_message(self):
        try:
            resp = requests.get(GITEE_COMMITS_API, params={"per_page": 1}, timeout=15)
            if resp.status_code == 404:
                return ""
            resp.raise_for_status()
            commits = resp.json()
            if not commits:
                return ""
            message = (commits[0].get("commit", {}).get("message") or "").strip()
            return message
        except Exception:
            return ""
    
    def _find_update_asset(self, data):
        assets = data.get("assets", [])
        for asset in assets:
            asset_name = asset.get("name", "").lower()
            if asset_name.endswith(".exe"):
                return asset, "exe"
        for asset in assets:
            asset_name = asset.get("name", "").lower()
            if asset_name.endswith(".zip") and "source" not in asset_name:
                return asset, "zip"
        return None, None

    def _extract_exe_from_zip(self, zip_path, dest_dir):
        try:
            with zipfile.ZipFile(zip_path, 'r') as zf:
                exe_names = [n for n in zf.namelist() if n.lower().endswith('.exe')]
                if not exe_names:
                    return None
                exe_name = exe_names[0]
                base_name = os.path.basename(exe_name)
                temp_name = "__update_new__" + base_name
                dest_path = os.path.join(dest_dir, temp_name)
                with zf.open(exe_name) as src, open(dest_path, 'wb') as dst:
                    shutil.copyfileobj(src, dst)
                return dest_path
        except Exception:
            return None
    
    def _check_update_thread(self, manual=False):
        try:
            data = self._fetch_latest_release()
            if data is None:
                if manual:
                    self.root.after(0, lambda: messagebox.showinfo("检查更新", "获取版本信息失败，请检查网络连接"))
                return
            
            self._mark_update_checked()
            
            exe_asset, asset_type = self._find_update_asset(data)
            if exe_asset is None:
                if manual:
                    self.root.after(0, lambda: messagebox.showinfo("检查更新", "未找到发布的可执行文件"))
                return
            
            remote_date = _extract_date_from_filename(exe_asset.get("name", ""))
            local_date = self.current_version_date
            
            if remote_date is not None and remote_date > local_date:
                self.update_available = True
                self.latest_release_data = data
                commit_message = self._fetch_latest_commit_message()
                remote_date_str = remote_date.strftime("%Y%m%d")
                local_date_str = local_date.strftime("%Y%m%d")
                self.root.after(0, lambda: self._prompt_update(data, exe_asset, asset_type, local_date_str, remote_date_str, commit_message))
            elif manual:
                local_date_str = local_date.strftime("%Y%m%d")
                remote_date_str = remote_date.strftime("%Y%m%d") if remote_date else "未知"
                self.root.after(0, lambda: messagebox.showinfo(
                    "检查更新",
                    f"当前已是最新版本！\n\n当前版本: {local_date_str}\n最新版本: {remote_date_str}"
                ))
        except requests.exceptions.ConnectionError:
            self.root.after(0, lambda: messagebox.showwarning("检查更新", "无法连接到服务器，请检查网络连接"))
        except requests.exceptions.Timeout:
            self.root.after(0, lambda: messagebox.showwarning("检查更新", "请求超时，请稍后重试"))
        except Exception as e:
            self.root.after(0, lambda: messagebox.showerror("检查更新失败", f"检查更新时出错:\n{e}"))
    
    def _prompt_update(self, data, exe_asset, asset_type, local_date_str, remote_date_str, commit_message=""):
        body = commit_message.strip() or data.get("body", "").strip()
        created_at = data.get("created_at", "")[:10]
        exe_filename = exe_asset.get("name", "")
        message = "发现新版本！\n\n"
        message += f"当前版本: {local_date_str}\n"
        message += f"最新版本: {remote_date_str}\n"
        message += "\n"
        if body:
            clean_body = body.replace("\r\n", "\n").replace("\r", "\n")
            if len(clean_body) > 500:
                clean_body = clean_body[:500] + "..."
            message += f"更新内容:\n{clean_body}\n\n"
        message += "是否立即下载更新？"
        result = messagebox.askyesno("发现新版本", message, icon="info")
        if result:
            self._do_update(exe_asset, asset_type)
    
    def _do_update(self, exe_asset, asset_type="exe"):
        try:
            download_url = exe_asset.get("browser_download_url", "")
            file_name = exe_asset.get("name", f"{APP_NAME}.exe")
            if not download_url:
                messagebox.showerror("下载失败", "获取下载链接失败")
                return
            remote_date = _extract_date_from_filename(file_name)
            remote_label = remote_date.strftime("%Y-%m-%d") if remote_date else file_name
            self._download_and_replace(download_url, file_name, remote_label, asset_type)
        except Exception as e:
            messagebox.showerror("更新失败", f"更新过程中出错:\n{e}")
    
    def _download_and_replace(self, download_url, file_name, remote_label, asset_type="exe"):
        current_exe = self._get_current_executable_path()
        if current_exe:
            exe_dir = os.path.dirname(os.path.abspath(current_exe))
            base_name = os.path.basename(current_exe)
            if asset_type == "zip":
                download_path = os.path.join(exe_dir, "__update_new__.zip")
            else:
                download_path = os.path.join(exe_dir, "__update_new__" + base_name)
        else:
            download_path = os.path.join(tempfile.gettempdir(), file_name)
        
        download_window = ctk.CTkToplevel(self.root)
        download_window.title("正在下载更新")
        download_window.geometry("380x140")
        download_window.resizable(False, False)
        download_window.transient(self.root)
        download_window.grab_set()
        download_window.update_idletasks()
        x = self.root.winfo_x() + (self.root.winfo_width() // 2) - 190
        y = self.root.winfo_y() + (self.root.winfo_height() // 2) - 70
        download_window.geometry(f"380x140+{x}+{y}")
        
        ctk.CTkLabel(download_window, text=f"正在下载 {remote_label} ...", font=ctk.CTkFont(size=13)).pack(pady=(16, 6))
        progress_bar = ctk.CTkProgressBar(download_window, width=340, height=16)
        progress_bar.set(0)
        progress_bar.pack(pady=4)
        status_label = ctk.CTkLabel(download_window, text="准备中...", text_color="gray", font=ctk.CTkFont(size=12))
        status_label.pack()
        download_cancelled = threading.Event()
        
        def download_worker():
            try:
                self._download_file_with_progress(
                    download_url, download_path, progress_bar, status_label, download_cancelled
                )
                if download_cancelled.is_set():
                    try:
                        os.remove(download_path)
                    except Exception:
                        pass
                    return

                final_exe_path = download_path
                if asset_type == "zip" and current_exe:
                    self.root.after(0, lambda: status_label.configure(text="正在解压..."))
                    extracted = self._extract_exe_from_zip(download_path, exe_dir)
                    try:
                        os.remove(download_path)
                    except Exception:
                        pass
                    if extracted is None:
                        self.root.after(0, lambda: download_window.destroy())
                        self.root.after(0, lambda: messagebox.showerror("更新失败", "压缩包中未找到可执行文件"))
                        return
                    final_exe_path = extracted

                self.root.after(0, lambda: download_window.destroy())
                if current_exe:
                    self._schedule_replace(current_exe, final_exe_path)
                else:
                    msg = "下载完成！(脚本模式)\n\n"
                    msg += f"新文件已下载到:\n{final_exe_path}\n\n"
                    msg += f"请手动替换 {APP_NAME}.exe"
                    self.root.after(0, lambda: messagebox.showinfo("下载完成", msg))
            except requests.exceptions.ConnectionError:
                self.root.after(0, lambda: messagebox.showerror("下载失败", "无法连接到服务器，请检查网络连接"))
                self.root.after(0, lambda: download_window.destroy())
            except Exception as e:
                error_msg = str(e)
                self.root.after(0, lambda: messagebox.showerror("下载失败", f"下载过程中出错:\n{error_msg}"))
                self.root.after(0, lambda: download_window.destroy())
        
        threading.Thread(target=download_worker, daemon=True).start()
    
    def _download_file_with_progress(self, url, dest_path, progress_bar, status_label, cancel_event):
        downloaded = 0
        mode = "wb"
        total_size = 0

        initial_resp = requests.get(url, stream=True, timeout=30)
        initial_resp.raise_for_status()
        total_size = int(initial_resp.headers.get("content-length", 0))
        accept_ranges = initial_resp.headers.get("accept-ranges") == "bytes"

        if os.path.exists(dest_path) and accept_ranges:
            try:
                with open(dest_path, "rb") as f:
                    downloaded = f.seek(0, 2)
            except Exception:
                downloaded = 0

        if downloaded > 0 and accept_ranges:
            initial_resp.close()
            resp = requests.get(
                url, stream=True, timeout=30,
                headers={"Range": f"bytes={downloaded}-"}
            )
            try:
                resp.raise_for_status()
                if resp.status_code == 206:
                    mode = "ab"
                else:
                    downloaded = 0
                    mode = "wb"
            except Exception:
                resp.close()
                resp = initial_resp = requests.get(url, stream=True, timeout=30)
                resp.raise_for_status()
                downloaded = 0
                mode = "wb"
        else:
            resp = initial_resp
            downloaded = 0
            mode = "wb"

        try:
            self.root.after(0, lambda: status_label.configure(
                text=f"下载中... {self._format_size(0)}/{self._format_size(total_size)}"
            ))

            chunk_size = 8192
            last_progress = -1
            with open(dest_path, mode) as f:
                for chunk in resp.iter_content(chunk_size=chunk_size):
                    if cancel_event.is_set():
                        return
                    if chunk:
                        f.write(chunk)
                        downloaded += len(chunk)
                        if total_size > 0:
                            pct = int(downloaded * 100 / total_size)
                            if pct != last_progress:
                                last_progress = pct
                                self.root.after(0, lambda p=pct, d=downloaded, t=total_size: (
                                    progress_bar.set(p / 100),
                                    status_label.configure(text=f"下载中... {self._format_size(d)}/{self._format_size(t)} ({p}%)")
                                ))

            self.root.after(0, lambda: progress_bar.set(1.0))
            self.root.after(0, lambda: status_label.configure(text="下载完成!"))
        finally:
            resp.close()
    
    def _schedule_replace(self, current_exe, new_exe):
        result = messagebox.askyesno(
            "更新准备就绪",
            f"新版本已下载完成！\n\n"
            f"当前程序位置:\n{current_exe}\n\n"
            f"是否立即更新并重启程序？\n\n"
            f"(程序将自动关闭、替换并重新启动)"
        )
        if not result:
            return
        bat_path = None
        try:
            bat_path = self._create_replace_script(current_exe, new_exe)
            subprocess.Popen(
                f'"{bat_path}"',
                shell=True,
                cwd=os.path.dirname(bat_path),
                env=self._clean_pyi_env()
            )
            self.root.after(300, self._force_exit)
        except Exception as e:
            try:
                if bat_path:
                    os.startfile(bat_path)
                    self.root.after(300, self._force_exit)
                else:
                    raise
            except Exception:
                messagebox.showerror(
                    "更新失败",
                    f"无法启动更新脚本:\n{e}\n\n"
                    f"请手动将以下文件复制到程序目录:\n{new_exe}"
                )
    
    @staticmethod
    def _format_size(size_bytes):
        if size_bytes == 0:
            return "0 B"
        units = ["B", "KB", "MB", "GB"]
        i = 0
        while size_bytes >= 1024 and i < len(units) - 1:
            size_bytes /= 1024.0
            i += 1
        return f"{size_bytes:.1f} {units[i]}"
    
    def _get_current_executable_path(self):
        if getattr(sys, 'frozen', False):
            return sys.executable
        return None
    
    @staticmethod
    def _clean_pyi_env():
        env = {}
        for key, value in os.environ.items():
            upper = key.upper()
            if upper.startswith("_PYI_") or upper == "_MEIPASS2":
                continue
            env[key] = value
        return env
    
    @staticmethod
    def _force_exit():
        try:
            os._exit(0)
        except Exception:
            pass
    
    @staticmethod
    def _bat_escape(value):
        special = ['&', '|', '>', '<', '(', ')', '%', '^']
        result = value
        for ch in special:
            result = result.replace(ch, '^' + ch)
        return result
    
    def _create_replace_script(self, current_exe, new_exe):
        current_pid = os.getpid()
        dir_path = os.path.dirname(os.path.abspath(current_exe))
        old_name = os.path.basename(current_exe)
        temp_old_name = "__update_old__" + old_name
        bat_path = os.path.join(dir_path, f"__update_script__{APP_NAME}.bat")
        script_lines = [
            '@echo off',
            'chcp 65001 >nul',
            'echo 正在更新 ' + self._bat_escape(APP_NAME) + ' ...',
            'echo.',
            '',
            'set "PID=' + str(current_pid) + '"',
            'set "DIR=' + self._bat_escape(dir_path) + '"',
            'set "OLD_NAME=' + self._bat_escape(old_name) + '"',
            'set "TEMP_OLD=' + self._bat_escape(temp_old_name) + '"',
            'set "NEW=' + self._bat_escape(new_exe) + '"',
            '',
            'echo 等待当前程序关闭 (PID: %PID%) ...',
            ':wait_pid',
            'tasklist /fi "pid eq %PID%" 2>nul | find "%PID%" >nul',
            'if %errorlevel%==0 (',
            '    timeout /t 1 /nobreak >nul',
            '    goto wait_pid',
            ')',
            '',
            'timeout /t 2 /nobreak >nul',
            '',
            'cd /d "%DIR%"',
            '',
            'echo 正在替换文件...',
            'if exist "%TEMP_OLD%" del /f /q "%TEMP_OLD%"',
            'if exist "%OLD_NAME%" ren "%OLD_NAME%" "%TEMP_OLD%"',
            'ren "%NEW%" "%OLD_NAME%"',
            'del /f /q "%TEMP_OLD%"',
            '',
            'echo 正在重新启动...',
            'start "" "%OLD_NAME%"',
            '',
            'del /f /q "%~f0"',
            'exit',
        ]
        with open(bat_path, "w", encoding="utf-8") as f:
            f.write("\n".join(script_lines))
        return bat_path
    
    def on_close(self):
        if app_state.config.minimize_to_tray_on_close and self._tray and self._tray._running:
            self._hide_to_tray()
            return

        if self.server_running:
            if messagebox.askokcancel("确认", "服务正在运行，确定要退出吗？"):
                self.stop_server()
                self._cleanup_hotspot()
                self._tray.stop()
                self.root.destroy()
        else:
            self._cleanup_hotspot()
            self._tray.stop()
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