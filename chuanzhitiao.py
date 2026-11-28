import os
import sys
import re
import random
import string
import shutil
import socket
import tempfile
import zipfile
import asyncio
import time
import json
import io
import hashlib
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
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, FileResponse, Response
from fastapi.staticfiles import StaticFiles
import aiofiles
import qrcode
from PIL import Image, ImageOps

import pystray
import winreg
import ctypes

MAX_FILE_SIZE_MB_DEFAULT = 500
MAX_FILE_SIZE_MB_LIMIT = 10240

CHAT_POLL_INTERVAL_DEFAULT = 2
CHAT_POLL_INTERVAL_MIN = 1
CHAT_POLL_INTERVAL_MAX = 30


def _read_version_file() -> str:
    """读取 version.txt 中的版本号，作为版本号的唯一来源。
    打包后依次尝试 PyInstaller 临时目录、可执行文件同级目录；开发时取源码同级目录。"""
    candidates: list[str] = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(os.path.join(meipass, "version.txt"))
        try:
            candidates.append(os.path.join(os.path.dirname(sys.executable), "version.txt"))
        except Exception:
            pass
    try:
        candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "version.txt"))
    except Exception:
        pass
    for path in candidates:
        try:
            if path and os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    lines = f.read().strip().splitlines()
                if lines and lines[0].strip():
                    return lines[0].strip()
        except Exception:
            continue
    return ""


def _derive_app_version() -> str:
    """版本号以 version.txt 为唯一来源，避免运行时猜测。
    兼容旧版本：若缺少 version.txt，则从可执行文件名（chuanzhitiao<yyyyMMdd>.exe）解析日期；
    再回退到可执行文件/源文件的修改日期；最后兜底为今天。"""
    version = _read_version_file()
    if version:
        return version

    names: list[str] = []
    try:
        if getattr(sys, "frozen", False):
            names.append(os.path.basename(sys.executable))
        names.append(os.path.basename(__file__))
    except Exception:
        pass
    date_re = re.compile(r'(\d{8})(?:[-._]([0-9]+))?')
    for name in names:
        m = date_re.search(name)
        if not m:
            continue
        try:
            datetime.strptime(m.group(1), "%Y%m%d")
        except ValueError:
            continue
        rev = m.group(2)
        return f"{m.group(1)}-{rev}" if rev else m.group(1)
    try:
        version_source = sys.executable if getattr(sys, "frozen", False) else __file__
        return datetime.fromtimestamp(os.path.getmtime(version_source)).strftime("%Y%m%d")
    except Exception:
        return datetime.now().strftime("%Y%m%d")


APP_VERSION = _derive_app_version()
APP_NAME = "传纸条"
APP_SUBTITLE = "局域网快传"
APP_FULL_NAME = f"{APP_NAME} · {APP_SUBTITLE}"
APP_ID = "ChuanZhiTiao"
APP_ID_LEGACY = ("FileTransfer",)
APP_AUTHOR = "咸鱼网友"
GITEE_OWNER = "xianyuwangyou"
GITEE_REPO = "chuanzhitiao"
GITEE_RELEASES_API = f"https://gitee.com/api/v5/repos/{GITEE_OWNER}/{GITEE_REPO}/releases"
GITEE_RELEASE_API = f"https://gitee.com/api/v5/repos/{GITEE_OWNER}/{GITEE_REPO}/releases/latest"
GITEE_COMMITS_API = f"https://gitee.com/api/v5/repos/{GITEE_OWNER}/{GITEE_REPO}/commits"
GITEE_REPO_URL = f"https://gitee.com/{GITEE_OWNER}/{GITEE_REPO}"
GITEE_AUTHOR_URL = f"https://gitee.com/{GITEE_OWNER}"
GITEE_BRANCH = "main"
UPDATE_MANIFEST_URL = f"https://gitee.com/{GITEE_OWNER}/{GITEE_REPO}/raw/{GITEE_BRANCH}/update.json"


_VERSION_DATE_RE = re.compile(r'(\d{8})(?:[-._]([0-9]+))?')
_VERSION_SEMVER_RE = re.compile(r'v?(\d+(?:\.\d+){1,3})', re.IGNORECASE)


def _parse_version(text):
    """解析版本号，返回 (kind, parts)。日期版本 kind=0，语义化版本 kind=1，无法识别返回 None。
    日期版本支持 20261122 及同日修订 20261122-1 形式；语义化版本支持 v1.2.3 形式。"""
    if not text:
        return None
    name = os.path.basename(str(text))
    for match in _VERSION_DATE_RE.finditer(name):
        try:
            d = datetime.strptime(match.group(1), "%Y%m%d").date()
        except ValueError:
            continue
        rev = int(match.group(2)) if match.group(2) else 0
        return (0, (d.year, d.month, d.day, rev))
    match = _VERSION_SEMVER_RE.search(name)
    if match:
        return (1, tuple(int(p) for p in match.group(1).split(".")))
    return None


def _is_version_newer(remote, local):
    """判断远程版本是否比本地新。跨方案比较时语义化版本优先于日期版本。"""
    if remote is None:
        return False
    if local is None:
        return True
    if remote[0] != local[0]:
        return remote[0] > local[0]
    remote_parts = tuple(remote[1])
    local_parts = tuple(local[1])
    width = max(len(remote_parts), len(local_parts))
    remote_parts += (0,) * (width - len(remote_parts))
    local_parts += (0,) * (width - len(local_parts))
    return remote_parts > local_parts


def _format_version(ver):
    """把解析后的版本格式化为可读文本。"""
    if not ver:
        return "未知"
    if ver[0] == 0:
        year, month, day, rev = ver[1]
        base = f"{year}-{month:02d}-{day:02d}"
        return f"{base}.{rev}" if rev else base
    return ".".join(str(p) for p in ver[1])


def _get_current_version():
    ver = _parse_version(APP_VERSION)
    if ver is not None:
        return ver
    today = datetime.now().date()
    return (0, (today.year, today.month, today.day, 0))


# ============================================================
# 日志管理
# ============================================================

class Logger:
    """线程安全的日志管理器"""

    MAX_LOG_LINES = 2000

    def __init__(self):
        self.root = None
        self.log_text = None
        self.status_label = None
        self.log_lines = []
        self._paused = False
        self._filter_level = "ALL"
        self._filter_keyword = ""

    def set_ui(self, root, log_text, status_label):
        self.root = root
        self.log_text = log_text
        self.status_label = status_label

    def append(self, message, level="INFO"):
        def _do():
            timestamp = time.strftime("%H:%M:%S")
            self.log_lines.append((timestamp, level, message))
            if len(self.log_lines) > self.MAX_LOG_LINES * 2:
                self.log_lines = self.log_lines[-self.MAX_LOG_LINES:]
            if self._should_display(level, message) and not self._paused:
                self._insert_line(timestamp, level, message)
            if self.status_label:
                self.status_label.configure(text=message[:60])

        if self.root is None:
            print(f"[{level}] {message}")
            return

        if threading.current_thread() is threading.main_thread():
            _do()
        else:
            self.root.after(0, _do)

    def _should_display(self, level, message):
        if self._filter_level != "ALL" and self._filter_level != level:
            return False
        if self._filter_keyword:
            return self._filter_keyword.lower() in message.lower()
        return True

    def _insert_line(self, timestamp, level, message):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"[{timestamp}] ", "TIME")
        self.log_text.insert("end", f"[{level}] ", level)
        self.log_text.insert("end", f"{message}\n", level)
        total_lines = int(self.log_text.index("end-1c").split(".")[0])
        if total_lines > self.MAX_LOG_LINES * 2:
            self.log_text.delete("1.0", f"{total_lines - self.MAX_LOG_LINES}.0")
        if not self._paused:
            self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _render_all(self):
        if not self.log_text:
            return
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        for timestamp, level, message in self.log_lines:
            if self._should_display(level, message):
                self._insert_line(timestamp, level, message)
        self.log_text.configure(state="disabled")

    def set_paused(self, paused):
        self._paused = paused
        if not paused:
            self._render_all()

    def set_filter_level(self, level):
        self._filter_level = level
        self._render_all()

    def set_filter_keyword(self, keyword):
        self._filter_keyword = keyword.strip()
        self._render_all()

    def clear(self):
        self.log_lines.clear()
        if self.log_text:
            self.log_text.configure(state="normal")
            self.log_text.delete("1.0", "end")
            self.log_text.configure(state="disabled")

    def export(self, filepath):
        from datetime import datetime
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(f"# {APP_FULL_NAME} - 日志导出\n")
            f.write(f"# 导出时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write(f"# 共 {len(self.log_lines)} 条记录\n\n")
            for timestamp, level, message in self.log_lines:
                f.write(f"[{timestamp}] [{level}] {message}\n")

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
            "save_directory": str(Path.home() / "Downloads" / APP_NAME),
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
            "hide_main_window_on_start": False,
            "ui_font_family": "Segoe UI",
            "ui_font_size": 12,
            "hide_captive_network": True,
            "save_text_as_file": True,
            "chat_poll_interval_sec": CHAT_POLL_INTERVAL_DEFAULT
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
        return self.config.get("save_directory", str(Path.home() / "Downloads" / APP_NAME))
    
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
    def save_text_as_file(self) -> bool:
        return bool(self.config.get("save_text_as_file", True))

    @save_text_as_file.setter
    def save_text_as_file(self, value: bool):
        self.config["save_text_as_file"] = bool(value)
        self.save()

    @property
    def chat_poll_interval_sec(self) -> int:
        try:
            value = int(self.config.get("chat_poll_interval_sec", CHAT_POLL_INTERVAL_DEFAULT))
        except (TypeError, ValueError):
            value = CHAT_POLL_INTERVAL_DEFAULT
        return max(CHAT_POLL_INTERVAL_MIN, min(CHAT_POLL_INTERVAL_MAX, value))

    @chat_poll_interval_sec.setter
    def chat_poll_interval_sec(self, value: int):
        try:
            value = int(value)
        except (TypeError, ValueError):
            return
        if CHAT_POLL_INTERVAL_MIN <= value <= CHAT_POLL_INTERVAL_MAX:
            self.config["chat_poll_interval_sec"] = value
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
            v = f"{APP_NAME}-{suffix}"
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
    def hide_main_window_on_start(self) -> bool:
        if "hide_main_window_on_start" in self.config:
            return self.config.get("hide_main_window_on_start", False)
        return not self.config.get("show_main_window_on_start", True)

    @hide_main_window_on_start.setter
    def hide_main_window_on_start(self, value: bool):
        self.config["hide_main_window_on_start"] = bool(value)
        self.save()

    @property
    def ui_font_family(self) -> str:
        return self.config.get("ui_font_family", "Segoe UI")

    @ui_font_family.setter
    def ui_font_family(self, value: str):
        v = (value or "").strip()
        if v:
            self.config["ui_font_family"] = v
            self.save()

    @property
    def ui_font_size(self) -> int:
        try:
            s = int(self.config.get("ui_font_size", 12))
        except (TypeError, ValueError):
            return 12
        if 9 <= s <= 24:
            return s
        return 12

    @ui_font_size.setter
    def ui_font_size(self, value: int):
        try:
            value = int(value)
        except (TypeError, ValueError):
            return
        if 9 <= value <= 24:
            self.config["ui_font_size"] = value
            self.save()

    @property
    def hide_captive_network(self) -> bool:
        return self.config.get("hide_captive_network", True)

    @hide_captive_network.setter
    def hide_captive_network(self, value: bool):
        self.config["hide_captive_network"] = bool(value)
        self.save()

# ============================================================
# 全局状态管理
# ============================================================

class AppState:
    """应用状态管理"""

    CHAT_LIMIT = 500

    def __init__(self):
        self.config = ConfigManager()
        self.server = None
        self.on_shutdown_request = None
        self.on_chat_received = None
        self._chat_lock = threading.Lock()
        self.chat_messages: list[dict] = []
        self._next_chat_id = 1
        self._load_chat()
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

    def _chat_file(self) -> Path:
        return Path(self.config.config_file).parent / "chat_history.json"

    def _load_chat(self):
        try:
            p = self._chat_file()
            if p.exists():
                with open(p, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    msgs = []
                    for m in data:
                        if not isinstance(m, dict) or "text" not in m:
                            continue
                        msgs.append({
                            "id": 0,
                            "direction": m.get("direction", "in"),
                            "text": m["text"],
                            "time": m.get("time", ""),
                        })
                    self.chat_messages = msgs
        except Exception:
            self.chat_messages = []
        nid = 1
        for m in self.chat_messages:
            m["id"] = nid
            nid += 1
        self._next_chat_id = nid

    def _save_chat(self):
        try:
            with open(self._chat_file(), "w", encoding="utf-8") as f:
                json.dump(self.chat_messages, f, ensure_ascii=False)
        except Exception as e:
            logger.append(f"保存聊天记录失败: {e}", "ERROR")

    def _append_chat(self, direction: str, text: str) -> dict:
        entry = {
            "id": self._next_chat_id,
            "direction": direction,
            "text": text,
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        self._next_chat_id += 1
        self.chat_messages.append(entry)
        if len(self.chat_messages) > self.CHAT_LIMIT:
            del self.chat_messages[:len(self.chat_messages) - self.CHAT_LIMIT]
        self._save_chat()
        return entry

    def record_incoming_chat(self, text: str) -> dict:
        """设备 → 主机：记入聊天并通知桌面端刷新/托盘提示（存文件由调用方处理）。"""
        with self._chat_lock:
            entry = self._append_chat("in", text)
        if self.on_chat_received is not None:
            try:
                self.on_chat_received(text)
            except Exception as e:
                logger.append(f"纸条回调异常: {e}", "WARN")
        return entry

    def send_outgoing_chat(self, text: str) -> dict:
        """主机 → 设备：主机发出的消息，供网页端拉取显示。"""
        with self._chat_lock:
            return self._append_chat("out", text)

    def clear_chat(self):
        with self._chat_lock:
            self.chat_messages.clear()
            self._save_chat()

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
            fallback_dir = str(Path.home() / "Downloads" / APP_NAME)
            self.config.save_directory = fallback_dir
            os.makedirs(fallback_dir, exist_ok=True)
        except Exception as e:
            logger.append(f"创建工作目录失败: {e}，使用默认目录", "ERROR")
            fallback_dir = str(Path.home() / APP_NAME)
            self.config.save_directory = fallback_dir
            os.makedirs(fallback_dir, exist_ok=True)

# ============================================================
# FastAPI 应用
# ============================================================

app_state = AppState()

def _patch_ctkfont():
    _orig = ctk.CTkFont
    _family = app_state.config.ui_font_family
    _delta = app_state.config.ui_font_size - 12

    def _new(family="Segoe UI", size=12, weight="normal", **kw):
        if family == "Segoe UI":
            family = _family
            size = max(9, min(24, size + _delta))
        return _orig(family=family, size=size, weight=weight, **kw)

    ctk.CTkFont = _new

_patch_ctkfont()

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
        max_size = app_state.max_file_size_bytes
        os.makedirs(save_dir, exist_ok=True)
        
        qs = scope.get("query_string", b"").decode("utf-8")
        params = dict(urllib.parse.parse_qsl(qs))
        filename_raw = params.get("filename", "")
        try:
            total_size = int(params.get("size", "0") or 0)
        except (TypeError, ValueError):
            total_size = 0
        
        if not filename_raw:
            await _json_response(send, 400, {"detail": "缺少 filename 参数"})
            return
        
        try:
            declared_length = int(headers.get("content-length", "0") or 0)
        except ValueError:
            declared_length = 0
        
        if declared_length > max_size:
            logger.append(f"文件过大已拒绝 ({filename_raw})", "ERROR")
            await _json_response(send, 413, {"detail": f"文件大小超过限制 ({app_state.config.max_file_size_mb}MB)"})
            return
        
        try:
            free_bytes = shutil.disk_usage(save_dir).free
            if free_bytes - declared_length < 100 * 1024 * 1024:
                await _json_response(send, 507, {"detail": f"磁盘空间不足（剩余 {free_bytes // 1024 // 1024}MB）"})
                return
        except Exception:
            pass
        
        filename = _sanitize_filename(filename_raw)
        if _resolve_safe_path(save_dir, filename) is None:
            await _json_response(send, 403, {"detail": "非法的文件路径"})
            return

        part_path = _make_part_path(save_dir)
        
        received = 0
        last_log_mb = [0]
        first_chunk = True
        aborted = False
        oversized = False
        
        try:
            async with aiofiles.open(part_path, "wb") as out_f:
                while True:
                    message = await receive()
                    msg_type = message.get("type")
                    if msg_type == "http.disconnect":
                        aborted = True
                        break
                    if msg_type != "http.request":
                        break
                    
                    body = message.get("body", b"")
                    if body:
                        received += len(body)
                        if received > max_size:
                            oversized = True
                            break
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
            
            if aborted:
                _discard_part_file(part_path)
                logger.append(f"上传中断，已清理: {filename}", "WARN")
                return
            
            if oversized:
                _discard_part_file(part_path)
                logger.append(f"文件过大已拒绝 ({filename})", "ERROR")
                await _json_response(send, 413, {"detail": f"文件大小超过限制 ({app_state.config.max_file_size_mb}MB)"})
                return

            filename, _ = _commit_part_file(save_dir, part_path, filename)
            logger.append(f"已保存: {filename} ({received / 1024 / 1024:.2f}MB)", "SUCCESS")
            
            await _json_response(send, 200, {
                "status": "success",
                "message": "成功上传文件",
                "files": [filename],
                "size": received
            })
            
        except Exception as e:
            _discard_part_file(part_path)
            logger.append(f"写入失败: {e}", "ERROR")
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
    _cleanup_stale_parts(app_state.save_directory)
    logger.append(f"{APP_SUBTITLE}服务启动", "SUCCESS")
    logger.append(f"工作目录: {app_state.save_directory}", "INFO")
    
    yield
    
    logger.append(f"{APP_SUBTITLE}服务关闭", "INFO")

app = FastAPI(
    title=APP_FULL_NAME,
    description="扫码即传的局域网快传工具，手机与电脑之间快速互传",
    version=APP_VERSION,
    lifespan=lifespan
)


def _resolve_static_dir():
    """定位前端静态资源目录，兼容源码运行与 PyInstaller 打包（_MEIPASS）。"""
    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(os.path.join(meipass, "static"))
        candidates.append(os.path.join(os.path.dirname(sys.executable), "static"))
    candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static"))
    for path in candidates:
        if os.path.isdir(path):
            return path
    return None


STATIC_DIR = _resolve_static_dir()
if STATIC_DIR:
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

# ============================================================
# HTML 模板 - 现代化设计
# ============================================================

MAIN_HTML = r"""
<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>传纸条 · 局域网快传</title>
    <style>
        :root {
            --accent: #0078d7;
            --accent-hover: #106ebe;
            --accent-active-bg: #e5f1fb;
            --bg-content: #f3f3f3;
            --bg-card: #ffffff;
            --bg-hover: #e5e5e5;
            --text-primary: #000000;
            --text-secondary: #616161;
            --border: #e5e5e5;
            --shadow: 0 2px 8px rgba(0,0,0,0.08);
            --radius: 4px;
        }
        @media (prefers-color-scheme: dark) {
            :root {
                --accent: #2a92d6;
                --accent-hover: #3da0e0;
                --accent-active-bg: #2a3f4f;
                --bg-content: #202020;
                --bg-card: #2d2d2d;
                --bg-hover: #3a3a3a;
                --text-primary: #ffffff;
                --text-secondary: #a0a0a0;
                --border: #404040;
                --shadow: 0 2px 8px rgba(0,0,0,0.3);
            }
        }
        * {
            margin: 0;
            padding: 0;
            box-sizing: border-box;
        }
        body {
            font-family: 'Segoe UI', -apple-system, BlinkMacSystemFont, Roboto, sans-serif;
            background: var(--bg-content);
            color: var(--text-primary);
            min-height: 100vh;
        }
        .container {
            max-width: 900px;
            margin: 0 auto;
            padding: 24px 20px;
        }
        .header {
            background: var(--bg-card);
            border: 1px solid var(--border);
            border-radius: var(--radius);
            padding: 20px 24px;
            margin-bottom: 16px;
            display: flex;
            align-items: center;
            gap: 16px;
        }
        .header-icon {
            width: 40px;
            height: 40px;
            background: var(--accent);
            border-radius: var(--radius);
            display: flex;
            align-items: center;
            justify-content: center;
            color: white;
            font-size: 22px;
            flex-shrink: 0;
        }
        .header-text h1 {
            font-size: 18px;
            font-weight: 600;
            margin-bottom: 2px;
        }
        .header-text p {
            font-size: 12px;
            color: var(--text-secondary);
        }
        .card {
            background: var(--bg-card);
            border: 1px solid var(--border);
            border-radius: var(--radius);
            padding: 20px 24px;
            margin-bottom: 16px;
        }
        .tabs {
            display: flex;
            gap: 4px;
            border-bottom: 1px solid var(--border);
            margin-bottom: 20px;
        }
        .tab {
            padding: 10px 16px;
            cursor: pointer;
            font-size: 13px;
            color: var(--text-secondary);
            border-bottom: 2px solid transparent;
            transition: all 0.15s;
        }
        .tab:hover {
            color: var(--text-primary);
            background: var(--bg-hover);
        }
        .tab.active {
            color: var(--accent);
            border-bottom-color: var(--accent);
            font-weight: 600;
        }
        .tab-content {
            display: none;
        }
        .tab-content.active {
            display: block;
        }
        .upload-zone {
            border: 2px dashed var(--border);
            border-radius: var(--radius);
            padding: 48px 20px;
            text-align: center;
            transition: all 0.15s;
            cursor: pointer;
            background: var(--bg-content);
        }
        .upload-zone:hover, .upload-zone.dragover {
            border-color: var(--accent);
            background: var(--accent-active-bg);
        }
        .upload-zone .zone-icon {
            font-size: 40px;
            margin-bottom: 12px;
        }
        .upload-zone h2 {
            font-size: 16px;
            font-weight: 600;
            margin-bottom: 6px;
        }
        .upload-zone p {
            font-size: 12px;
            color: var(--text-secondary);
        }
        .upload-zone input[type="file"] {
            display: none;
        }
        .btn {
            background: var(--accent);
            color: white;
            border: none;
            padding: 8px 20px;
            border-radius: var(--radius);
            cursor: pointer;
            font-size: 13px;
            font-weight: 500;
            transition: background 0.15s;
            display: inline-flex;
            align-items: center;
            gap: 6px;
        }
        .btn:hover {
            background: var(--accent-hover);
        }
        .btn:disabled {
            opacity: 0.5;
            cursor: not-allowed;
        }
        .btn-secondary {
            background: transparent;
            color: var(--text-primary);
            border: 1px solid var(--border);
        }
        .btn-secondary:hover {
            background: var(--bg-hover);
        }
        .progress-bar {
            width: 100%;
            height: 4px;
            background: var(--border);
            border-radius: 2px;
            overflow: hidden;
            margin: 16px 0;
            display: none;
        }
        .progress-fill {
            height: 100%;
            background: var(--accent);
            width: 0%;
            transition: width 0.2s;
        }
        .progress-text {
            font-size: 12px;
            color: var(--text-secondary);
            margin-top: 8px;
        }
        .view-switcher {
            display: flex;
            align-items: center;
            gap: 4px;
            margin-bottom: 16px;
            padding: 4px;
            background: var(--bg-content);
            border-radius: var(--radius);
            flex-wrap: wrap;
        }
        .view-switcher-label {
            font-size: 12px;
            color: var(--text-secondary);
            padding: 0 8px;
        }
        .view-btn {
            padding: 5px 12px;
            border: none;
            background: transparent;
            border-radius: 2px;
            cursor: pointer;
            font-size: 12px;
            color: var(--text-secondary);
            transition: all 0.15s;
            display: inline-flex;
            align-items: center;
            gap: 4px;
        }
        .view-btn:hover {
            background: var(--bg-hover);
            color: var(--text-primary);
        }
        .view-btn.active {
            background: var(--bg-card);
            color: var(--accent);
            box-shadow: var(--shadow);
        }
        .file-area {
            min-height: 200px;
        }
        .file-empty {
            text-align: center;
            color: var(--text-secondary);
            padding: 60px 20px;
            font-size: 13px;
        }
        .file-list {
            list-style: none;
            margin: 0;
            padding: 0;
        }
        .file-list a {
            color: var(--accent);
            text-decoration: none;
        }
        .file-list a:hover {
            text-decoration: underline;
        }
        .file-area.view-large .file-list {
            display: grid;
            grid-template-columns: repeat(auto-fill, minmax(130px, 1fr));
            gap: 1px;
            background: var(--border);
            padding: 1px;
            border-radius: var(--radius);
        }
        .file-area.view-large .file-list li {
            display: flex;
            flex-direction: column;
            align-items: center;
            padding: 12px 8px;
            background: var(--bg-card);
            cursor: pointer;
            transition: background 0.1s;
            text-align: center;
        }
        .file-area.view-large .file-list li:hover {
            background: var(--accent-active-bg);
        }
        .file-area.view-large .file-thumb {
            width: 64px;
            height: 64px;
            display: flex;
            align-items: center;
            justify-content: center;
            margin-bottom: 8px;
            border-radius: 2px;
            overflow: hidden;
            background: var(--bg-content);
        }
        .file-area.view-large .file-thumb img {
            width: 100%;
            height: 100%;
            object-fit: cover;
        }
        .file-area.view-large .file-thumb .emoji-icon {
            font-size: 36px;
        }
        .file-area.view-large .file-name {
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
        .file-area.view-large .file-meta {
            font-size: 11px;
            color: var(--text-secondary);
            margin-top: 2px;
        }
        .file-area.view-large .file-actions {
            margin-top: 6px;
        }
        .file-list .icon-download {
            font-size: 12px;
            padding: 3px 10px;
            background: var(--accent);
            color: #fff !important;
            border-radius: 2px;
            text-decoration: none;
            display: inline-block;
            border: none;
            cursor: pointer;
        }
        .file-list .icon-download:hover {
            background: var(--accent-hover);
        }
        .file-area.view-medium .file-list {
            display: grid;
            grid-template-columns: repeat(auto-fill, minmax(100px, 1fr));
            gap: 1px;
            background: var(--border);
            padding: 1px;
            border-radius: var(--radius);
        }
        .file-area.view-medium .file-list li {
            display: flex;
            flex-direction: column;
            align-items: center;
            padding: 10px 6px;
            background: var(--bg-card);
            cursor: pointer;
            transition: background 0.1s;
            text-align: center;
        }
        .file-area.view-medium .file-list li:hover {
            background: var(--accent-active-bg);
        }
        .file-area.view-medium .file-thumb {
            width: 48px;
            height: 48px;
            display: flex;
            align-items: center;
            justify-content: center;
            margin-bottom: 6px;
            border-radius: 2px;
            overflow: hidden;
            background: var(--bg-content);
        }
        .file-area.view-medium .file-thumb img {
            width: 100%;
            height: 100%;
            object-fit: cover;
        }
        .file-area.view-medium .file-thumb .emoji-icon {
            font-size: 28px;
        }
        .file-area.view-medium .file-name {
            font-size: 11px;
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
        .file-area.view-small .file-list {
            display: grid;
            grid-template-columns: repeat(auto-fill, minmax(80px, 1fr));
            gap: 1px;
            background: var(--border);
            padding: 1px;
            border-radius: var(--radius);
        }
        .file-area.view-small .file-list li {
            display: flex;
            flex-direction: column;
            align-items: center;
            padding: 6px 4px;
            background: var(--bg-card);
            cursor: pointer;
            transition: background 0.1s;
            text-align: center;
        }
        .file-area.view-small .file-list li:hover {
            background: var(--accent-active-bg);
        }
        .file-area.view-small .file-thumb {
            width: 32px;
            height: 32px;
            display: flex;
            align-items: center;
            justify-content: center;
            margin-bottom: 4px;
            border-radius: 2px;
            overflow: hidden;
            background: var(--bg-content);
        }
        .file-area.view-small .file-thumb img {
            width: 100%;
            height: 100%;
            object-fit: cover;
        }
        .file-area.view-small .file-thumb .emoji-icon {
            font-size: 20px;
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
            line-height: 1;
        }
        .file-area.view-details .file-list li {
            padding: 8px 12px;
            background: var(--bg-card);
            border-bottom: 1px solid var(--border);
            display: grid;
            grid-template-columns: 32px 1fr 100px 150px 120px;
            align-items: center;
            gap: 12px;
            transition: background 0.1s;
        }
        .file-area.view-details .file-list li:last-child {
            border-bottom: none;
        }
        .file-area.view-details .file-list li:hover {
            background: var(--accent-active-bg);
        }
        .file-area.view-details .file-thumb {
            width: 24px;
            height: 24px;
            display: flex;
            align-items: center;
            justify-content: center;
            border-radius: 2px;
            overflow: hidden;
            background: var(--bg-content);
        }
        .file-area.view-details .file-thumb img {
            width: 100%;
            height: 100%;
            object-fit: cover;
        }
        .file-area.view-details .file-thumb .emoji-icon {
            font-size: 14px;
        }
        .file-area.view-details .file-name {
            overflow: hidden;
            text-overflow: ellipsis;
            white-space: nowrap;
            cursor: pointer;
            font-size: 13px;
        }
        .file-area.view-details .file-name:hover {
            color: var(--accent);
        }
        .file-area.view-details .file-size {
            color: var(--text-secondary);
            font-size: 12px;
            text-align: right;
        }
        .file-area.view-details .file-date {
            color: var(--text-secondary);
            font-size: 12px;
        }
        .file-area.view-details .file-actions {
            display: flex;
            gap: 6px;
            justify-content: flex-end;
        }
        .file-list-header {
            display: grid;
            grid-template-columns: 32px 1fr 100px 150px 120px;
            gap: 12px;
            padding: 8px 12px;
            font-size: 11px;
            font-weight: 600;
            color: var(--text-secondary);
            background: var(--bg-content);
            border-radius: var(--radius) var(--radius) 0 0;
        }
        .btn-delete {
            display: inline-flex;
            align-items: center;
            justify-content: center;
            padding: 3px 10px;
            background: transparent;
            color: var(--text-secondary);
            border-radius: 2px;
            font-size: 12px;
            cursor: pointer;
            border: 1px solid transparent;
            transition: all 0.15s;
        }
        .btn-delete:hover {
            background: #e81123;
            color: white;
        }
        .file-area.view-small .btn-delete {
            font-size: 14px;
            padding: 1px 4px;
            line-height: 1;
        }
        .alert {
            padding: 12px 16px;
            border-radius: var(--radius);
            margin: 12px 0;
            font-size: 13px;
        }
        .alert-info {
            background: var(--accent-active-bg);
            color: var(--accent);
        }
        .alert-success {
            background: rgba(39, 174, 96, 0.12);
            color: #27ae60;
        }
        .alert-warning {
            background: rgba(243, 181, 16, 0.12);
            color: #f3b510;
        }
        .stats {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
            gap: 16px;
            margin-bottom: 16px;
        }
        .stat-card {
            background: var(--bg-card);
            border: 1px solid var(--border);
            padding: 16px;
            border-radius: var(--radius);
            text-align: center;
        }
        .stat-card h3 {
            font-size: 28px;
            color: var(--accent);
            font-weight: 600;
        }
        .stat-card p {
            color: var(--text-secondary);
            font-size: 12px;
            margin-top: 4px;
        }
        .preview-modal {
            display: none;
            position: fixed;
            top: 0;
            left: 0;
            width: 100%;
            height: 100%;
            background: rgba(0,0,0,0.7);
            z-index: 9999;
            justify-content: center;
            align-items: flex-start;
            flex-direction: column;
        }
        .preview-modal.active {
            display: flex;
        }
        .preview-header {
            width: 90%;
            max-width: 1000px;
            margin: 0 auto;
            display: flex;
            justify-content: space-between;
            align-items: center;
            color: white;
            padding: 20px 0 10px 0;
            flex-shrink: 0;
            gap: 12px;
        }
        .preview-toolbar {
            display: flex;
            gap: 6px;
            flex-shrink: 0;
        }
        .preview-tool-btn {
            background: transparent;
            color: white;
            border: 1px solid rgba(255,255,255,0.3);
            width: 36px;
            height: 36px;
            border-radius: var(--radius);
            font-size: 18px;
            cursor: pointer;
            flex-shrink: 0;
            transition: all 0.15s;
        }
        .preview-tool-btn:hover {
            background: rgba(255,255,255,0.15);
            border-color: rgba(255,255,255,0.5);
        }
        .preview-title {
            font-size: 14px;
            word-break: break-all;
            flex: 1;
        }
        .preview-close {
            background: transparent;
            color: white;
            border: 1px solid rgba(255,255,255,0.3);
            width: 36px;
            height: 36px;
            border-radius: var(--radius);
            font-size: 16px;
            cursor: pointer;
            flex-shrink: 0;
            transition: all 0.15s;
        }
        .preview-close:hover {
            background: #e81123;
            border-color: #e81123;
        }
        .preview-content {
            width: 90%;
            max-width: 1000px;
            height: 65vh;
            max-height: 65vh;
            margin: 0 auto;
            background: var(--bg-card);
            border-radius: var(--radius);
            overflow: auto;
            display: flex;
            align-items: center;
            justify-content: center;
            padding: 10px;
            flex-shrink: 0;
        }
        .preview-content img {
            max-width: 100%;
            max-height: 100%;
            object-fit: contain;
            transition: transform 0.25s ease;
            transform-origin: center center;
        }
        .preview-content iframe {
            width: 100%;
            height: 100%;
            border: none;
        }
        .preview-content video {
            max-width: 100%;
            max-height: 100%;
            border: none;
        }
        .preview-content audio {
            width: 100%;
            border: none;
        }
        .preview-content pre {
            width: 100%;
            height: 100%;
            margin: 0;
            padding: 16px;
            white-space: pre-wrap;
            word-break: break-all;
            font-family: 'Consolas', 'Segoe UI', monospace;
            font-size: 13px;
            line-height: 1.5;
            text-align: left;
            background: var(--bg-content);
            border-radius: var(--radius);
            overflow: auto;
            color: var(--text-primary);
            box-sizing: border-box;
        }
        .preview-unsupported {
            text-align: center;
            padding: 40px 20px;
            color: var(--text-secondary);
        }
        .preview-unsupported .icon {
            font-size: 48px;
            margin-bottom: 16px;
        }
        .preview-loading {
            color: var(--accent);
            font-size: 13px;
            padding: 40px;
        }
        #chat.tab-content.active {
            display: flex;
            flex-direction: column;
            height: 70vh;
        }
        .chat-box {
            flex: 1;
            overflow-y: auto;
            -webkit-overflow-scrolling: touch;
            display: flex;
            flex-direction: column;
            gap: 10px;
            padding: 12px;
            border-radius: var(--radius);
            background: var(--bg-content);
            border: 1px solid var(--border);
        }
        .chat-msg {
            display: flex;
            align-items: flex-end;
            gap: 4px;
        }
        .chat-msg.out { justify-content: flex-end; }
        .chat-bubble {
            max-width: 75%;
            padding: 8px 12px;
            border-radius: 12px;
            font-size: 14px;
            line-height: 1.5;
            word-break: break-word;
            white-space: pre-wrap;
            -webkit-user-select: text;
            user-select: text;
        }
        .chat-copy-btn {
            flex: none;
            padding: 2px 8px;
            font-size: 11px;
            font-family: inherit;
            line-height: 1.5;
            white-space: nowrap;
            border-radius: 6px;
            border: 1px solid var(--border);
            background: var(--bg-content);
            color: var(--text-secondary);
            cursor: pointer;
            opacity: 0;
            transition: opacity 0.15s, color 0.15s;
            -webkit-user-select: none;
            user-select: none;
            -webkit-tap-highlight-color: transparent;
        }
        .chat-msg:hover .chat-copy-btn,
        .chat-copy-btn:focus { opacity: 1; }
        @media (hover: none) {
            .chat-copy-btn { opacity: 0.9; }
        }
        .chat-toolbar {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 8px;
            margin-bottom: 8px;
            flex-wrap: wrap;
        }
        .chat-toolbar .chat-tip {
            color: var(--text-secondary);
            font-size: 12px;
        }
        .chat-toolbar .btn {
            padding: 6px 14px;
            font-size: 12px;
        }
        .chat-msg.in .chat-bubble {
            background: var(--bg-card, #fff);
            border: 1px solid var(--border);
            color: var(--text-primary);
            border-top-left-radius: 4px;
        }
        .chat-msg.out .chat-bubble {
            background: var(--accent);
            color: #fff;
            border-top-right-radius: 4px;
        }
        .chat-meta {
            font-size: 10px;
            opacity: 0.75;
            margin-bottom: 2px;
            -webkit-user-select: none;
            user-select: none;
        }
        .chat-empty {
            margin: auto;
            color: var(--text-secondary);
            font-size: 13px;
            text-align: center;
        }
        .chat-input-bar {
            display: flex;
            gap: 8px;
            margin-top: 12px;
            align-items: flex-end;
        }
        .chat-input-bar textarea {
            flex: 1;
            min-height: 44px;
            max-height: 140px;
            box-sizing: border-box;
            padding: 10px 12px;
            border-radius: var(--radius);
            border: 1px solid var(--border);
            background: var(--bg-content);
            color: var(--text-primary);
            font-size: 14px;
            resize: vertical;
            font-family: inherit;
        }
    </style>
    <script src="/static/pdf/pdf.min.js"></script>
    <script>if (window.pdfjsLib) { window.pdfjsLib.GlobalWorkerOptions.workerSrc = '/static/pdf/pdf.worker.min.js'; }</script>
</head>
<body>
    <div class="container">
        <div class="header">
            <div class="header-icon">📁</div>
            <div class="header-text">
                <h1>传纸条</h1>
                <p>局域网快传 · 同网设备间快速互传</p>
            </div>
        </div>
        
        <div class="card">
            <div class="tabs">
                <div class="tab active" onclick="switchTab('upload', event)">传到主机</div>
                <div class="tab" onclick="switchTab('download', event)">传到本设备</div>
                <div class="tab" onclick="switchTab('chat', event)">纸条</div>
            </div>
            
            <div id="upload" class="tab-content active">
                <div class="upload-zone" id="dropZone" onclick="document.getElementById('fileInput').click()">
                    <input type="file" id="fileInput" multiple onchange="handleFiles(this.files)">
                    <div class="zone-icon">📤</div>
                    <h2>选择文件传到主机</h2>
                    <p>文件将保存到主机的工作目录，也可拖拽文件到此区域</p>
                </div>
                
                <div class="progress-bar" id="progressBar">
                    <div class="progress-fill" id="progressFill"></div>
                </div>
                <div class="progress-text" id="progressText"></div>
                
                <div id="uploadStatus"></div>
            </div>
            
            <div id="download" class="tab-content">
                <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:16px;flex-wrap:wrap;gap:12px;">
                    <div class="stat-card" style="margin:0;padding:12px 20px;text-align:left;border-radius:var(--radius);">
                        <span style="color:var(--text-secondary);font-size:12px;">主机中的文件</span>
                        <span style="color:var(--accent);font-size:20px;font-weight:600;margin-left:8px;" id="fileCount">0</span>
                    </div>
                    <button class="btn btn-secondary" id="downloadAllBtn" onclick="downloadAll()" style="display:none;">
                        全部下载到本设备
                    </button>
                </div>

                <div class="alert alert-info" style="margin-bottom:16px;">
                    提示：这里显示的是主机工作目录中的文件（不含子目录），点击图标/文件名可预览，点击下载保存到本设备
                </div>

                <div class="view-switcher">
                    <span class="view-switcher-label">视图</span>
                    <button class="view-btn active" data-view="large" onclick="switchView('large')">大图标</button>
                    <button class="view-btn" data-view="medium" onclick="switchView('medium')">中图标</button>
                    <button class="view-btn" data-view="small" onclick="switchView('small')">小图标</button>
                    <button class="view-btn" data-view="details" onclick="switchView('details')">详细信息</button>
                </div>

                <div class="file-area view-large" id="fileArea">
                    <ul class="file-list" id="fileList"></ul>
                </div>
            </div>

            <div id="chat" class="tab-content">
                <div class="chat-toolbar">
                    <span class="chat-tip">可拖选或长按选择文字，也可点消息旁的「复制」</span>
                    <button class="btn btn-secondary" onclick="copyAllChat()">复制全部</button>
                </div>
                <div class="chat-box" id="chatBox">
                    <div class="chat-empty">还没有消息，发送一条试试吧</div>
                </div>

                <div class="chat-input-bar">
                    <textarea id="chatInput" placeholder="输入文字 / 网址 / 代码，回车发送，Shift+回车换行" onkeydown="onChatInputKey(event)"></textarea>
                    <button class="btn" onclick="sendChatMessage()" style="height:44px;">发送</button>
                </div>
                <span id="chatSendStatus" style="color:var(--text-secondary);font-size:12px;margin-top:4px;"></span>
            </div>
        </div>
    </div>

    <div class="preview-modal" id="previewModal">
        <div class="preview-header">
            <span class="preview-title" id="previewTitle"></span>
            <div class="preview-toolbar">
                <button class="preview-tool-btn" onclick="prevPreview()" title="上一张">‹</button>
                <button class="preview-tool-btn" onclick="nextPreview()" title="下一张">›</button>
                <button class="preview-tool-btn" onclick="rotateImage(-90)" title="向左旋转">↺</button>
                <button class="preview-tool-btn" onclick="rotateImage(90)" title="向右旋转">↻</button>
                <button class="preview-tool-btn" id="previewDownloadBtn" onclick="downloadPreview()" title="下载">⤓</button>
            </div>
            <button class="preview-close" onclick="closePreview()">✕</button>
        </div>
        <div class="preview-content" id="previewContent">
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
            } else if (tabName === 'chat') {
                loadChat();
            }
        }

        let _chatMessages = [];

        function fallbackCopy(text) {
            let holder = null;
            let ok = false;
            const isIOS = /iPad|iPhone|iPod/.test(navigator.userAgent) ||
                (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
            try {
                if (isIOS) {
                    holder = document.createElement('div');
                    holder.textContent = text;
                    holder.setAttribute('contenteditable', 'true');
                    holder.style.cssText = 'position:fixed;top:0;left:0;width:1px;height:1px;overflow:hidden;opacity:0;white-space:pre-wrap;';
                    document.body.appendChild(holder);
                    holder.focus();
                    const range = document.createRange();
                    range.selectNodeContents(holder);
                    const sel = window.getSelection();
                    sel.removeAllRanges();
                    sel.addRange(range);
                } else {
                    holder = document.createElement('textarea');
                    holder.value = text;
                    holder.setAttribute('readonly', 'readonly');
                    holder.style.cssText = 'position:fixed;top:0;left:-9999px;width:1px;height:1px;opacity:0;';
                    document.body.appendChild(holder);
                    holder.focus();
                    holder.select();
                    if (typeof holder.setSelectionRange === 'function') {
                        holder.setSelectionRange(0, text.length);
                    }
                }
                ok = document.execCommand('copy');
            } catch (e) {
                ok = false;
            }
            if (holder && holder.parentNode) {
                holder.parentNode.removeChild(holder);
            }
            return ok;
        }

        function copyTextToClipboard(text) {
            return new Promise(function (resolve) {
                if (!text) { resolve(false); return; }
                if (navigator.clipboard && window.isSecureContext) {
                    navigator.clipboard.writeText(text).then(function () {
                        resolve(true);
                    }).catch(function () {
                        resolve(fallbackCopy(text));
                    });
                } else {
                    resolve(fallbackCopy(text));
                }
            });
        }

        function showChatStatus(text, ok) {
            const status = document.getElementById('chatSendStatus');
            if (!status) return;
            status.textContent = text;
            status.style.color = ok ? '#27ae60' : '#e74c3c';
            if (showChatStatus._timer) clearTimeout(showChatStatus._timer);
            showChatStatus._timer = setTimeout(function () { status.textContent = ''; }, 2000);
        }

        function copyChatText(text, btn) {
            copyTextToClipboard(text).then(function (ok) {
                if (ok) {
                    showChatStatus('已复制到剪贴板', true);
                    if (btn) {
                        const old = btn.textContent;
                        btn.textContent = '已复制';
                        setTimeout(function () { btn.textContent = old; }, 1200);
                    }
                } else {
                    showChatStatus('复制失败，请长按或拖选文字后手动复制', false);
                }
            });
        }

        function copyAllChat() {
            if (!_chatMessages.length) {
                showChatStatus('暂无消息可复制', false);
                return;
            }
            const lines = _chatMessages.map(function (m) {
                const who = m.direction === 'in' ? '我' : '主机';
                const t = (m.time && m.time.length >= 16) ? ' [' + m.time.slice(11, 16) + ']' : '';
                return who + t + ': ' + (m.text || '');
            });
            copyChatText(lines.join('\n\n'));
        }

        function createChatRow(m) {
            const out = m.direction === 'in';
            const row = document.createElement('div');
            row.className = 'chat-msg ' + (out ? 'out' : 'in');
            row.dataset.chatId = String(m.id);
            const bubble = document.createElement('div');
            bubble.className = 'chat-bubble';
            const meta = document.createElement('div');
            meta.className = 'chat-meta';
            meta.textContent = (out ? '我' : '主机') + (m.time ? ' · ' + m.time.slice(11) : '');
            const txt = document.createElement('div');
            txt.className = 'chat-text';
            txt.textContent = m.text || '';
            bubble.appendChild(meta);
            bubble.appendChild(txt);
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'chat-copy-btn';
            btn.textContent = '复制';
            btn.addEventListener('click', function (e) {
                e.stopPropagation();
                copyChatText(m.text || '', btn);
            });
            if (out) {
                row.appendChild(btn);
                row.appendChild(bubble);
            } else {
                row.appendChild(bubble);
                row.appendChild(btn);
            }
            return row;
        }

        function chatNearBottom(box) {
            return box.scrollHeight - box.scrollTop - box.clientHeight < 80;
        }

        function renderChat(messages) {
            const box = document.getElementById('chatBox');
            if (!messages || !messages.length) {
                if (!box.querySelector('.chat-empty')) {
                    box.innerHTML = '<div class="chat-empty">还没有消息，发送一条试试吧</div>';
                }
                _chatMessages = [];
                return;
            }
            const stick = chatNearBottom(box);
            const emptyEl = box.querySelector('.chat-empty');
            if (emptyEl) emptyEl.remove();

            const ids = messages.map(function (m) { return String(m.id); });
            const idSet = new Set(ids);
            Array.prototype.slice.call(box.querySelectorAll('.chat-msg')).forEach(function (row) {
                if (!idSet.has(row.dataset.chatId)) row.remove();
            });

            const remaining = Array.prototype.slice.call(box.querySelectorAll('.chat-msg'));
            let cursor = 0;
            messages.forEach(function (m) {
                const id = String(m.id);
                if (cursor < remaining.length && remaining[cursor].dataset.chatId === id) {
                    cursor++;
                    return;
                }
                const row = createChatRow(m);
                const ref = cursor < remaining.length ? remaining[cursor] : null;
                box.insertBefore(row, ref);
                remaining.splice(cursor, 0, row);
                cursor++;
            });
            _chatMessages = messages;
            if (stick) box.scrollTop = box.scrollHeight;
        }

        async function loadChat() {
            try {
                const resp = await fetch('/api/chat');
                const data = await resp.json();
                renderChat(data.messages || []);
            } catch (e) {}
        }

        function onChatInputKey(e) {
            if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                sendChatMessage();
            }
        }

        async function sendChatMessage() {
            const input = document.getElementById('chatInput');
            const status = document.getElementById('chatSendStatus');
            const text = input.value;
            if (!text.trim()) return;
            status.textContent = '发送中…';
            status.style.color = 'var(--text-secondary)';
            try {
                const resp = await fetch('/api/chat', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ text: text })
                });
                const data = await resp.json();
                if (resp.ok) {
                    input.value = '';
                    status.textContent = '已发送' + (data.saved_file ? `，并保存为 ${data.saved_file}` : '');
                    status.style.color = '#27ae60';
                    await loadChat();
                    const box = document.getElementById('chatBox');
                    box.scrollTop = box.scrollHeight;
                    setTimeout(() => { status.textContent = ''; }, 2500);
                } else {
                    status.textContent = '发送失败: ' + (data.detail || resp.status);
                    status.style.color = '#e74c3c';
                }
            } catch (e) {
                status.textContent = '网络错误';
                status.style.color = '#e74c3c';
            }
        }

        const CHAT_POLL_MS = __CHAT_POLL_MS__;

        setInterval(() => {
            if (document.hidden) return;
            if (document.getElementById('chat').classList.contains('active')) {
                loadChat();
            }
        }, CHAT_POLL_MS);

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
            const progressText = document.getElementById('progressText');
            const status = document.getElementById('uploadStatus');
            
            progressBar.style.display = 'block';
            progressText.style.display = 'block';
            
            for (let i = 0; i < files.length; i++) {
                const file = files[i];
                progressFill.style.width = '0%';
                progressText.textContent = `[${i + 1}/${files.length}] ${file.name} - 0%`;
                
                await new Promise((resolve) => {
                    const xhr = new XMLHttpRequest();
                    const encodedName = encodeURIComponent(file.name);
                    xhr.open('POST', `/upload?filename=${encodedName}&size=${file.size}`);
                    xhr.setRequestHeader('Content-Type', 'application/octet-stream');
                    
                    xhr.upload.addEventListener('progress', (e) => {
                        if (e.lengthComputable) {
                            const percent = Math.round((e.loaded / e.total) * 100);
                            progressFill.style.width = percent + '%';
                            progressText.textContent = `[${i + 1}/${files.length}] ${file.name} - ${percent}%`;
                        }
                    });
                    
                    xhr.addEventListener('load', () => {
                        if (xhr.status === 200) {
                            status.innerHTML = `<div class="alert alert-success">已上传 ${escapeHtml(file.name)}（${i + 1}/${files.length}）</div>`;
                            if (i === files.length - 1) {
                                setTimeout(() => {
                                    progressBar.style.display = 'none';
                                    progressText.style.display = 'none';
                                    status.innerHTML = '<div class="alert alert-success">全部上传完成</div>';
                                }, 1500);
                            }
                        } else {
                            try {
                                const data = JSON.parse(xhr.responseText);
                                status.innerHTML = `<div class="alert alert-warning">${escapeHtml(file.name)}: ${escapeHtml(data.detail || '传输失败')}</div>`;
                            } catch {
                                status.innerHTML = `<div class="alert alert-warning">${escapeHtml(file.name)}: 传输失败</div>`;
                            }
                        }
                        resolve();
                    });
                    
                    xhr.addEventListener('error', () => {
                        status.innerHTML = `<div class="alert alert-warning">${escapeHtml(file.name)}: 网络错误</div>`;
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

        const EXT = {
            image: ['jpg', 'jpeg', 'png', 'gif', 'bmp', 'webp', 'svg', 'ico', 'avif'],
            imageWide: ['jpg', 'jpeg', 'png', 'gif', 'bmp', 'webp', 'svg', 'ico', 'avif', 'heic', 'heif', 'raw', 'psd', 'ai', 'eps'],
            pdf: ['pdf'],
            html: ['html', 'htm'],
            text: ['txt', 'md', 'markdown', 'json', 'csv', 'tsv', 'log', 'xml', 'css', 'scss', 'sass', 'less', 'js', 'jsx', 'ts', 'tsx', 'mjs', 'cjs', 'py', 'pyi', 'java', 'kt', 'kts', 'go', 'rs', 'rb', 'php', 'swift', 'lua', 'pl', 'r', 'scala', 'dart', 'ex', 'exs', 'cs', 'fs', 'vb', 'c', 'cpp', 'h', 'hpp', 'hh', 'sh', 'bash', 'zsh', 'fish', 'bat', 'cmd', 'ps1', 'psm1', 'ini', 'conf', 'config', 'cfg', 'yml', 'yaml', 'toml', 'sql', 'rtf', 'rst', 'adoc', 'asciidoc', 'tex', 'latex', 'diff', 'patch', 'http', 'properties', 'env', 'editorconfig', 'gitignore', 'gitattributes', 'dockerignore', 'makefile', 'cmake', 'gradle', 'npmrc', 'yarnrc'],
            audio: ['mp3', 'wav', 'ogg', 'm4a', 'aac', 'flac', 'opus', 'weba'],
            audioWide: ['mp3', 'wav', 'ogg', 'm4a', 'aac', 'flac', 'opus', 'weba', 'aiff', 'alac', 'wma'],
            video: ['mp4', 'webm', 'mov', 'm4v', 'ogv'],
            videoWide: ['mp4', 'webm', 'mov', 'm4v', 'ogv', 'ogg', 'avi', 'mkv', 'flv', 'wmv', '3gp'],
            font: ['woff', 'woff2', 'ttf', 'otf'],
            fontWide: ['woff', 'woff2', 'ttf', 'otf', 'eot'],
            archive: ['zip', 'rar', '7z', 'tar', 'gz', 'bz2', 'xz', 'tgz', 'tbz2', 'lz', 'lzma', 'zst', 'iso'],
            doc: ['doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx', 'vsd', 'vsdx', 'odt', 'ods', 'odp', 'odg'],
            ebook: ['epub', 'mobi', 'azw3', 'fb2'],
            data: ['json', 'xml', 'yaml', 'yml', 'toml', 'ini', 'csv', 'tsv', 'sql', 'db', 'sqlite', 'sqlite3', 'parquet', 'avro'],
            design: ['psd', 'ai', 'sketch', 'fig', 'xd', 'cdr', 'eps'],
            web: ['html', 'htm', 'css', 'scss', 'sass', 'less', 'js', 'jsx', 'ts', 'tsx', 'vue', 'svelte'],
            exe: ['exe', 'msi', 'dmg', 'pkg', 'deb', 'rpm', 'appimage', 'apk', 'ipa', 'bin', 'dll', 'so', 'dylib']
        };

        function getFileIcon(name) {
            const ext = name.split('.').pop().toLowerCase();

            if (EXT.imageWide.includes(ext)) return '🖼️';
            if (EXT.pdf.includes(ext)) return '📕';
            if (EXT.ebook.includes(ext)) return '📖';
            if (EXT.doc.includes(ext)) return '📄';
            if (EXT.design.includes(ext)) return '🎨';
            if (EXT.html.includes(ext) || EXT.web.includes(ext)) return '🌐';
            if (EXT.text.includes(ext)) return '💻';
            if (EXT.data.includes(ext)) return '📊';
            if (EXT.audioWide.includes(ext)) return '🎵';
            if (EXT.videoWide.includes(ext)) return '🎬';
            if (EXT.fontWide.includes(ext)) return '🔤';
            if (EXT.archive.includes(ext)) return '🗜️';
            if (EXT.exe.includes(ext)) return '⚙️';
            return '📎';
        }

        function isImageFile(name) {
            const ext = name.split('.').pop().toLowerCase();
            return EXT.image.includes(ext);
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

        const _thumbUrlCache = {};

        function isPdfFile(name) {
            return name.split('.').pop().toLowerCase() === 'pdf';
        }

        function isVideoFile(name) {
            const ext = name.split('.').pop().toLowerCase();
            return EXT.videoWide.includes(ext);
        }

        async function generatePdfThumb(url, imgEl) {
            if (window.pdfjsLib === undefined) { imgEl.style.display = 'none'; return; }
            if (_thumbUrlCache[url]) { imgEl.src = _thumbUrlCache[url]; return; }
            try {
                const loadingTask = pdfjsLib.getDocument({ url });
                const pdf = await loadingTask.promise;
                const page = await pdf.getPage(1);
                const scale = 0.5;
                const viewport = page.getViewport({ scale });
                const canvas = document.createElement('canvas');
                canvas.width = viewport.width;
                canvas.height = viewport.height;
                await page.render({ canvasContext: canvas.getContext('2d'), viewport }).promise;
                const dataUrl = canvas.toDataURL('image/jpeg', 0.7);
                _thumbUrlCache[url] = dataUrl;
                imgEl.src = dataUrl;
            } catch (e) {
                imgEl.style.display = 'none';
            }
        }

        function generateVideoThumb(url, imgEl) {
            if (_thumbUrlCache[url]) { imgEl.src = _thumbUrlCache[url]; return; }
            const video = document.createElement('video');
            video.preload = 'metadata';
            video.muted = true;
            video.playsInline = true;
            const cleanup = () => { video.remove(); };
            video.onloadeddata = () => {
                try {
                    video.currentTime = Math.min(0.5, video.duration * 0.1);
                } catch (e) {
                    try { video.currentTime = 0; } catch (e2) { cleanup(); imgEl.style.display = 'none'; }
                }
            };
            video.onseeked = () => {
                try {
                    const canvas = document.createElement('canvas');
                    const maxDim = 256;
                    const ratio = video.videoWidth / video.videoHeight;
                    if (ratio >= 1) {
                        canvas.width = maxDim;
                        canvas.height = Math.round(maxDim / ratio);
                    } else {
                        canvas.height = maxDim;
                        canvas.width = Math.round(maxDim * ratio);
                    }
                    canvas.getContext('2d').drawImage(video, 0, 0, canvas.width, canvas.height);
                    const dataUrl = canvas.toDataURL('image/jpeg', 0.7);
                    _thumbUrlCache[url] = dataUrl;
                    imgEl.src = dataUrl;
                } catch (e) {
                    imgEl.style.display = 'none';
                }
                cleanup();
            };
            video.onerror = () => { cleanup(); imgEl.style.display = 'none'; };
            video.src = url;
        }

        function generateAsyncThumbs(rootEl) {
            const container = rootEl || document.getElementById('fileList');
            if (!container) return;
            container.querySelectorAll('img[data-thumb-type]').forEach(img => {
                const type = img.dataset.thumbType;
                const url = img.dataset.thumbUrl;
                img.removeAttribute('data-thumb-type');
                img.removeAttribute('data-thumb-url');
                if (type === 'pdf') generatePdfThumb(url, img);
                else if (type === 'video') generateVideoThumb(url, img);
            });
        }

        function getThumbHtml(file) {
            const previewUrl = file.preview_link || `/preview/${encodeURIComponent(file.name)}`;
            const thumbUrl = file.thumbnail_link || previewUrl;
            const attrUrl = escapeHtml(thumbUrl);
            const attrPreview = escapeHtml(previewUrl);
            const altText = escapeHtml(file.name);
            const icon = getFileIcon(file.name);
            if (file.is_image) {
                return `<img src="${attrUrl}" alt="${altText}" loading="lazy" onerror="this.parentNode.innerHTML='<span class=\\'emoji-icon\\'>${icon}</span>'">`;
            }
            if (isPdfFile(file.name)) {
                return `<img data-thumb-type="pdf" data-thumb-url="${attrPreview}" alt="${altText}" loading="lazy" onerror="this.style.display='none';this.parentNode.insertAdjacentHTML('beforeend','<span class=\\'emoji-icon\\'>${icon}</span>')">`;
            }
            if (isVideoFile(file.name)) {
                return `<img data-thumb-type="video" data-thumb-url="${attrPreview}" alt="${altText}" loading="lazy" onerror="this.style.display='none';this.parentNode.insertAdjacentHTML('beforeend','<span class=\\'emoji-icon\\'>${icon}</span>')">`;
            }
            return `<span class="emoji-icon">${icon}</span>`;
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
                    const previewUrl = file.preview_link || `/preview/${encodeURIComponent(file.name)}`;
                    const argName = jsStr(file.name);
                    const argPreview = jsStr(previewUrl);
                    const dispName = escapeHtml(file.name);
                    const dlLink = escapeHtml(file.download_link);
                    const thumb = getThumbHtml(file);
                    return `<li>
                        <div class="file-thumb" onclick="previewFile('${argName}', '${argPreview}')" title="${dispName}">${thumb}</div>
                        <span class="file-name" onclick="previewFile('${argName}', '${argPreview}')" title="${dispName}">${dispName}</span>
                        <span class="file-size">${size}</span>
                        <span class="file-date">${date}</span>
                        <span class="file-actions">
                            <a href="${dlLink}" download="${dispName}" class="icon-download">下载</a>
                            <button class="btn-delete" onclick="deleteFile('${argName}')" title="删除">删除</button>
                        </span>
                    </li>`;
                }).join('');
                generateAsyncThumbs(fileList);
                return;
            }

            const dlText = '下载';
            const delText = '删除';
            fileList.innerHTML = cachedFiles.map(file => {
                const size = formatFileSize(file.size);
                const previewUrl = file.preview_link || `/preview/${encodeURIComponent(file.name)}`;
                const argName = jsStr(file.name);
                const argPreview = jsStr(previewUrl);
                const dispName = escapeHtml(file.name);
                const dlLink = escapeHtml(file.download_link);
                const thumb = getThumbHtml(file);
                return `<li onclick="previewFile('${argName}', '${argPreview}')" title="${dispName}">
                    <div class="file-thumb">${thumb}</div>
                    <span class="file-name">${dispName}</span>
                    <span class="file-meta">${size}</span>
                    <span class="file-actions" onclick="event.stopPropagation()">
                        <a href="${dlLink}" download="${dispName}" class="icon-download" title="下载">${dlText}</a>
                        <button class="btn-delete" onclick="deleteFile('${argName}')" title="删除">${delText}</button>
                    </span>
                </li>`;
            }).join('');
            generateAsyncThumbs(fileList);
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

            if (EXT.image.includes(ext)) return 'image';
            if (EXT.pdf.includes(ext)) return 'pdf';
            if (EXT.html.includes(ext)) return 'html';
            if (EXT.text.includes(ext)) return 'text';
            if (EXT.audio.includes(ext)) return 'audio';
            if (EXT.video.includes(ext)) return 'video';
            if (EXT.font.includes(ext)) return 'font';
            return 'unsupported';
        }

        let currentRotation = 0;
        let currentPreviewIndex = -1;

        async function previewFile(name, url) {
            const modal = document.getElementById('previewModal');
            const title = document.getElementById('previewTitle');
            const content = document.getElementById('previewContent');
            const type = getFileType(name);

            currentPreviewIndex = cachedFiles.findIndex(f => f.name === name);
            const fileSize = cachedFiles[currentPreviewIndex]?.size || 0;
            const safeUrl = escapeHtml(url);
            const safeAlt = escapeHtml(name);
            title.textContent = name;
            content.innerHTML = '<div class="preview-loading">加载中...</div>';
            modal.classList.add('active');
            currentRotation = 0;

            if (type === 'image') {
                content.innerHTML = `<img src="${safeUrl}" alt="${safeAlt}" onerror="previewError()">`;
            } else if (type === 'pdf') {
                content.innerHTML = `<iframe src="${safeUrl}"></iframe>`;
            } else if (type === 'audio') {
                content.innerHTML = `<audio controls src="${safeUrl}"></audio>`;
            } else if (type === 'video') {
                content.innerHTML = `<video controls src="${safeUrl}"></video>`;
            } else if (type === 'html') {
                try {
                    const resp = await fetch(url);
                    if (!resp.ok) throw new Error('加载失败');
                    const html = await resp.text();
                    const sandboxed = html.replace(/<script[\s\S]*?<\/script>/gi, '');
                    content.innerHTML = `<iframe sandbox="allow-same-origin allow-forms allow-links" srcdoc="${sandboxed.replace(/"/g, '&quot;').replace(/'/g, '&#39;')}" style="width:100%;height:100%;border:0;background:white;"></iframe>`;
                } catch (e) {
                    previewError();
                }
            } else if (type === 'font') {
                content.innerHTML = `
                    <style>
                        @font-face { font-family: "preview-font"; src: url("${safeUrl}") format("${escapeHtml(name.split('.').pop())}"); }
                        .font-preview { font-family: "preview-font", sans-serif; text-align: center; padding: 40px 20px; }
                        .font-preview .sample-large { font-size: 72px; line-height: 1.3; margin-bottom: 20px; word-break: break-all; }
                        .font-preview .sample-medium { font-size: 36px; margin-bottom: 16px; }
                        .font-preview .sample-small { font-size: 18px; color: var(--text-secondary); }
                    </style>
                    <div class="font-preview">
                        <div class="sample-large">The Quick Brown Fox</div>
                        <div class="sample-medium">0123456789 ABC abc</div>
                        <div class="sample-small">Aa Bb Cc Dd Ee Ff Gg Hh Ii Jj Kk Ll Mm Nn Oo Pp Qq Rr Ss Tt Uu Vv Ww Xx Yy Zz</div>
                    </div>`;
            } else if (type === 'text') {
                if (fileSize > 2097152) {
                    content.innerHTML = `
                        <div class="preview-unsupported">
                            <div class="icon">📄</div>
                            <p>文件较大（${formatFileSize(fileSize)}），无法在线预览</p>
                            <p style="margin-top:8px;color:#999;font-size:13px;">请点击「下载」查看文件内容</p>
                        </div>`;
                    return;
                }
                try {
                    const resp = await fetch(url);
                    if (!resp.ok) throw new Error('加载失败');
                    const text = await resp.text();
                    const ext = name.split('.').pop().toLowerCase();
                    let displayText = text;
                    let highlighted = false;
                    if (ext === 'json') {
                        try { displayText = JSON.stringify(JSON.parse(text), null, 2); highlighted = true; } catch (e) {}
                    } else if (ext === 'xml' || ext === 'html' || ext === 'htm') {
                        try {
                            displayText = text.replace(/></g, '>\n<')
                                .replace(/(<[^>]*>)/g, '\n$1')
                                .replace(/^\s*\n/gm, '')
                                .replace(/\n{2,}/g, '\n')
                                .split('\n').map(l => '  '.repeat((l.match(/^\s*<\/?/g) ? l.match(/^\s*<\/?/)[0].split('').filter(c => c === '<').length : 0)) + l.trim()).join('\n');
                            highlighted = true;
                        } catch (e) {}
                    }
                    content.innerHTML = `<pre></pre>`;
                    content.querySelector('pre').textContent = displayText;
                } catch (e) {
                    previewError();
                }
            } else if (fileSize > 0 && fileSize <= 262144) {
                try {
                    const resp = await fetch(url);
                    if (!resp.ok) throw new Error('加载失败');
                    const buf = await resp.arrayBuffer();
                    const bytes = new Uint8Array(buf);
                    const lines = [];
                    for (let i = 0; i < bytes.length; i += 16) {
                        const chunk = bytes.slice(i, i + 16);
                        const hex = Array.from(chunk).map(b => b.toString(16).padStart(2, '0')).join(' ');
                        const ascii = Array.from(chunk).map(b => (b >= 32 && b <= 126) ? String.fromCharCode(b) : '.').join('');
                        lines.push(`${i.toString(16).padStart(8, '0')}  ${hex.padEnd(48, ' ')}  ${ascii}`);
                    }
                    content.innerHTML = `<pre style="font-family:monospace;font-size:12px;line-height:1.5;padding:16px;color:var(--text-primary);background:rgba(128,128,128,0.1);border-radius:8px;max-height:60vh;overflow:auto;">${escapeHtml(lines.join('\n'))}</pre>`;
                } catch (e) {
                    content.innerHTML = `
                        <div class="preview-unsupported">
                            <div class="icon">📄</div>
                            <p>该文件类型暂不支持在线预览</p>
                            <p style="margin-top:8px;color:#999;font-size:13px;">请点击「下载」查看文件内容</p>
                        </div>`;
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

        function escapeHtml(str) {
            return String(str)
                .replace(/&/g, '&amp;')
                .replace(/</g, '&lt;')
                .replace(/>/g, '&gt;')
                .replace(/"/g, '&quot;')
                .replace(/'/g, '&#39;');
        }

        function jsStr(str) {
            return String(str)
                .replace(/\\/g, '\\\\')
                .replace(/'/g, "\\'")
                .replace(/\r/g, '\\r')
                .replace(/\n/g, '\\n');
        }

        function prevPreview() {
            if (cachedFiles.length === 0) return;
            let idx = currentPreviewIndex - 1;
            if (idx < 0) idx = cachedFiles.length - 1;
            openPreviewAt(idx);
        }

        function nextPreview() {
            if (cachedFiles.length === 0) return;
            let idx = currentPreviewIndex + 1;
            if (idx >= cachedFiles.length) idx = 0;
            openPreviewAt(idx);
        }

        function openPreviewAt(idx) {
            if (idx < 0 || idx >= cachedFiles.length) return;
            const file = cachedFiles[idx];
            const previewUrl = file.preview_link || `/preview/${encodeURIComponent(file.name)}`;
            previewFile(file.name, previewUrl);
        }

        function downloadPreview() {
            if (currentPreviewIndex < 0 || currentPreviewIndex >= cachedFiles.length) return;
            const file = cachedFiles[currentPreviewIndex];
            const a = document.createElement('a');
            a.href = file.download_link;
            a.download = file.name;
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);
        }

        function rotateImage(deg) {
            currentRotation += deg;
            const img = document.querySelector('#previewContent img');
            if (img) {
                img.style.transform = `rotate(${currentRotation}deg)`;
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

        function closePreview() {
            const modal = document.getElementById('previewModal');
            modal.classList.remove('active');
            const content = document.getElementById('previewContent');
            content.innerHTML = '<div class="preview-loading">加载中...</div>';
            currentRotation = 0;
            currentPreviewIndex = -1;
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
    poll_ms = app_state.config.chat_poll_interval_sec * 1000
    return MAIN_HTML.replace("__CHAT_POLL_MS__", str(poll_ms))

@app.post("/upload")
async def upload_file(files: list[UploadFile] = File(...)):
    """接收上传的文件"""
    saved_files = []
    save_dir = app_state.save_directory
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
        if _resolve_safe_path(save_dir, filename) is None:
            raise HTTPException(status_code=403, detail="非法的文件路径")

        part_path = _make_part_path(save_dir)
        file_size = 0
        try:
            async with aiofiles.open(part_path, 'wb') as f:
                while True:
                    chunk = await file.read(1024 * 1024)
                    if not chunk:
                        break
                    file_size += len(chunk)
                    if file_size > max_size:
                        raise HTTPException(
                            status_code=413,
                            detail=f"文件大小超过限制 ({app_state.config.max_file_size_mb}MB)"
                        )
                    await f.write(chunk)
            filename, _ = _commit_part_file(save_dir, part_path, filename)
        except BaseException:
            _discard_part_file(part_path)
            raise
        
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
    real_filepath = _resolve_safe_path(app_state.save_directory, filename)
    if real_filepath is None:
        raise HTTPException(status_code=403, detail="非法的文件路径")

    if not os.path.exists(real_filepath):
        raise HTTPException(status_code=404, detail="文件不存在")

    if not os.path.isfile(real_filepath):
        raise HTTPException(status_code=400, detail="只能删除文件")

    try:
        os.remove(real_filepath)
        for key in [k for k in _thumbnail_cache if k[0] == real_filepath]:
            _thumbnail_cache.pop(key, None)
        logger.append(f"已删除文件: {filename}", "WARN")
        return {"status": "success", "message": f"已删除 {filename}"}
    except PermissionError:
        raise HTTPException(status_code=500, detail="没有权限删除该文件")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"删除失败: {str(e)}")

@app.get("/download/{filename}")
async def download_file(filename: str):
    """下载单个文件"""
    real_filepath = _resolve_safe_path(app_state.save_directory, filename)
    if real_filepath is None:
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
    real_filepath = _resolve_safe_path(app_state.save_directory, filename)
    if real_filepath is None:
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
_THUMBNAIL_CACHE_LIMIT = 200

def _render_thumbnail(real_filepath: str) -> bytes:
    """在线程池中解码并缩放图片，避免阻塞事件循环"""
    with Image.open(real_filepath) as img:
        img = ImageOps.exif_transpose(img)
        img.thumbnail((_THUMBNAIL_MAX_SIZE, _THUMBNAIL_MAX_SIZE))
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=80)
        return buf.getvalue()

@app.get("/thumbnail/{filename}")
async def thumbnail_file(filename: str):
    """生成图片缩略图（用于图标视图快速预览）"""
    real_filepath = _resolve_safe_path(app_state.save_directory, filename)
    if real_filepath is None:
        raise HTTPException(status_code=403, detail="非法的文件路径")

    if not os.path.exists(real_filepath):
        raise HTTPException(status_code=404, detail="文件不存在")

    ext = os.path.splitext(filename)[1].lower()
    if ext not in ('.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp', '.ico'):
        raise HTTPException(status_code=415, detail="非图片文件")

    try:
        stat = os.stat(real_filepath)
    except OSError:
        raise HTTPException(status_code=404, detail="文件不存在")

    cache_key = (real_filepath, stat.st_mtime, stat.st_size)
    cached = _thumbnail_cache.get(cache_key)
    if cached is not None:
        return Response(content=cached, media_type="image/jpeg")

    try:
        data = await run_in_threadpool(_render_thumbnail, real_filepath)
    except Exception:
        raise HTTPException(status_code=500, detail="缩略图生成失败")

    if len(_thumbnail_cache) >= _THUMBNAIL_CACHE_LIMIT:
        _thumbnail_cache.pop(next(iter(_thumbnail_cache)))
    _thumbnail_cache[cache_key] = data
    return Response(content=data, media_type="image/jpeg")

_ZIP_STORED_EXTS = {
    '.jpg', '.jpeg', '.png', '.gif', '.webp', '.avif', '.ico',
    '.mp4', '.webm', '.mov', '.m4v', '.ogv', '.mkv', '.avi',
    '.mp3', '.m4a', '.aac', '.ogg', '.opus', '.flac', '.wav',
    '.zip', '.gz', '.bz2', '.xz', '.rar', '.7z', '.apk', '.jar',
    '.docx', '.xlsx', '.pptx', '.pdf', '.woff', '.woff2', '.ttf', '.otf',
}

def _zip_compress_type(filename: str) -> int:
    """已压缩过的格式直接存储，避免白白消耗 CPU 且体积几乎不降"""
    return zipfile.ZIP_STORED if Path(filename).suffix.lower() in _ZIP_STORED_EXTS else zipfile.ZIP_DEFLATED

def _build_zip(save_dir: str, filenames: list[str]) -> str:
    """在独立线程中构建 ZIP，避免阻塞事件循环"""
    zip_fd, zip_path = tempfile.mkstemp(suffix='.zip')
    os.close(zip_fd)
    try:
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED, allowZip64=True) as zipf:
            for filename in filenames:
                filepath = os.path.join(save_dir, filename)
                zipf.write(filepath, filename, compress_type=_zip_compress_type(filename))
        return zip_path
    except Exception:
        if os.path.exists(zip_path):
            try:
                os.unlink(zip_path)
            except OSError:
                pass
        raise

@app.get("/download_all")
async def download_all(background_tasks: BackgroundTasks):
    """打包下载所有文件"""
    save_dir = app_state.save_directory
    
    if not os.path.exists(save_dir):
        raise HTTPException(status_code=404, detail="工作目录不存在")
    
    files_to_zip = [f["name"] for f in list_save_directory_files(save_dir)]
    
    if not files_to_zip:
        raise HTTPException(status_code=404, detail="没有可下载的文件")
    
    try:
        zip_path = await run_in_threadpool(_build_zip, save_dir, files_to_zip)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"打包失败: {str(e)}")
    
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

@app.post("/shutdown")
async def shutdown(request: Request):
    """关闭服务（仅允许本地访问）"""
    client_ip = request.client.host
    if client_ip not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(status_code=403, detail="仅允许本地访问")
    logger.append("收到关闭服务请求", "WARN")
    if app_state.on_shutdown_request is not None:
        app_state.on_shutdown_request()
    elif app_state.server is not None:
        asyncio.create_task(_delayed_shutdown(app_state.server))
    else:
        raise HTTPException(status_code=503, detail="服务未运行")
    return {"status": "shutting down"}

async def _delayed_shutdown(server):
    """延迟关闭服务，让响应先返回"""
    await asyncio.sleep(0.5)
    try:
        server.should_exit = True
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

_TEXT_MAX_CHARS = 1024 * 1024


async def _handle_incoming_text(text: str) -> dict:
    """设备 → 主机：按配置存文件、记入聊天并通知桌面端。"""
    text = text[:_TEXT_MAX_CHARS]

    saved_filename = None
    if app_state.config.save_text_as_file and text.strip():
        save_dir = app_state.save_directory
        os.makedirs(save_dir, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        base = _sanitize_filename(f"纸条_{stamp}.txt")
        part_path = _make_part_path(save_dir)
        try:
            async with aiofiles.open(part_path, "w", encoding="utf-8") as f:
                await f.write(text)
            saved_filename, _ = _commit_part_file(save_dir, part_path, base)
            logger.append(f"已保存纸条: {saved_filename}", "SUCCESS")
        except Exception as e:
            _discard_part_file(part_path)
            logger.append(f"保存纸条失败: {e}", "ERROR")

    entry = app_state.record_incoming_chat(text)
    preview = text if len(text) <= 40 else text[:40] + "…"
    logger.append(f"收到纸条: {preview}", "SUCCESS")

    return {
        "status": "success",
        "id": entry["id"],
        "saved_file": saved_filename,
        "length": len(text),
    }


@app.post("/api/chat")
async def post_chat(request: Request):
    """网页端发送一条消息到主机聊天（记入聊天记录，按配置保存为文件）"""
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="请求体必须是JSON")
    text = data.get("text")
    if not isinstance(text, str) or not text.strip():
        raise HTTPException(status_code=400, detail="缺少 text 字段")
    return await _handle_incoming_text(text)


@app.get("/api/chat")
async def get_chat():
    """返回全部聊天消息（网页端轮询拉取，桌面端直接读内存）"""
    return {
        "messages": list(app_state.chat_messages),
        "max_id": app_state.chat_messages[-1]["id"] if app_state.chat_messages else 0,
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


def _resolve_safe_path(save_dir: str, filename: str):
    """把 filename 解析到 save_dir 内部，返回真实绝对路径；
    为空或越出 save_dir（路径穿越）则返回 None。"""
    if not filename:
        return None
    real_save_dir = os.path.realpath(save_dir)
    candidate = os.path.realpath(os.path.join(real_save_dir, filename))
    if candidate == real_save_dir or candidate.startswith(real_save_dir + os.sep):
        return candidate
    return None


def _unique_filepath(save_dir: str, filename: str):
    """在 save_dir 内为 filename 找一个不冲突的名字，返回 (filename, filepath)。"""
    filepath = os.path.join(save_dir, filename)
    if not os.path.exists(filepath):
        return filename, filepath
    name, ext = Path(filename).stem, Path(filename).suffix
    counter = 1
    while True:
        candidate = f"{name}_{counter}{ext}"
        candidate_path = os.path.join(save_dir, candidate)
        if not os.path.exists(candidate_path):
            return candidate, candidate_path
        counter += 1


_NAME_ALLOC_LOCK = threading.Lock()

_PART_PREFIX = ".czt-upload-"
_PART_SUFFIX = ".part"


def _make_part_path(save_dir: str) -> str:
    """在 save_dir 内创建一个独占的临时文件，用于写入未完成的上传内容。
    文件名以 . 开头，不会出现在 /api/files 列表，因此上传中的半成品对设备不可见。"""
    os.makedirs(save_dir, exist_ok=True)
    fd, part_path = tempfile.mkstemp(prefix=_PART_PREFIX, suffix=_PART_SUFFIX, dir=save_dir)
    os.close(fd)
    return part_path


def _commit_part_file(save_dir: str, part_path: str, filename: str):
    """把写好的临时文件原子重命名为最终文件名，返回 (filename, filepath)。
    取名与重命名在同一把锁内完成，避免两台设备同时传同名文件时互相覆盖。"""
    with _NAME_ALLOC_LOCK:
        final_name, final_path = _unique_filepath(save_dir, filename)
        os.replace(part_path, final_path)
        return final_name, final_path


def _discard_part_file(part_path: str):
    """删除未完成的上传临时文件，忽略任何异常。"""
    if not part_path:
        return
    try:
        if os.path.exists(part_path):
            os.remove(part_path)
    except OSError:
        pass


def _cleanup_stale_parts(save_dir: str):
    """清理上次异常退出遗留的临时上传文件（只处理本程序自己的命名前缀）。"""
    try:
        for name in os.listdir(save_dir):
            if name.startswith(_PART_PREFIX) and name.endswith(_PART_SUFFIX):
                _discard_part_file(os.path.join(save_dir, name))
    except OSError:
        pass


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
    
    files.sort(key=lambda item: item["mtime"], reverse=True)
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

_HOTSPOT_ADAPTER_HINTS = (
    "wi-fi direct", "hosted network", "direct virtual adapter",
    "local area connection*", "本地连接*", "移动热点",
)

_VIRTUAL_ADAPTER_HINTS = (
    "vethernet", "hyper-v", "vmware", "virtualbox", "virtual box",
    "docker", "wsl", "loopback", "npcap", "tap-windows",
    "bluetooth network connection", "蓝牙网络连接",
)

_ipconfig_lock = threading.Lock()
_ipconfig_cache: tuple[float, list[tuple[str, str]]] = (0.0, [])
_IPCONFIG_CACHE_TTL = 1.5
_NET_WATCH_INTERVAL = 4.0


def _classify_adapter(name: str) -> str:
    """按网卡名归类：hotspot（移动热点）、virtual（虚拟网卡）、lan（物理局域网）。"""
    low = (name or "").lower()
    if any(h in low for h in _HOTSPOT_ADAPTER_HINTS):
        return "hotspot"
    if any(h in low for h in _VIRTUAL_ADAPTER_HINTS):
        return "virtual"
    return "lan"


def _decode_console_output(raw: bytes) -> str:
    """控制台命令输出按系统代码页编码（中文 Windows 为 GBK）；UTF-8 模式下不能依赖默认解码。"""
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _parse_ipconfig() -> list[tuple[str, str]]:
    """解析 ipconfig 输出，返回 [(ip, 网卡类别)]。
    按适配器分块判断，热点网卡名为「Local Area Connection*」/「Wi-Fi Direct 虚拟适配器」，
    虚拟网卡如 Hyper-V「vEthernet (Default Switch)」等无法被其它设备访问。"""
    entries: list[tuple[str, str]] = []
    ip_re = re.compile(r"(\d{1,3}(?:\.\d{1,3}){3})")
    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(["ipconfig"], capture_output=True,
                              timeout=5, creationflags=creationflags)
        out = _decode_console_output(proc.stdout or b"")
    except Exception:
        return entries
    kind = "lan"
    for line in out.splitlines():
        if not line.strip():
            continue
        low = line.lower()
        if not line[:1].isspace():
            kind = _classify_adapter(line)
            continue
        if "ipv4" in low:
            m = ip_re.search(line)
            if m and _is_valid_lan_ip(m.group(1)):
                entries.append((m.group(1), kind))
    return entries


def _scan_win_adapters(ttl: float = None) -> list[tuple[str, str]]:
    """带短缓存的网卡扫描，避免同一次操作重复调用 ipconfig。"""
    global _ipconfig_cache
    ttl = _IPCONFIG_CACHE_TTL if ttl is None else ttl
    now = time.monotonic()
    with _ipconfig_lock:
        ts, cached = _ipconfig_cache
        if cached and now - ts < ttl:
            return list(cached)
    entries = _parse_ipconfig()
    with _ipconfig_lock:
        _ipconfig_cache = (now, entries)
    return entries


def _get_hotspot_ips_from_adapters() -> list[str]:
    """从网卡信息中识别热点地址，不依赖 PowerShell，用于快速判定。"""
    ips: list[str] = []
    for ip, kind in _scan_win_adapters():
        if kind == "hotspot" and ip not in ips:
            ips.append(ip)
    return ips


def _get_virtual_ips_from_adapters() -> list[str]:
    """获取虚拟网卡（Hyper-V/VMware/VirtualBox/Docker 等）的地址。"""
    ips: list[str] = []
    for ip, kind in _scan_win_adapters():
        if kind == "virtual" and ip not in ips:
            ips.append(ip)
    return ips


def _get_ips_from_adapters() -> list[str]:
    """从网卡信息补充获取本机 IP（多网卡场景，已排除虚拟网卡）"""
    ips: list[str] = []
    for ip, kind in _scan_win_adapters():
        if kind != "virtual" and ip not in ips:
            ips.append(ip)
    return ips

def get_all_local_ips() -> list[str]:
    """获取本机所有局域网 IPv4 地址（支持多网卡）。
    去重后返回，默认路由对应的主 IP 排在最前；虚拟网卡（Hyper-V/VMware/Docker 等）
    地址无法被其它设备访问，默认排除，仅在没有任何可用地址时才作为兜底返回。"""
    primary = get_local_ip()
    virtual_ips = set(_get_virtual_ips_from_adapters())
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
            stats = psutil.net_if_stats()
            for name, addrs in psutil.net_if_addrs().items():
                st = stats.get(name)
                if st is not None and not st.isup:
                    continue
                if _classify_adapter(name) == "virtual":
                    continue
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

    found.extend(_get_ips_from_adapters())

    seen: set[str] = set()
    result: list[str] = []
    skipped_virtual: list[str] = []
    for ip in [primary] + found:
        if ip and ip not in seen and _is_valid_lan_ip(ip):
            seen.add(ip)
            if ip in virtual_ips:
                skipped_virtual.append(ip)
                continue
            result.append(ip)
    if not result:
        result = skipped_virtual
    return result


PORT_FALLBACK_ATTEMPTS = 16


def open_listen_socket(preferred: int | None = None, attempts: int = PORT_FALLBACK_ATTEMPTS):
    """绑定并监听端口，返回 (实际端口, socket, 错误信息)。

    preferred 为 None 时由系统分配空闲端口；指定端口被占用时向后顺延，
    最多尝试 attempts 个连续端口。返回的 socket 直接交给 uvicorn 复用，
    这样「探测端口」和「真正监听」是同一个动作，不存在被其他进程抢走的间隙。
    """
    last_error = None
    candidates = [0] if preferred is None else range(preferred, min(preferred + attempts, 65536))
    for port in candidates:
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.bind(("0.0.0.0", port))
            sock.listen(2048)
            return sock.getsockname()[1], sock, None
        except OSError as e:
            last_error = e
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
    return None, None, last_error


def close_listen_socket(sock):
    """关闭监听 socket，忽略重复关闭等异常。"""
    if sock is None:
        return
    try:
        sock.close()
    except OSError:
        pass

# ============================================================
# 门户认证网络检测（酒店/校园等需登录的网络，设备间通常无法互通）
# ============================================================

# 连通性探测端点：(host, port, path, 期望)
#   expect 为 "204" 时期望状态行含 204；否则期望响应体包含该字符串。
# 命中任一 "ok" 即判定网络无需认证；全部返回非预期 HTTP 才判定为门户。
# 连接直接失败（无外网等）返回 unknown，保留展示，避免误隐藏可用的离线局域网。
_CAPTIVE_PROBE_TARGETS = (
    ("clients3.google.com", 80, "/generate_204", "204"),
    ("connectivitycheck.gstatic.com", 80, "/generate_204", "204"),
    ("www.msftconnecttest.com", 80, "/connecttest.txt", "Microsoft Connect Test"),
)
_CAPTIVE_PROBE_TIMEOUT = 3.0
_CAPTIVE_CACHE_TTL = 90.0


def probe_captive_portal(local_ip: str, timeout: float = _CAPTIVE_PROBE_TIMEOUT) -> str:
    """检测指定本机 IP 所在网络是否为需要认证的门户网络（captive portal）。
    返回:
      "ok"      —— 探测端点返回预期结果，网络无需认证（设备可互通）
      "portal"  —— 返回重定向或非预期内容，判定为需登录 / 设备隔离的网络
      "unknown" —— 连接失败（如无外网），无法判定，保留展示
    通过 source_address 绑定到 local_ip 发起连接，确保走对应网卡。"""
    if not _is_valid_lan_ip(local_ip):
        return "unknown"
    for host, port, path, expect in _CAPTIVE_PROBE_TARGETS:
        sock = None
        try:
            sock = socket.create_connection(
                (host, port), timeout=timeout, source_address=(local_ip, 0))
            sock.settimeout(timeout)
            req = (f"GET {path} HTTP/1.1\r\nHost: {host}\r\n"
                   f"User-Agent: {APP_ID}/captive-probe\r\n"
                   f"Accept: */*\r\nConnection: close\r\n\r\n")
            sock.sendall(req.encode("ascii"))
            data = b""
            while True:
                try:
                    chunk = sock.recv(4096)
                except socket.timeout:
                    break
                if not chunk:
                    break
                data += chunk
                if len(data) > 16384:
                    break
        except Exception:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
            continue
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
        text = data.decode("utf-8", errors="ignore")
        if not text:
            continue
        first_line = text.split("\r\n", 1)[0]
        low = text.lower()
        if expect == "204":
            if " 204 " in first_line or first_line.endswith(" 204"):
                return "ok"
        else:
            if expect in text:
                return "ok"
        # 非预期响应：重定向 / 网页内容 / 代理认证等 → 门户或受管控网络
        if (" 30" in first_line) or ("<html" in low) or ("<head" in low) \
                or ("location:" in low) or ("login" in low) \
                or first_line.startswith("HTTP/"):
            return "portal"
    return "unknown"

# ============================================================
# 网络访问自检（公用网络 + 防火墙拦截会让手机端报 ERR_TIMED_OUT）
# ============================================================

_FIREWALL_RULE_NAME = f"{APP_NAME} {APP_SUBTITLE}"

NET_CHECK_PS_SCRIPT = r'''param([string]$Ips = "")
$ErrorActionPreference = "SilentlyContinue"
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
$fwPublic = $false
$fw = Get-NetFirewallProfile -Name Public
if ($fw) { $fwPublic = [bool]$fw.Enabled }
$items = @()
foreach ($ip in ($Ips -split ",")) {
    $ip = $ip.Trim()
    if (-not $ip) { continue }
    $addr = Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -eq $ip } | Select-Object -First 1
    if (-not $addr) { continue }
    $prof = Get-NetConnectionProfile -InterfaceIndex $addr.InterfaceIndex | Select-Object -First 1
    $items += [pscustomobject]@{
        ip       = $ip
        index    = [int]$addr.InterfaceIndex
        alias    = [string]$addr.InterfaceAlias
        profile  = $(if ($prof) { [string]$prof.Name } else { "" })
        category = $(if ($prof) { [string]$prof.NetworkCategory } else { "Unknown" })
    }
}
[pscustomobject]@{
    firewallPublic = $fwPublic
    adapters       = @($items)
} | ConvertTo-Json -Depth 4 -Compress
'''

NET_FIX_PS_SCRIPT = r'''param(
    [string]$Indexes = "",
    [string]$AppPath = "",
    [string]$ResultPath = ""
)
$ErrorActionPreference = "Continue"
$lines = @()
$ok = $true
foreach ($idx in ($Indexes -split ",")) {
    $idx = $idx.Trim()
    if (-not $idx) { continue }
    try {
        Set-NetConnectionProfile -InterfaceIndex ([int]$idx) -NetworkCategory Private -ErrorAction Stop
        $lines += "OK|网卡 $idx 已设为专用网络"
    } catch {
        $ok = $false
        $lines += "ERR|网卡 $idx 设置失败：$($_.Exception.Message)"
    }
}
if ($AppPath) {
    try {
        Get-NetFirewallRule -DisplayName "@RULE@" -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction SilentlyContinue
        New-NetFirewallRule -DisplayName "@RULE@" -Direction Inbound -Action Allow -Profile Any -Program $AppPath -ErrorAction Stop | Out-Null
        $lines += "OK|已添加入站放行规则"
    } catch {
        $ok = $false
        $lines += "ERR|添加防火墙规则失败：$($_.Exception.Message)"
    }
}
$head = $(if ($ok) { "OK" } else { "ERR" })
$text = $head
foreach ($l in $lines) { $text = $text + "`n" + $l }
Set-Content -LiteralPath $ResultPath -Value $text -Encoding UTF8
'''


def _write_ps_script(name: str, content: str) -> str | None:
    """把 PowerShell 脚本写入临时文件（带 BOM，避免 PS 5.1 按 GBK 解码中文乱码）"""
    path = os.path.join(tempfile.gettempdir(), f"{APP_ID}_{name}.ps1")
    try:
        with open(path, "w", encoding="utf-8-sig") as f:
            f.write(content)
        return path
    except Exception:
        return None


def _run_net_ps(script: str, args: list[str], timeout: float = 8.0) -> dict | None:
    """执行 PowerShell 脚本并把 stdout 解析为 JSON，失败返回 None"""
    path = _write_ps_script("netcheck", script)
    if not path:
        return None
    cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", path] + args
    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout,
                              creationflags=creationflags)
    except Exception:
        return None
    raw = proc.stdout or b""
    text = ""
    for enc in ("utf-8-sig", "gbk"):
        try:
            text = raw.decode(enc)
            break
        except Exception:
            continue
    text = text.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except Exception:
        return None


def check_lan_access(ips: list[str]) -> dict:
    """检测展示用 IP 所在网卡的网络类别与公用防火墙状态。
    返回 {"checked": bool, "firewall_public": bool, "public": [网卡信息...]}"""
    result = {"checked": False, "firewall_public": False, "public": []}
    if not ips:
        return result
    data = _run_net_ps(NET_CHECK_PS_SCRIPT, ["-Ips", ",".join(ips)])
    if not isinstance(data, dict):
        return result
    result["checked"] = True
    result["firewall_public"] = bool(data.get("firewallPublic"))
    adapters = data.get("adapters") or []
    if isinstance(adapters, dict):
        adapters = [adapters]
    for a in adapters:
        if isinstance(a, dict) and str(a.get("category", "")).lower() == "public":
            result["public"].append(a)
    return result


def fix_lan_access(indexes: list[int], timeout: float = 60.0) -> tuple[bool, str]:
    """提权把指定网卡改为专用网络，并为当前程序添加入站放行规则。
    通过 UAC 提权运行 PowerShell，结果写入临时文件后轮询读取。"""
    if not indexes:
        return False, "未找到需要修复的网卡"
    script = NET_FIX_PS_SCRIPT.replace("@RULE@", _FIREWALL_RULE_NAME)
    script_path = _write_ps_script("netfix", script)
    if not script_path:
        return False, "写入修复脚本失败"
    result_path = os.path.join(tempfile.gettempdir(), f"{APP_ID}_netfix.txt")
    try:
        if os.path.exists(result_path):
            os.remove(result_path)
    except Exception:
        pass
    idx_arg = ",".join(str(i) for i in indexes)
    params = (f'-NoProfile -ExecutionPolicy Bypass -File "{script_path}" '
              f'-Indexes "{idx_arg}" -AppPath "{sys.executable}" -ResultPath "{result_path}"')
    try:
        ret = ctypes.windll.shell32.ShellExecuteW(None, "runas", "powershell.exe", params, None, 0)
    except Exception as e:
        return False, f"提权失败：{e}"
    if ret <= 32:
        if ret == 5:
            return False, "已取消或权限不足（修改网络类型需要管理员权限）"
        return False, f"无法启动提权进程（错误代码 {ret}）"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if os.path.exists(result_path):
            time.sleep(0.1)
            try:
                with open(result_path, "r", encoding="utf-8-sig") as f:
                    text = f.read().strip()
            except Exception:
                text = ""
            if text:
                lines = text.splitlines()
                ok = lines[0].strip().upper() == "OK"
                detail = "\n".join(l.split("|", 1)[-1] for l in lines[1:] if l.strip())
                return ok, detail
        time.sleep(0.25)
    return False, "操作超时，请手动在 Windows「设置 - 网络和 Internet」中把该网络改为「专用」"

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

    _ERROR_MSGS = {
        "winrt_unavailable": "系统不支持移动热点 API（需要 Windows 10/11）",
        "no_profile": "未检测到可用的网络连接，无法开启热点",
        "no_ip": "热点已开启但未能获取到热点地址，请检查无线网卡是否支持",
        "bad_mode": "内部错误：无效的热点指令",
    }

    def __init__(self):
        self._script_path: str | None = None
        self._lock = threading.Lock()

    def _ensure_script(self) -> str:
        if self._script_path and os.path.exists(self._script_path):
            return self._script_path
        path = os.path.join(tempfile.gettempdir(), f"{APP_ID}_hotspot.ps1")
        # 以带 BOM 的 UTF-8 写入，避免 PowerShell 5.1 在中文系统上按 GBK 解码导致乱码
        with open(path, "w", encoding="utf-8-sig") as f:
            f.write(HOTSPOT_PS_SCRIPT)
        self._script_path = path
        for legacy_id in APP_ID_LEGACY:
            legacy = os.path.join(tempfile.gettempdir(), f"{legacy_id}_hotspot.ps1")
            try:
                if os.path.exists(legacy):
                    os.remove(legacy)
            except Exception:
                pass
        return path

    def _run(self, mode: str, ssid: str = "", passphrase: str = "", timeout: int = 45) -> dict:
        result = {"ok": False, "state": "", "ip": "", "error": ""}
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

    def stop_async(self):
        """触发关闭热点但不等待，用于程序退出等不能阻塞的场景。"""
        try:
            script = self._ensure_script()
        except Exception:
            return
        try:
            subprocess.Popen(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                 "-File", script, "-Mode", "stop"],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass

# ============================================================
# 开机自启管理（Windows 注册表）
# ============================================================

_RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
_REG_VALUE_NAME = APP_ID

def _get_startup_command() -> str:
    """获取开机自启时运行的命令行"""
    if getattr(sys, 'frozen', False):
        return f'"{sys.executable}"'
    return f'"{sys.executable}" "{os.path.abspath(__file__)}"'

def _delete_reg_value(key, name):
    try:
        winreg.DeleteValue(key, name)
    except FileNotFoundError:
        pass

def _cleanup_legacy_auto_start():
    """删除旧标识留下的开机自启项，避免新旧两条记录导致登录时重复启动"""
    for legacy_id in APP_ID_LEGACY:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as key:
                _delete_reg_value(key, legacy_id)
        except OSError:
            pass

def _migrate_legacy_auto_start() -> bool:
    """把旧标识写入的开机自启项迁移到新标识，返回迁移后是否处于开启状态"""
    for legacy_id in APP_ID_LEGACY:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY_PATH, 0, winreg.KEY_READ) as key:
                winreg.QueryValueEx(key, legacy_id)
        except FileNotFoundError:
            continue
        except OSError:
            return False
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, _REG_VALUE_NAME, 0, winreg.REG_SZ, _get_startup_command())
                _delete_reg_value(key, legacy_id)
            logger.append(f"开机自启项已从旧标识 {legacy_id} 迁移到 {APP_ID}", "INFO")
            return True
        except OSError as e:
            logger.append(f"迁移开机自启项失败: {e}", "WARN")
            return False
    return False

def is_auto_start_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY_PATH, 0, winreg.KEY_READ) as key:
            winreg.QueryValueEx(key, _REG_VALUE_NAME)
        _cleanup_legacy_auto_start()
        return True
    except FileNotFoundError:
        return _migrate_legacy_auto_start()
    except OSError:
        return False

def set_auto_start(enabled: bool) -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, _REG_VALUE_NAME, 0, winreg.REG_SZ, _get_startup_command())
            else:
                _delete_reg_value(key, _REG_VALUE_NAME)
            for legacy_id in APP_ID_LEGACY:
                _delete_reg_value(key, legacy_id)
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
        items.append(pystray.MenuItem("显示主窗口", self._on_show_window, default=True))
        items.append(pystray.MenuItem("显示二维码", self._on_show_qr))
        items.append(pystray.MenuItem(
            lambda item: "停止服务" if is_running else "启动服务",
            self._on_toggle_server,
        ))
        items.append(pystray.MenuItem(
            lambda item: "关闭热点" if app_state.config.hotspot_enabled else "开启热点",
            self._on_toggle_hotspot,
        ))
        items.append(pystray.Menu.SEPARATOR)
        items.append(pystray.MenuItem("打开工作目录", self._on_open_dir))
        items.append(pystray.MenuItem("设置工作目录", self._on_set_dir))
        items.append(pystray.Menu.SEPARATOR)
        items.append(pystray.MenuItem("设置", self._on_settings))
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
            save_dir = app_state.save_directory
            if self.ui.server_running and self.ui.url:
                self.icon.title = f"{APP_NAME}\n运行中: {self.ui.url}\n工作目录: {save_dir}"
            elif self.ui.server_running:
                self.icon.title = f"{APP_NAME}\n运行中（当前网络不可用）\n工作目录: {save_dir}"
            else:
                self.icon.title = f"{APP_NAME}\n未启动\n工作目录: {save_dir}"
        except Exception:
            pass

    def start(self):
        if self._running:
            return
        try:
            image = self._create_icon_image()
            self.icon = pystray.Icon(APP_NAME, image, f"{APP_NAME} - 未启动\n工作目录: {app_state.save_directory}", self._make_menu())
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
            setattr(self.ui, '_tray_transitioning', False)
            self.ui._ui_visible = True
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

    def _on_toggle_hotspot(self, icon=None, item=None):
        self.ui.root.after(0, self.ui._tray_toggle_hotspot)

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
        win.title(f"{APP_FULL_NAME}")
        win.resizable(False, False)
        win.attributes('-topmost', True)
        win.transient(self.ui.root)

        qr_size = 160
        btn_size = 28
        outer_pad = 4
        gap = 2
        url_h = 28
        url_w = btn_size * 2 + qr_size + gap * 2 + 4
        w = outer_pad * 2 + url_w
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
            text_color=self.ui.ACCENT_COLOR, cursor="hand2", wraplength=url_w,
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
        self.root.title(f"{APP_FULL_NAME} v{APP_VERSION}")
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
        self.current_version = _get_current_version()

        self._nav_buttons = {}
        self._pages = {}
        self._current_page = None

        self.hotspot_manager = HotspotManager()
        self.hotspot_started_by_us = False
        self._hotspot_gen = 0
        self._hotspot_busy = False
        self._display_hotspot_ip = ""

        self._ui_visible = True
        self._net_watch_sig = None
        self._net_watch_stop = False
        self._net_watch_started = False

        self._net_check_ts = 0.0
        self._net_check_busy = False
        self._net_fix_busy = False
        self._net_fix_indexes = []
        self._net_warn_dismissed = False

        self._captive_hidden_ips: set[str] = set()
        self._captive_cache: dict[str, tuple[float, str]] = {}
        self._captive_probe_busy = False
        self._captive_probe_ts = 0.0

        self._tray = TrayIcon(self)

        self._build_layout()

        self.create_service_page()
        self.create_chat_page()
        self.create_settings_page()
        self.create_log_area()
        self.create_status_bar()

        self._show_page("service")

        self.center_window()

        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.bind("<Unmap>", self._on_window_minimized)

        self.root.after(100, self._maybe_start_tray)
        self.root.after(300, self._chat_tick)
        self.root.after(500, self._start_update_check)
        self.root.after(800, self._maybe_auto_start_server)
        self.root.after(1200, self._start_network_watch)
        self.root.after(1500, self._restore_hotspot_if_enabled)

        if app_state.config.hide_main_window_on_start:
            self.root.after(150, self._start_hidden_to_tray)
        else:
            self.root.attributes('-alpha', 1.0)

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
            text=APP_NAME,
            font=ctk.CTkFont(family="Segoe UI", size=15, weight="bold"),
            text_color=self.TEXT_PRIMARY,
        ).pack(anchor="w", padx=18)
        ctk.CTkLabel(
            brand,
            text=APP_SUBTITLE,
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=self.TEXT_SECONDARY,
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
            text=f"  {icon}  {label}" if icon else f"  {label}",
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
            self._refresh_url_display()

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
            if getattr(event, "detail", "") == "NotifyInferior" and self._tip.get("win"):
                return
            self._hide_tooltip()
            self._tip["text"] = text
            self._tip["after"] = self.root.after(350, _show)

        def _leave(event):
            if getattr(event, "detail", "") == "NotifyInferior":
                return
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
        self._add_nav_item("service", "服务", "")
        page = ctk.CTkScrollableFrame(self.page_container, fg_color="transparent", corner_radius=0)
        self._pages["service"] = page

        net_warn_card = ctk.CTkFrame(page, fg_color=("#fff8e1", "#33291a"), corner_radius=6,
                                     border_width=1, border_color=("#e0a800", "#8a6d3b"))
        self._net_warn_card = net_warn_card
        net_warn_row = ctk.CTkFrame(net_warn_card, fg_color="transparent")
        net_warn_row.pack(fill=tk.X, padx=12, pady=8)
        self._net_warn_label = ctk.CTkLabel(
            net_warn_row, text="", anchor="w", justify="left", wraplength=420,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color=("#8a6d00", "#f0c36d"))
        self._net_warn_label.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self._net_fix_btn = ctk.CTkButton(
            net_warn_row, text="一键修复", width=84, height=28, corner_radius=4,
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            fg_color="#e0a800", hover_color="#c99a00", command=self._fix_net_access)
        self._net_fix_btn.pack(side=tk.RIGHT, padx=(8, 0))
        ctk.CTkButton(
            net_warn_row, text="忽略", width=52, height=28, corner_radius=4,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            fg_color="transparent", border_width=1, border_color=("#e0a800", "#8a6d3b"),
            text_color=("#8a6d00", "#f0c36d"), hover_color=("#f5e7bf", "#40331f"),
            command=self._dismiss_net_warning).pack(side=tk.RIGHT, padx=(6, 0))

        url_card = self._make_card(page, "访问地址")
        self._url_card = url_card
        qr_row = ctk.CTkFrame(url_card, fg_color="transparent")
        qr_row.pack(fill=tk.X, padx=14, pady=(2, 6))

        self.qr_container = ctk.CTkFrame(qr_row, fg_color="transparent")
        self.qr_container.pack(side=tk.LEFT, padx=(0, 14))
        self._bind_tooltip(qr_row, "扫描二维码访问，或点击下方地址复制到浏览器打开")

        self._show_qr_placeholder()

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

        ctk.CTkFrame(control_card, height=1, fg_color=("#e5e5e5", "#404040")).pack(fill=tk.X, padx=14, pady=(2, 6))

        row1 = ctk.CTkFrame(control_card, fg_color="transparent")
        row1.pack(fill=tk.X, padx=14, pady=(0, 8))
        ctk.CTkLabel(row1, text="保存目录", width=80, anchor="w", font=ctk.CTkFont(family="Segoe UI", size=13), text_color=self.TEXT_PRIMARY).pack(side=tk.LEFT)
        self.dir_label = ctk.CTkLabel(row1, text=self._truncate_path(app_state.config.save_directory, 24), anchor="w", text_color=self.TEXT_SECONDARY, font=ctk.CTkFont(family="Segoe UI", size=13))
        self.dir_label.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self._bind_tooltip(self.dir_label, lambda: app_state.save_directory)
        ctk.CTkButton(row1, text="浏览", command=self.browse_directory, width=60, height=26, corner_radius=4, font=ctk.CTkFont(family="Segoe UI", size=12), fg_color=("#f0f0f0", "#3a3a3a"), hover_color=self.BG_NAV_HOVER, text_color=self.TEXT_PRIMARY).pack(side=tk.RIGHT, padx=(4, 0))
        ctk.CTkButton(row1, text="打开", command=self.open_directory, width=60, height=26, corner_radius=4, font=ctk.CTkFont(family="Segoe UI", size=12), fg_color=self.ACCENT_COLOR, hover_color=self.ACCENT_HOVER).pack(side=tk.RIGHT)

        hotspot_card = self._make_card(page, "热点详情")

        hs_switch_row = ctk.CTkFrame(hotspot_card, fg_color="transparent")
        hs_switch_row.pack(fill=tk.X, padx=14, pady=(6, 2))
        self.hotspot_enabled_var = tk.BooleanVar(value=app_state.config.hotspot_enabled)
        self.hotspot_switch = ctk.CTkSwitch(
            hs_switch_row, text="开启热点",
            variable=self.hotspot_enabled_var, command=self._on_hotspot_toggle,
            font=ctk.CTkFont(family="Segoe UI", size=13),
            switch_width=40, switch_height=20,
        )
        self.hotspot_switch.pack(side=tk.LEFT)
        self._bind_tooltip(self.hotspot_switch, "开启后立即创建本机热点，其他设备连接该热点即可访问服务（仅 Windows 10/11）")
        self.hotspot_status_label = ctk.CTkLabel(
            hs_switch_row, text="未开启", anchor="e",
            font=ctk.CTkFont(family="Segoe UI", size=12, weight="bold"),
            text_color=self.TEXT_SECONDARY)
        self.hotspot_status_label.pack(side=tk.RIGHT, padx=(0, 2))

        ctk.CTkFrame(hotspot_card, height=1, fg_color=("#e5e5e5", "#404040")).pack(fill=tk.X, padx=14, pady=(4, 4))

        hs_row = ctk.CTkFrame(hotspot_card, fg_color="transparent")
        hs_row.pack(fill=tk.X, padx=14, pady=(0, 2))
        ctk.CTkLabel(hs_row, text="热点名称", width=70, anchor="w",
                     font=ctk.CTkFont(family="Segoe UI", size=13), text_color=self.TEXT_PRIMARY).pack(side=tk.LEFT)
        self.hotspot_main_ssid_label = ctk.CTkLabel(hs_row, text=app_state.config.hotspot_ssid, anchor="w",
                     font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"), text_color=self.TEXT_PRIMARY)
        self.hotspot_main_ssid_label.pack(side=tk.LEFT, padx=8)

        hs_row2 = ctk.CTkFrame(hotspot_card, fg_color="transparent")
        hs_row2.pack(fill=tk.X, padx=14, pady=(0, 2))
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

        hs_tip = ctk.CTkLabel(
            hotspot_card, text="热点名称与密码可在「设置」页的「服务与热点」中修改",
            anchor="w", text_color=self.TEXT_SECONDARY,
            font=ctk.CTkFont(family="Segoe UI", size=11))
        hs_tip.pack(fill=tk.X, padx=14, pady=(2, 8))

        self._refresh_main_hotspot_display()
        self._set_hotspot_status("未开启", self.TEXT_SECONDARY)

    def create_chat_page(self):
        self._add_nav_item("chat", "纸条", "")
        page = ctk.CTkFrame(self.page_container, fg_color="transparent")
        self._pages["chat"] = page
        self._chat_last_id = -1

        top = ctk.CTkFrame(page, fg_color="transparent")
        top.pack(fill=tk.X, pady=(0, 8))
        ctk.CTkLabel(
            top, text="与设备互传文字，内容可保存为文件；悬停气泡点「复制」或双击气泡复制",
            anchor="w", text_color=self.TEXT_SECONDARY,
            font=ctk.CTkFont(family="Segoe UI", size=12)).pack(side=tk.LEFT)
        ctk.CTkButton(
            top, text="清空聊天", width=90, height=28, corner_radius=4,
            fg_color=("#f0f0f0", "#333333"), hover_color=("#e0e0e0", "#444444"),
            text_color=self.TEXT_PRIMARY, command=self._clear_chat).pack(side=tk.RIGHT)
        ctk.CTkButton(
            top, text="复制全部", width=90, height=28, corner_radius=4,
            fg_color=("#f0f0f0", "#333333"), hover_color=("#e0e0e0", "#444444"),
            text_color=self.TEXT_PRIMARY, command=self._copy_all_chat).pack(side=tk.RIGHT, padx=(0, 6))

        wrap = ctk.CTkFrame(page, fg_color=self.BG_CARD, corner_radius=6,
                            border_width=1, border_color=("#e5e5e5", "#404040"))
        wrap.pack(fill=tk.BOTH, expand=True)
        self._chat_scroll = ctk.CTkScrollableFrame(wrap, fg_color="transparent", corner_radius=0)
        self._chat_scroll.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)

        input_bar = ctk.CTkFrame(page, fg_color="transparent")
        input_bar.pack(fill=tk.X, pady=(8, 0))
        self._chat_input = ctk.CTkTextbox(
            input_bar, height=64, corner_radius=6,
            font=ctk.CTkFont(family="Segoe UI", size=13))
        self._chat_input.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self._chat_input.bind("<Control-Return>", lambda e: self._send_chat())
        btn_col = ctk.CTkFrame(input_bar, fg_color="transparent")
        btn_col.pack(side=tk.LEFT, padx=(8, 0))
        ctk.CTkButton(
            btn_col, text="发送 (Ctrl+回车)", width=130, height=32, corner_radius=4,
            command=self._send_chat).pack()
        self._chat_hint = ctk.CTkLabel(
            page, text="", anchor="w", text_color=self.TEXT_SECONDARY,
            font=ctk.CTkFont(family="Segoe UI", size=11))
        self._chat_hint.pack(fill=tk.X, pady=(4, 0))

        self._refresh_chat_ui()

    def _chat_tick(self):
        try:
            self._refresh_chat_ui()
        finally:
            self.root.after(1500, self._chat_tick)

    def _refresh_chat_ui(self):
        msgs = app_state.chat_messages
        cur_max = msgs[-1]["id"] if msgs else 0
        if cur_max == self._chat_last_id:
            return
        self._chat_last_id = cur_max
        old_first = None
        stick = True
        try:
            self._chat_scroll.update_idletasks()
            first, last = self._chat_scroll._parent_canvas.yview()
            old_first = first
            stick = last >= 0.999
        except Exception:
            old_first = None
        for w in self._chat_scroll.winfo_children():
            w.destroy()
        if not msgs:
            ctk.CTkLabel(
                self._chat_scroll,
                text="还没有消息，在下方输入发送，或让设备扫码后发来第一条",
                text_color=self.TEXT_SECONDARY,
                font=ctk.CTkFont(family="Segoe UI", size=12)).pack(pady=30)
        else:
            for m in msgs:
                self._render_chat_bubble(m)
        try:
            if stick or old_first is None:
                self._chat_scroll.update_idletasks()
                self._chat_scroll._parent_canvas.yview_moveto(1.0)
            else:
                self._chat_scroll.update_idletasks()
                self._chat_scroll._parent_canvas.yview_moveto(old_first)
        except Exception:
            pass

    def _render_chat_bubble(self, m: dict):
        out = m.get("direction") == "out"
        text = m.get("text", "")
        row = ctk.CTkFrame(self._chat_scroll, fg_color="transparent")
        row.pack(fill=tk.X, pady=3)
        bubble = ctk.CTkFrame(
            row, corner_radius=10,
            fg_color=self.ACCENT_COLOR if out else ("#f0f0f0", "#3a3a3a"))
        bubble.pack(side=tk.RIGHT if out else tk.LEFT, padx=6)
        time_str = m.get("time") or ""
        short_time = (" · " + time_str[11:16]) if len(time_str) >= 16 else ""
        meta = ctk.CTkLabel(
            bubble, text=("我" if out else "设备") + short_time, anchor="w",
            text_color="#ffffff" if out else self.TEXT_SECONDARY,
            font=ctk.CTkFont(family="Segoe UI", size=10))
        meta.pack(anchor="w", padx=10, pady=(6, 0))
        txt = ctk.CTkLabel(
            bubble, text=text, anchor="w", justify="left",
            wraplength=460,
            text_color="#ffffff" if out else self.TEXT_PRIMARY,
            font=ctk.CTkFont(family="Segoe UI", size=13))
        txt.pack(anchor="w", padx=10, pady=(2, 8))

        copy_btn = ctk.CTkButton(
            row, text="复制", width=46, height=22, corner_radius=4,
            fg_color=("#ffffff", "#3a3a3a"), hover_color=("#e5e5e5", "#4a4a4a"),
            border_width=1, border_color=("#dcdcdc", "#4a4a4a"),
            text_color=self.TEXT_SECONDARY,
            font=ctk.CTkFont(family="Segoe UI", size=10),
            command=lambda t=text: self._copy_chat_text(t))
        copy_btn.pack_forget()
        side = tk.RIGHT if out else tk.LEFT
        self._bind_chat_copy_hover(row, bubble, meta, txt, copy_btn, side)
        for w in (bubble, meta, txt):
            w.bind("<Double-Button-1>", lambda e, t=text: self._copy_chat_text(t))

    def _bind_chat_copy_hover(self, row, bubble, meta, txt, btn, side):
        state = {"after": None}

        def _pointer_in_row():
            try:
                w = self.root.winfo_containing(
                    self.root.winfo_pointerx(), self.root.winfo_pointery())
                if w is None:
                    return False
                path = str(w)
                row_path = str(row)
            except Exception:
                return False
            return path == row_path or path.startswith(row_path + ".")

        def _hide():
            state["after"] = None
            try:
                if btn.winfo_exists() and btn.winfo_ismapped() and not _pointer_in_row():
                    btn.pack_forget()
            except Exception:
                pass

        def _schedule_hide(_e=None):
            if state["after"] is not None:
                try:
                    self.root.after_cancel(state["after"])
                except Exception:
                    pass
            state["after"] = self.root.after(90, _hide)

        def _show(_e=None):
            if state["after"] is not None:
                try:
                    self.root.after_cancel(state["after"])
                except Exception:
                    pass
                state["after"] = None
            try:
                if btn.winfo_exists() and not btn.winfo_ismapped():
                    btn.pack(side=side, padx=(2, 0) if side == tk.LEFT else (0, 2))
            except Exception:
                pass

        for w in (row, bubble, meta, txt):
            w.bind("<Enter>", _show)
            w.bind("<Leave>", _schedule_hide)

    def _copy_chat_text(self, text: str):
        if not text:
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self.root.update_idletasks()
        except Exception as e:
            logger.append(f"复制纸条内容失败: {e}", "ERROR")
            self._chat_set_hint("复制失败，请稍后重试")
            return
        preview = text if len(text) <= 20 else text[:20] + "…"
        self._chat_set_hint(f"已复制到剪贴板：{preview}")
        logger.append(f"纸条内容已复制到剪贴板: {preview}", "INFO")

    def _copy_all_chat(self):
        msgs = app_state.chat_messages
        if not msgs:
            self._chat_set_hint("暂无消息可复制")
            return
        lines = []
        for m in msgs:
            who = "我" if m.get("direction") == "out" else "设备"
            time_str = m.get("time") or ""
            short = " [" + time_str[11:16] + "]" if len(time_str) >= 16 else ""
            lines.append(f"{who}{short}: {m.get('text', '')}")
        self._copy_chat_text("\n\n".join(lines))

    def _send_chat(self):
        text = self._chat_input.get("1.0", "end").strip()
        if not text:
            return
        app_state.send_outgoing_chat(text)
        self._chat_input.delete("1.0", "end")
        self._refresh_chat_ui()
        self._chat_set_hint("已发送，等待设备拉取")

    def _clear_chat(self):
        if not app_state.chat_messages:
            return
        if messagebox.askyesno("清空聊天", "确定清空所有聊天记录吗？此操作不可恢复。"):
            app_state.clear_chat()
            self._refresh_chat_ui()

    def _chat_set_hint(self, text: str):
        self._chat_hint.configure(text=text)
        self.root.after(2200, lambda: self._chat_hint.configure(text=""))

    def create_settings_page(self):
        self._add_nav_item("settings", "设置", "")
        page = ctk.CTkScrollableFrame(self.page_container, fg_color="transparent", corner_radius=0)
        self._pages["settings"] = page

        _label_font = ctk.CTkFont(family="Segoe UI", size=13)
        _entry_font = ctk.CTkFont(family="Segoe UI", size=12)

        def _row(parent, first=False, pad=4):
            row = ctk.CTkFrame(parent, fg_color="transparent")
            row.pack(fill=tk.X, padx=14, pady=(5, pad) if first else (0, pad))
            return row

        def _label(parent, text, width=72):
            return ctk.CTkLabel(parent, text=text, width=width, anchor="w",
                                font=_label_font, text_color=self.TEXT_PRIMARY)

        def _check(parent, text, var, command):
            return ctk.CTkCheckBox(
                parent, text=text, variable=var, command=command,
                font=_label_font, checkbox_width=18, checkbox_height=18,
            )

        # ---------- 卡片1：传输与网络 ----------
        net_card = self._make_card(page, "传输与网络")

        # 端口 + 上限同一行（两个数值项，合并省一行）
        net_row = _row(net_card, first=True)
        port_label = _label(net_row, "固定端口")
        port_label.pack(side=tk.LEFT)
        self._bind_tooltip(port_label, "启用后使用固定端口，否则自动分配空闲端口")
        self.port_enabled_var = tk.BooleanVar(value=app_state.config.fixed_port_enabled)
        ctk.CTkCheckBox(net_row, text="", variable=self.port_enabled_var,
                        command=self._on_port_changed, width=24,
                        checkbox_width=18, checkbox_height=18).pack(side=tk.LEFT)
        self.port_entry = ctk.CTkEntry(net_row, width=76, height=28, corner_radius=4, font=_entry_font)
        self.port_entry.pack(side=tk.LEFT, padx=(6, 16))
        self.port_entry.insert(0, str(app_state.config.fixed_port))
        self.port_entry.bind("<KeyRelease>", lambda e: self._debounce("port", self._on_port_changed))
        self.port_entry.bind("<FocusOut>", lambda e: self._flush_debounce("port", self._on_port_changed))
        self._toggle_port_input()

        _label(net_row, "单文件上限", width=76).pack(side=tk.LEFT)
        self.max_size_var = tk.StringVar(value=str(app_state.config.max_file_size_mb))
        self.max_size_spin = ctk.CTkEntry(
            net_row, width=70, height=28, corner_radius=4,
            textvariable=self.max_size_var, font=_entry_font)
        self.max_size_spin.pack(side=tk.LEFT, padx=(0, 4))
        self.max_size_spin.bind("<KeyRelease>", lambda e: self._debounce("max_size", self._on_max_size_changed))
        self.max_size_spin.bind("<FocusOut>", lambda e: self._flush_debounce("max_size", self._on_max_size_focus_out))
        ctk.CTkLabel(net_row, text="MB", anchor="w", font=_label_font,
                     text_color=self.TEXT_SECONDARY).pack(side=tk.LEFT)
        self._bind_tooltip(self.max_size_spin, f"超过该上限的文件将被拒绝上传（1-{MAX_FILE_SIZE_MB_LIMIT}MB）")

        # 热点凭据
        hs_row = _row(net_card)
        _label(hs_row, "热点名称").pack(side=tk.LEFT)
        self.hotspot_ssid_var = tk.StringVar(value=app_state.config.hotspot_ssid)
        self.hotspot_ssid_entry = ctk.CTkEntry(
            hs_row, width=130, height=28, corner_radius=4,
            textvariable=self.hotspot_ssid_var, font=_entry_font)
        self.hotspot_ssid_entry.pack(side=tk.LEFT, padx=(0, 12))
        self.hotspot_ssid_entry.bind("<KeyRelease>", lambda e: self._debounce("hotspot", self._on_hotspot_credentials_changed))
        self.hotspot_ssid_entry.bind("<FocusOut>", lambda e: self._flush_debounce("hotspot", self._on_hotspot_credentials_changed))

        ctk.CTkLabel(hs_row, text="密码", font=_label_font,
                     text_color=self.TEXT_PRIMARY).pack(side=tk.LEFT)
        self.hotspot_pwd_var = tk.StringVar(value=app_state.config.hotspot_password)
        self.hotspot_pwd_entry = ctk.CTkEntry(
            hs_row, width=100, height=28, corner_radius=4,
            textvariable=self.hotspot_pwd_var, show="*", font=_entry_font)
        self.hotspot_pwd_entry.pack(side=tk.LEFT, padx=(6, 2))
        self.hotspot_pwd_entry.bind("<KeyRelease>", lambda e: self._debounce("hotspot", self._on_hotspot_credentials_changed))
        self.hotspot_pwd_entry.bind("<FocusOut>", lambda e: self._flush_debounce("hotspot", self._on_hotspot_credentials_changed))

        self.hotspot_show_var = tk.BooleanVar(value=False)
        self.hotspot_pwd_toggle = ctk.CTkLabel(
            hs_row, text="显示", cursor="hand2", width=32,
            font=_entry_font, text_color=self.ACCENT_COLOR)
        self.hotspot_pwd_toggle.pack(side=tk.LEFT)
        self.hotspot_pwd_toggle.bind("<Button-1>", lambda e: self._toggle_hotspot_pwd_visibility())

        self._bind_tooltip(hs_row, "热点名称不超过 32 个字符，密码 8-63 个字符；\n开启或关闭热点请在「服务」页的「热点详情」中操作")
        self._refresh_hotspot_input_state()

        # 两个行为开关同一行
        behavior_row = _row(net_card)
        self.hide_captive_var = tk.BooleanVar(value=app_state.config.hide_captive_network)
        self._hide_captive_cb = _check(behavior_row, "隐藏需认证的网络", self.hide_captive_var,
                                       self._on_hide_captive_toggle)
        self._hide_captive_cb.pack(side=tk.LEFT)
        self._bind_tooltip(self._hide_captive_cb,
                           "酒店/校园等需登录认证的网络，设备间通常无法互通；开启后自动检测并隐藏这类地址")

        self.save_text_var = tk.BooleanVar(value=app_state.config.save_text_as_file)
        self._save_text_cb = _check(behavior_row, "纸条另存为 .txt", self.save_text_var,
                                    self._on_save_text_toggle)
        self._save_text_cb.pack(side=tk.LEFT, padx=(24, 0))
        self._bind_tooltip(self._save_text_cb,
                           "关闭后不再在工作目录生成 .txt 文件，纸条仍会显示在「纸条」页")

        self._poll_interval_var = tk.StringVar(value=str(app_state.config.chat_poll_interval_sec))
        ctk.CTkLabel(behavior_row, text="网页刷新", height=24, font=_label_font,
                     text_color=self.TEXT_PRIMARY).pack(side=tk.LEFT, padx=(24, 4))
        ctk.CTkOptionMenu(
            behavior_row, variable=self._poll_interval_var,
            values=[str(i) for i in (1, 2, 3, 5, 10, 30)],
            height=26, width=64, corner_radius=4, font=_entry_font,
            command=self._on_poll_interval_changed,
        ).pack(side=tk.LEFT)
        ctk.CTkLabel(behavior_row, text="秒", height=24, font=_label_font,
                     text_color=self.TEXT_PRIMARY).pack(side=tk.LEFT, padx=(4, 0))
        self._bind_tooltip(behavior_row,
                           "隐藏需认证的网络：酒店/校园等需登录的网络，设备间通常无法互通\n"
                           "纸条另存为 .txt：关闭后不再生成 .txt，纸条仍显示在「纸条」页\n"
                           "网页刷新：手机网页端拉取新纸条的间隔，调大更省电，仅在纸条页可见时生效")

        # ---------- 卡片2：启动与窗口 ----------
        start_card = self._make_card(page, "启动与窗口")

        # 三个启动开关同一行
        boot_row = _row(start_card, first=True)
        self.auto_start_windows_var = tk.BooleanVar(value=is_auto_start_enabled())
        self._auto_start_windows_cb = _check(boot_row, "开机自启动", self.auto_start_windows_var,
                                             self._on_auto_start_windows_toggle)
        self._auto_start_windows_cb.pack(side=tk.LEFT, padx=(0, 22))
        self._bind_tooltip(self._auto_start_windows_cb, "登录 Windows 后自动运行本程序")

        self.auto_start_var = tk.BooleanVar(value=app_state.config.auto_start_server)
        self._auto_start_cb = _check(boot_row, "自动开启服务", self.auto_start_var,
                                     self._on_auto_start_toggle)
        self._auto_start_cb.pack(side=tk.LEFT, padx=(0, 22))
        self._bind_tooltip(self._auto_start_cb, "程序启动后自动开启局域网快传服务，无需手动点击")

        self.hide_main_window_var = tk.BooleanVar(value=app_state.config.hide_main_window_on_start)
        self._hide_window_cb = _check(boot_row, "隐藏主窗口", self.hide_main_window_var,
                                      self._on_hide_main_window_toggle)
        self._hide_window_cb.pack(side=tk.LEFT)
        self._bind_tooltip(self._hide_window_cb, "启动后不显示主窗口，直接进入系统托盘运行")

        close_row = _row(start_card)
        _label(close_row, "关闭窗口时", width=76).pack(side=tk.LEFT)
        self.close_action_var = tk.BooleanVar(value=app_state.config.minimize_to_tray_on_close)
        ctk.CTkRadioButton(
            close_row, text="最小化到托盘",
            variable=self.close_action_var, value=True,
            command=lambda: self._on_close_action_toggle(True),
            font=_label_font, radiobutton_width=18, radiobutton_height=18,
        ).pack(side=tk.LEFT, padx=(0, 18))
        ctk.CTkRadioButton(
            close_row, text="直接退出程序",
            variable=self.close_action_var, value=False,
            command=lambda: self._on_close_action_toggle(False),
            font=_label_font, radiobutton_width=18, radiobutton_height=18,
        ).pack(side=tk.LEFT)
        self._bind_tooltip(close_row, "点击窗口关闭按钮时的行为：最小化到托盘可让服务继续运行")

        # ---------- 卡片3：界面 ----------
        look_card = self._make_card(page, "界面")

        font_row = _row(look_card, first=True)
        _label(font_row, "界面字体", width=76).pack(side=tk.LEFT)

        try:
            import tkinter.font as tkfont
            _installed = set(tkfont.families())
        except Exception:
            _installed = set()

        _PRIORITY_FONTS = [
            "Segoe UI", "Segoe UI Variable",
            "Microsoft YaHei UI", "Microsoft YaHei", "微软雅黑",
            "PingFang SC", "思源黑体", "Source Han Sans SC", "Noto Sans SC",
            "HarmonyOS Sans SC", "HarmonyOS Sans",
            "Arial", "Helvetica", "Calibri", "Calibri Light", "Tahoma", "Verdana",
            "Consolas", "Courier New",
            "SimSun", "宋体", "SimHei", "黑体", "KaiTi", "楷体", "FangSong", "仿宋",
            "DengXian", "等线", "YouYuan", "幼圆",
        ]
        _available_fonts = [f for f in _PRIORITY_FONTS if f in _installed]
        _seen = set(_available_fonts)
        for f in sorted(_installed):
            if f and not f.startswith("@") and f not in _seen:
                _available_fonts.append(f)

        current_font = app_state.config.ui_font_family
        if current_font not in _available_fonts:
            _available_fonts = [current_font] + _available_fonts

        self._font_family_var = tk.StringVar(value=current_font)
        font_menu = ctk.CTkOptionMenu(
            font_row, variable=self._font_family_var,
            values=_available_fonts, height=28, width=180, corner_radius=4,
            font=_entry_font,
        )
        font_menu.pack(side=tk.LEFT, padx=(0, 14))

        ctk.CTkLabel(font_row, text="字号", font=_label_font,
                     text_color=self.TEXT_PRIMARY).pack(side=tk.LEFT)
        self._font_size_var = tk.StringVar(value=str(app_state.config.ui_font_size))
        size_menu = ctk.CTkOptionMenu(
            font_row, variable=self._font_size_var,
            values=[str(i) for i in range(9, 25)], height=28, width=64, corner_radius=4,
            font=_entry_font,
        )
        size_menu.pack(side=tk.LEFT, padx=(6, 0))

        self._font_family_var.trace_add("write", lambda *a: self._on_font_changed())
        self._font_size_var.trace_add("write", lambda *a: self._on_font_changed())
        self._bind_tooltip(font_row, "修改字体或字号后需重启应用才能生效")

        # ---------- 卡片4：关于与更新 ----------
        about_card = self._make_card(page, "关于与更新")

        info_row = _row(about_card, first=True)
        ctk.CTkLabel(
            info_row, text=APP_FULL_NAME, anchor="w",
            font=ctk.CTkFont(family="Segoe UI", size=14, weight="bold"),
            text_color=self.TEXT_PRIMARY,
        ).pack(side=tk.LEFT)
        ctk.CTkLabel(
            info_row, text=f"v{APP_VERSION}", anchor="w", font=_entry_font,
            text_color=self.TEXT_SECONDARY,
        ).pack(side=tk.LEFT, padx=(8, 0))
        self.check_update_btn = ctk.CTkButton(
            info_row, text="检查更新", command=self._check_update_async,
            height=26, corner_radius=4, width=84, font=_entry_font,
            fg_color=self.ACCENT_COLOR, hover_color=self.ACCENT_HOVER,
        )
        self.check_update_btn.pack(side=tk.LEFT, padx=(14, 0))

        last_check = app_state.config.update_last_check
        last_label_text = f"上次检查: {last_check}" if last_check else "上次检查: 从未"
        self.update_last_check_label = ctk.CTkLabel(
            info_row, text=last_label_text, text_color=self.TEXT_SECONDARY,
            font=ctk.CTkFont(family="Segoe UI", size=11))
        self.update_last_check_label.pack(side=tk.RIGHT)

        link_row = _row(about_card)
        ctk.CTkLabel(
            link_row, text=f"作者 {APP_AUTHOR}", anchor="w", font=_entry_font,
            text_color=self.TEXT_SECONDARY,
        ).pack(side=tk.LEFT)
        author_link = ctk.CTkLabel(
            link_row, text=GITEE_OWNER, text_color=self.ACCENT_COLOR,
            cursor="hand2", font=ctk.CTkFont(family="Segoe UI", size=12, underline=True))
        author_link.pack(side=tk.LEFT, padx=(8, 0))
        author_link.bind("<Button-1>", lambda e: webbrowser.open(GITEE_AUTHOR_URL))
        self._bind_tooltip(author_link, "打开作者主页")

        self.auto_update_var = tk.BooleanVar(value=app_state.config.auto_update_enabled)
        self._auto_update_cb = _check(link_row, "自动检查更新", self.auto_update_var,
                                      self._on_auto_update_toggle)
        self._auto_update_cb.pack(side=tk.LEFT, padx=(24, 0))
        self._bind_tooltip(self._auto_update_cb, "启动时自动检查是否有新版本可用")

        repo_link = ctk.CTkLabel(
            link_row, text="项目主页", text_color=self.ACCENT_COLOR,
            cursor="hand2", font=ctk.CTkFont(family="Segoe UI", size=12, underline=True))
        repo_link.pack(side=tk.RIGHT)
        repo_link.bind("<Button-1>", lambda e: webbrowser.open(GITEE_REPO_URL))
        self._bind_tooltip(repo_link, "打开项目主页")

    def _on_font_changed(self):
        new_family = self._font_family_var.get()
        try:
            new_size = int(self._font_size_var.get())
        except ValueError:
            return

        old_family = app_state.config.ui_font_family
        old_size = app_state.config.ui_font_size

        if new_family == old_family and new_size == old_size:
            return

        app_state.config.ui_font_family = new_family
        app_state.config.ui_font_size = new_size

        result = messagebox.askyesnocancel(
            "重启应用",
            f"字体已修改为「{new_family} {new_size}」，\n"
            f"新设置需要重启应用才能生效。\n\n"
            f"点击「是」立即重启，「否」保存设置下次启动时生效，「取消」放弃修改。",
        )
        if result is True:
            self._restart_app()
        elif result is False:
            pass
        else:
            app_state.config.ui_font_family = old_family
            app_state.config.ui_font_size = old_size
            self._font_family_var.set(old_family)
            self._font_size_var.set(str(old_size))

    def _on_poll_interval_changed(self, value):
        try:
            app_state.config.chat_poll_interval_sec = int(value)
        except (TypeError, ValueError):
            return
        logger.append(f"网页刷新间隔已设为 {value} 秒，手机端刷新页面后生效", "INFO")

    def _restart_app(self):
        try:
            if getattr(sys, "frozen", False):
                cmd = [sys.executable] + sys.argv[1:]
                subprocess.Popen(
                    cmd, close_fds=True, env=self._clean_pyi_env(),
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            else:
                subprocess.Popen([sys.executable] + sys.argv)
        except Exception:
            pass
        try:
            if self._tray:
                self._tray.stop()
        except Exception:
            pass
        self.root.destroy()

    def create_log_area(self):
        self._add_nav_item("log", "日志", "")
        page = ctk.CTkFrame(self.page_container, fg_color="transparent")
        self._pages["log"] = page

        toolbar = ctk.CTkFrame(page, fg_color=self.BG_CARD, corner_radius=6, border_width=1, border_color=("#e5e5e5", "#404040"))
        toolbar.pack(fill=tk.X, pady=(0, 8))

        search_var = ctk.StringVar(value="")
        search_entry = ctk.CTkEntry(
            toolbar, textvariable=search_var, placeholder_text="搜索日志内容...",
            height=32, font=ctk.CTkFont(family="Segoe UI", size=12),
            corner_radius=4, border_width=1,
        )
        search_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(10, 8), pady=8)

        def _on_search(*args):
            logger.set_filter_keyword(search_var.get())
        search_var.trace_add("write", _on_search)

        filter_var = ctk.StringVar(value="全部")
        level_map = {"全部": "ALL", "INFO": "INFO", "SUCCESS": "SUCCESS", "WARN": "WARN", "ERROR": "ERROR"}
        filter_menu = ctk.CTkOptionMenu(
            toolbar, variable=filter_var,
            values=["全部", "INFO", "SUCCESS", "WARN", "ERROR"],
            height=32, width=90, corner_radius=4,
            font=ctk.CTkFont(family="Segoe UI", size=12),
        )
        filter_menu.pack(side=tk.LEFT, padx=(0, 4), pady=8)
        filter_var.trace_add("write", lambda *a: logger.set_filter_level(level_map.get(filter_var.get(), "ALL")))

        self._log_paused = False
        pause_btn = ctk.CTkButton(
            toolbar, text="暂停", width=80, height=32, corner_radius=4,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            fg_color=("#f0f0f0", "#333333"), hover_color=("#e0e0e0", "#444444"),
            text_color=self.TEXT_PRIMARY,
        )
        pause_btn.pack(side=tk.LEFT, padx=4, pady=8)

        def _toggle_pause():
            self._log_paused = not self._log_paused
            if self._log_paused:
                pause_btn.configure(text="继续")
            else:
                pause_btn.configure(text="暂停")
            logger.set_paused(self._log_paused)
        pause_btn.configure(command=_toggle_pause)

        export_btn = ctk.CTkButton(
            toolbar, text="导出", width=70, height=32, corner_radius=4,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            fg_color=("#f0f0f0", "#333333"), hover_color=("#e0e0e0", "#444444"),
            text_color=self.TEXT_PRIMARY,
            command=self._export_log,
        )
        export_btn.pack(side=tk.LEFT, padx=4, pady=8)

        clear_btn = ctk.CTkButton(
            toolbar, text="清空", width=70, height=32, corner_radius=4,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            fg_color=("#f0f0f0", "#333333"), hover_color=("#e0e0e0", "#444444"),
            text_color=self.TEXT_PRIMARY,
            command=self._clear_log,
        )
        clear_btn.pack(side=tk.LEFT, padx=(4, 10), pady=8)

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

    def _export_log(self):
        from tkinter import filedialog
        path = filedialog.asksaveasfilename(
            defaultextension=".log",
            filetypes=[("日志文件", "*.log"), ("文本文件", "*.txt"), ("所有文件", "*.*")],
            title="导出日志",
            initialfile=f"log_{time.strftime('%Y%m%d_%H%M%S')}.log",
        )
        if path:
            try:
                logger.export(path)
                logger.append(f"日志已导出到: {path}", "SUCCESS")
            except Exception as e:
                messagebox.showerror("导出失败", f"导出日志失败:\n{e}")

    def _clear_log(self):
        if messagebox.askyesno("清空日志", "确定要清空所有日志吗？"):
            logger.clear()
    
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

    def _debounce(self, key, func, delay=400):
        """输入框按键触发时延迟执行，避免每敲一个键就写一次配置"""
        jobs = getattr(self, "_debounce_jobs", None)
        if jobs is None:
            jobs = self._debounce_jobs = {}
        job = jobs.pop(key, None)
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
        jobs[key] = self.root.after(delay, lambda: (jobs.pop(key, None), func()))

    def _flush_debounce(self, key, func):
        """失焦等场景立即执行，并取消尚未触发的延迟任务"""
        jobs = getattr(self, "_debounce_jobs", None)
        if jobs:
            job = jobs.pop(key, None)
            if job is not None:
                try:
                    self.root.after_cancel(job)
                except Exception:
                    pass
        func()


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
            os.startfile(dir_path)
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

    def _set_hotspot_status(self, text: str, color):
        if hasattr(self, "hotspot_status_label"):
            self.hotspot_status_label.configure(text=text, text_color=color)

    def _hotspot_alert(self, title: str, message: str):
        if getattr(self, "_ui_visible", True):
            messagebox.showerror(title, message)
        else:
            self._tray.notify(message, title)

    def _refresh_hotspot_input_state(self):
        """同步凭据输入与开关的可用状态（凭据始终可编辑）。"""
        if hasattr(self, "hotspot_ssid_entry"):
            self.hotspot_ssid_entry.configure(state="normal")
        if hasattr(self, "hotspot_pwd_entry"):
            self.hotspot_pwd_entry.configure(state="normal")
        if hasattr(self, "hotspot_pwd_toggle"):
            self.hotspot_pwd_toggle.configure(text_color=self.ACCENT_COLOR)

    def _on_hotspot_toggle(self):
        enabled = bool(self.hotspot_enabled_var.get())
        app_state.config.hotspot_enabled = enabled
        self._refresh_main_hotspot_display()
        self._tray.update_menu()
        if enabled:
            self._set_hotspot_status("开启中...", "#f39c12")
            self._start_hotspot_async(
                on_success=self._on_hotspot_started,
                on_failure=self._on_hotspot_start_failed,
            )
        else:
            self._set_hotspot_status("关闭中...", self.TEXT_SECONDARY)
            self._stop_hotspot_async()

    def _tray_toggle_hotspot(self):
        self.hotspot_enabled_var.set(not bool(app_state.config.hotspot_enabled))
        self._on_hotspot_toggle()

    def _toggle_hotspot_pwd_visibility(self):
        self.hotspot_show_var.set(not self.hotspot_show_var.get())
        show = "" if self.hotspot_show_var.get() else "*"
        self.hotspot_pwd_entry.configure(show=show)
        if hasattr(self, "hotspot_pwd_toggle"):
            self.hotspot_pwd_toggle.configure(text="隐藏" if self.hotspot_show_var.get() else "显示")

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
        if not hasattr(self, "hotspot_main_ssid_label"):
            return
        self.hotspot_main_ssid_label.configure(text=app_state.config.hotspot_ssid or "—")
        self._update_main_pwd_label()

    def _on_hotspot_credentials_changed(self):
        ssid = self.hotspot_ssid_var.get().strip()
        pwd = self.hotspot_pwd_var.get()
        if ssid and 1 <= len(ssid) <= 32:
            app_state.config.hotspot_ssid = ssid
        if pwd and 8 <= len(pwd) <= 63:
            app_state.config.hotspot_password = pwd
        self._refresh_main_hotspot_display()
        if getattr(self, "hotspot_started_by_us", False):
            logger.append("热点配置已修改，重新开启热点后生效", "INFO")

    def _validate_hotspot_credentials(self) -> tuple[str, str, str]:
        ssid = self.hotspot_ssid_var.get().strip()
        pwd = self.hotspot_pwd_var.get()
        if not ssid or len(ssid) > 32:
            return "", "", "热点名称不能为空且不超过 32 个字符"
        if not pwd or len(pwd) < 8 or len(pwd) > 63:
            return "", "", "热点密码需为 8-63 个字符"
        return ssid, pwd, ""

    def _start_hotspot_async(self, on_success, on_failure):
        """后台开启热点，避免 PowerShell 调用阻塞 Tk 主线程。"""
        ssid, pwd, err = self._validate_hotspot_credentials()
        if err:
            on_failure(err)
            return
        app_state.config.hotspot_ssid = ssid
        app_state.config.hotspot_password = pwd
        self._hotspot_busy = True
        self._hotspot_gen += 1
        gen = self._hotspot_gen

        def _worker():
            was_on = False
            try:
                was_on = self.hotspot_manager.probe().get("state") == "On"
            except Exception:
                pass
            ok, result = self.hotspot_manager.start(ssid, pwd)
            if gen != self._hotspot_gen:
                if ok:
                    self.hotspot_manager.stop()
                return
            if ok:
                self.hotspot_started_by_us = not was_on
                self.root.after(0, lambda: on_success(result))
            else:
                self.root.after(0, lambda: on_failure(result))

        threading.Thread(target=_worker, daemon=True).start()

    def _stop_hotspot_async(self):
        self._hotspot_gen += 1
        if not getattr(self, "hotspot_started_by_us", False):
            self._hotspot_busy = False
            self._set_hotspot_status("未开启", self.TEXT_SECONDARY)
            self._tray.update_menu()
            self._refresh_url_display()
            return
        logger.append("正在关闭热点...", "WARN")
        self._hotspot_busy = True

        def _worker():
            try:
                self.hotspot_manager.stop()
            except Exception:
                pass
            self.hotspot_started_by_us = False
            self.root.after(0, self._on_hotspot_stopped)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_hotspot_stopped_ui(self):
        self._set_hotspot_status("未开启", self.TEXT_SECONDARY)
        if hasattr(self, "_tray"):
            self._tray.update_menu()
        logger.append("热点已关闭", "INFO")

    def _on_hotspot_stopped(self):
        self._hotspot_busy = False
        self._on_hotspot_stopped_ui()
        self._refresh_url_display()

    def _on_hotspot_started(self, ip: str):
        self._hotspot_busy = False
        self._set_hotspot_status(f"已开启 · {app_state.config.hotspot_ssid}", "#27ae60")
        self._tray.update_menu()
        logger.append(f"热点已开启：{app_state.config.hotspot_ssid}（{ip}）", "SUCCESS")
        self._refresh_url_display(ip)

    def _on_hotspot_start_failed(self, err: str):
        self._hotspot_busy = False
        logger.append(f"开启热点失败：{err}", "ERROR")
        self.hotspot_enabled_var.set(False)
        app_state.config.hotspot_enabled = False
        self._tray.update_menu()
        self._set_hotspot_status("开启失败", "#e74c3c")
        self._refresh_main_hotspot_display()
        self._hotspot_alert("开启热点失败", err)
        self._refresh_url_display()

    def _restore_hotspot_if_enabled(self):
        if not app_state.config.hotspot_enabled:
            return
        if getattr(self, "_hotspot_busy", False):
            return
        self._set_hotspot_status("开启中...", "#f39c12")
        self._start_hotspot_async(
            on_success=self._on_hotspot_started,
            on_failure=self._on_hotspot_restore_failed,
        )

    def _on_hotspot_restore_failed(self, err: str):
        self._hotspot_busy = False
        logger.append(f"恢复热点失败：{err}", "WARN")
        self.hotspot_enabled_var.set(False)
        app_state.config.hotspot_enabled = False
        self._tray.update_menu()
        self._set_hotspot_status("未开启", self.TEXT_SECONDARY)

    def start_server(self):
        if self.server_running:
            return
        
        preferred = None
        if self.port_enabled_var.get():
            try:
                port = int(self.port_entry.get())
                if not (1 <= port <= 65535):
                    raise ValueError
            except ValueError:
                messagebox.showerror("错误", "端口必须在 1-65535 范围内")
                return
            preferred = port

        actual_port, sock, err = open_listen_socket(preferred)
        if sock is None:
            logger.append(f"端口分配失败: {err}", "ERROR")
            messagebox.showerror("无法启动", f"未找到可用端口:\n{err}")
            return

        if preferred is not None and actual_port != preferred:
            logger.append(
                f"端口 {preferred} 已被占用，已顺延到 {actual_port}", "WARN"
            )

        self._do_start_server(actual_port, sock=sock)

    def _do_start_server(self, port, hotspot_ip: str = "", sock=None):
        local_ips = self._build_display_ips(hotspot_ip)
        if not local_ips:
            close_listen_socket(sock)
            self.start_button.configure(state="normal")
            self.status_text.configure(text="未启动", text_color="#e74c3c")
            logger.append("未检测到可用的局域网地址，请检查网络连接", "ERROR")
            messagebox.showerror("无法启动", "未检测到可用的局域网地址，请连接网络或开启热点后重试")
            return
        self.urls = [f"http://{ip}:{port}" for ip in local_ips]
        self.url = self.urls[0]
        self.current_port = port
        
        self.dir_label.configure(text=self._truncate_path(app_state.config.save_directory))
        
        if self.port_enabled_var.get():
            self.port_entry.configure(state="normal")
            self.port_entry.delete(0, tk.END)
            self.port_entry.insert(0, str(port))
            self.port_entry.configure(state="disabled")
        
        logger.append(f"正在启动服务: {'  '.join(self.urls)}", "INFO")
        
        self._server = None
        app_state.server = None
        app_state.on_shutdown_request = lambda: self.root.after(0, self.stop_server)
        app_state.on_chat_received = lambda text: self.root.after(0, self._on_chat_received, text)
        self.server_thread = threading.Thread(target=self._run_server, args=(port, sock), daemon=True)
        self.server_thread.start()
        
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.status_text.configure(text="运行中", text_color="#27ae60")
        self.server_running = True
        
        self._show_qr_codes(self.urls)

        self._tray.update_menu()
        self._tray.update_tooltip()

        self._check_net_access_async()
        self._check_captive_async()

    def _run_server(self, port, sock=None):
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
            app_state.server = server
            try:
                server.run(sockets=[sock] if sock is not None else None)
            finally:
                close_listen_socket(sock)
                if app_state.server is server:
                    app_state.server = None
        except BaseException as e:
            close_listen_socket(sock)
            logger.append(f"服务异常: {e}", "ERROR")
            self.root.after(0, self._on_server_error)
    
    def _on_server_error(self):
        self.server_running = False
        self._server = None
        app_state.server = None
        app_state.on_shutdown_request = None
        self.start_button.configure(state="normal")
        self.stop_button.configure(state="disabled")
        self.status_text.configure(text="已停止", text_color="#e74c3c")
        self._show_qr_placeholder()
        self._tray.update_menu()
        self._tray.update_tooltip()
    
    def stop_server(self):
        if not self.server_running:
            return

        logger.append("正在停止服务...", "WARN")
        self.server_running = False
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="disabled")
        self.status_text.configure(text="正在停止...", text_color=self.TEXT_SECONDARY)

        if self._server is not None:
            try:
                self._server.should_exit = True
            except Exception:
                pass

        _server_ref = self._server
        _thread_ref = self.server_thread
        self._server = None
        app_state.server = None
        app_state.on_shutdown_request = None
        self.server_thread = None

        def _do_join_and_cleanup():
            try:
                if _thread_ref is not None:
                    _thread_ref.join(timeout=3)
            except Exception:
                pass
            self.root.after(0, self._finish_stop_server)

        threading.Thread(target=_do_join_and_cleanup, daemon=True).start()

    def _signal_server_stop(self):
        self._hotspot_gen += 1
        self._stop_hotspot_on_exit()
        if self._server is not None:
            try:
                self._server.should_exit = True
            except Exception:
                pass
        self._server = None
        app_state.server = None
        app_state.on_shutdown_request = None
        self.server_thread = None
        self.server_running = False

    def _stop_hotspot_on_exit(self):
        if getattr(self, "hotspot_started_by_us", False):
            logger.append("正在关闭热点...", "WARN")
            self.hotspot_manager.stop_async()
            self.hotspot_started_by_us = False

    def _finish_stop_server(self):
        self.start_button.configure(state="normal")
        self.stop_button.configure(state="disabled")
        self.status_text.configure(text="已停止", text_color="#e74c3c")
        self._show_qr_placeholder()
        self._hide_net_warning()
        self._captive_hidden_ips.clear()
        self._captive_probe_ts = 0.0
        logger.append("服务已停止", "INFO")
        self._tray.update_menu()
        self._tray.update_tooltip()
    
    def _build_display_ips(self, hotspot_ip: str = "") -> list[str]:
        """根据 config.hotspot_enabled 构造应展示的本机 IP 列表。
        - 启用热点：热点地址置于列表首位，其余为本机局域网地址。
        - 未启用：过滤掉热点/虚拟网卡地址，仅展示局域网地址。"""
        enabled = app_state.config.hotspot_enabled
        hotspot_ips = _get_hotspot_ips_from_adapters()
        if not hotspot_ip and enabled and hotspot_ips:
            hotspot_ip = hotspot_ips[0]
        hotspot_set = set(hotspot_ips)
        if hotspot_ip:
            hotspot_set.add(hotspot_ip)
        self._display_hotspot_ip = hotspot_ip if enabled else ""

        local_ips: list[str] = []
        if enabled and hotspot_ip:
            local_ips.append(hotspot_ip)
        for ip in get_all_local_ips():
            if not enabled and ip in hotspot_set:
                continue
            if ip not in local_ips:
                local_ips.append(ip)
        if not local_ips:
            fallback = get_local_ip()
            if _is_valid_lan_ip(fallback) and (enabled or fallback not in hotspot_set):
                local_ips.append(fallback)
        # 过滤掉被判定为需认证 / 设备无法互通的网络地址（热点地址始终保留）
        hidden = set(getattr(self, "_captive_hidden_ips", set()))
        if hidden and app_state.config.hide_captive_network:
            hotspot_keep = hotspot_ip if enabled else ""
            local_ips = [ip for ip in local_ips
                         if ip == hotspot_keep or ip not in hidden]
        return local_ips

    def _refresh_url_display(self, hotspot_ip: str = ""):
        """服务运行中依据当前配置刷新地址列表与二维码（不重启服务）。"""
        if not getattr(self, "server_running", False) or not getattr(self, "current_port", None):
            return
        local_ips = self._build_display_ips(hotspot_ip)
        if not local_ips:
            self.urls = []
            self.url = ""
            # 区分空列表的原因：全部地址被认证网络过滤隐藏，还是真的无可用地址
            if app_state.config.hide_captive_network and getattr(self, "_captive_hidden_ips", set()):
                self._show_qr_captive_placeholder()
            else:
                self._show_qr_placeholder()
            self._tray.update_menu()
            self._tray.update_tooltip()
            self._check_captive_async()
            return
        self.urls = [f"http://{ip}:{self.current_port}" for ip in local_ips]
        self.url = self.urls[0] if self.urls else ""
        self._show_qr_codes(self.urls)
        self._tray.update_menu()
        self._tray.update_tooltip()
        self._check_captive_async()

    def _reset_qr_container(self):
        for w in self.qr_container.winfo_children():
            w.destroy()

    def _show_qr_placeholder(self):
        self._reset_qr_container()
        box = ctk.CTkFrame(self.qr_container, width=136, height=152, corner_radius=6, fg_color=("#f0f0f0", "#3a3a3a"))
        box.pack(side=tk.LEFT)
        box.pack_propagate(False)
        ctk.CTkLabel(box, text="启动服务后\n显示二维码", text_color=self.TEXT_SECONDARY, font=ctk.CTkFont(family="Segoe UI", size=11)).place(relx=0.5, rely=0.5, anchor="center")

    def _show_qr_captive_placeholder(self):
        """服务运行中，但所有展示地址都因认证网络 / 设备隔离被隐藏时的说明占位符。"""
        self._reset_qr_container()
        box = ctk.CTkFrame(self.qr_container, width=210, height=152, corner_radius=6,
                           fg_color=("#fff8e1", "#33291a"))
        box.pack(side=tk.LEFT)
        box.pack_propagate(False)
        ctk.CTkLabel(
            box,
            text="当前网络需认证\n设备间无法互通\n请开启热点或切换网络",
            text_color=("#8a6d00", "#f0c36d"),
            font=ctk.CTkFont(family="Segoe UI", size=11),
            justify="center").place(relx=0.5, rely=0.5, anchor="center")
    
    def _show_qr_codes(self, urls: list[str]):
        self._reset_qr_container()
        hotspot_ip = getattr(self, "_display_hotspot_ip", "")
        for url in urls:
            addr = url.split("//")[-1]
            ip = addr.split(":")[0]
            suffix = "（热点）" if hotspot_ip and ip == hotspot_ip else ""
            box = ctk.CTkFrame(self.qr_container, width=136, height=152, corner_radius=6, fg_color=("#f0f0f0", "#3a3a3a"))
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
            addr_lbl = ctk.CTkLabel(
                box,
                text=f"{addr}{suffix}",
                font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
                text_color=self.TEXT_PRIMARY, cursor="hand2", wraplength=128,
            )
            addr_lbl.pack(pady=(4, 0))
            addr_lbl.bind("<Button-1>", lambda e, u=url: self.copy_url(u))
            self._bind_tooltip(addr_lbl, "点击复制到剪贴板")
        logger.append(f"二维码已生成（共 {len(urls)} 个）", "SUCCESS")

    def _check_net_access_async(self):
        """后台检测网络类别，避免 PowerShell 调用阻塞界面。"""
        if getattr(self, "_net_check_busy", False):
            return
        now = time.monotonic()
        if now - getattr(self, "_net_check_ts", 0.0) < 3.0:
            return
        self._net_check_ts = now
        self._net_check_busy = True
        threading.Thread(target=self._check_net_access_thread, daemon=True).start()

    def _check_net_access_thread(self):
        ips = [u.split("//")[-1].split(":")[0] for u in (self.urls or [])]
        try:
            result = check_lan_access(ips)
        except Exception:
            result = {"checked": False, "firewall_public": False, "public": []}
        self.root.after(0, lambda: self._on_net_access_result(result))

    def _on_net_access_result(self, result: dict):
        self._net_check_busy = False
        public = result.get("public") or []
        self._net_fix_indexes = [int(a["index"]) for a in public if a.get("index")]
        if not public or not result.get("firewall_public"):
            self._hide_net_warning()
            return
        aliases = "、".join(sorted({str(a.get("alias") or a.get("ip")) for a in public}))
        logger.append(f"网络「{aliases}」为公用网络，防火墙可能拦截手机访问", "WARN")
        self._show_net_warning(
            f"检测到「{aliases}」处于公用网络，Windows 防火墙默认拦截入站连接，"
            f"手机端会表现为连接超时。点击「一键修复」将该网络设为专用并放行本程序。")

    def _check_captive_async(self):
        """后台检测各展示地址是否处于需认证 / 设备隔离的网络，命中则隐藏该地址。"""
        if not app_state.config.hide_captive_network:
            self._captive_hidden_ips.clear()
            return
        if getattr(self, "_captive_probe_busy", False):
            return
        now = time.monotonic()
        if now - getattr(self, "_captive_probe_ts", 0.0) < 4.0:
            return
        ips = [u.split("//")[-1].split(":")[0] for u in (self.urls or [])]
        if not ips:
            return
        hotspot_ip = getattr(self, "_display_hotspot_ip", "")
        to_probe: list[str] = []
        for ip in ips:
            if hotspot_ip and ip == hotspot_ip:
                continue
            cached = self._captive_cache.get(ip)
            if cached and now - cached[0] < _CAPTIVE_CACHE_TTL:
                continue
            to_probe.append(ip)
        if not to_probe:
            return
        self._captive_probe_ts = now
        self._captive_probe_busy = True
        threading.Thread(target=self._check_captive_thread, args=(to_probe,), daemon=True).start()

    def _check_captive_thread(self, ips: list[str]):
        results: dict[str, str] = {}
        for ip in ips:
            try:
                results[ip] = probe_captive_portal(ip)
            except Exception:
                results[ip] = "unknown"
        self.root.after(0, lambda: self._on_captive_result(results))

    def _on_captive_result(self, results: dict[str, str]):
        self._captive_probe_busy = False
        now = time.monotonic()
        changed = False
        for ip, verdict in results.items():
            self._captive_cache[ip] = (now, verdict)
            if verdict == "portal":
                if ip not in self._captive_hidden_ips:
                    self._captive_hidden_ips.add(ip)
                    changed = True
                    logger.append(f"地址 {ip} 所在网络需要认证或设备无法互通，已隐藏", "WARN")
            else:
                if ip in self._captive_hidden_ips:
                    self._captive_hidden_ips.discard(ip)
                    changed = True
                    logger.append(f"地址 {ip} 网络已可互通，恢复展示", "INFO")
        if changed and getattr(self, "server_running", False):
            self._refresh_url_display()

    def _on_hide_captive_toggle(self):
        app_state.config.hide_captive_network = self.hide_captive_var.get()
        self._captive_cache.clear()
        self._captive_hidden_ips.clear()
        self._captive_probe_ts = 0.0
        if getattr(self, "server_running", False):
            self._refresh_url_display()

    def _on_save_text_toggle(self):
        app_state.config.save_text_as_file = self.save_text_var.get()

    def _on_chat_received(self, text: str):
        preview = text if len(text) <= 40 else text[:40] + "…"
        try:
            self._tray.notify(f"收到纸条: {preview}", f"{APP_NAME} - 新纸条")
        except Exception:
            pass
        self._refresh_chat_ui()

    def _show_net_warning(self, text: str):
        if getattr(self, "_net_warn_dismissed", False):
            return
        self._net_warn_label.configure(text=text)
        try:
            packed = bool(self._net_warn_card.pack_info())
        except Exception:
            packed = False
        if not packed:
            self._net_warn_card.pack(fill=tk.X, pady=(0, 8), before=self._url_card)

    def _hide_net_warning(self):
        try:
            self._net_warn_card.pack_forget()
        except Exception:
            pass

    def _dismiss_net_warning(self):
        self._net_warn_dismissed = True
        self._hide_net_warning()

    def _fix_net_access(self):
        indexes = list(getattr(self, "_net_fix_indexes", []))
        if not indexes or getattr(self, "_net_fix_busy", False):
            return
        self._net_fix_busy = True
        self._net_fix_btn.configure(state="disabled", text="修复中...")
        threading.Thread(target=self._fix_net_access_thread, args=(indexes,), daemon=True).start()

    def _fix_net_access_thread(self, indexes):
        try:
            ok, detail = fix_lan_access(indexes)
        except Exception as e:
            ok, detail = False, f"修复时出错：{e}"
        self.root.after(0, lambda: self._on_net_fix_done(ok, detail))

    def _on_net_fix_done(self, ok: bool, detail: str):
        self._net_fix_busy = False
        self._net_fix_btn.configure(state="normal", text="一键修复")
        if ok:
            logger.append(f"网络访问修复完成：{detail}", "SUCCESS")
            messagebox.showinfo("修复完成", detail or "网络已设为专用，手机应可正常访问")
            self._net_check_ts = 0.0
            self._check_net_access_async()
        else:
            logger.append(f"网络访问修复失败：{detail}", "ERROR")
            messagebox.showwarning("修复失败", detail or "请手动在 Windows 设置中将该网络改为「专用」")
    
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

    def _on_hide_main_window_toggle(self):
        app_state.config.hide_main_window_on_start = self.hide_main_window_var.get()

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
            if self.root.state() == "iconic" and not getattr(self, '_tray_transitioning', False):
                self._tray_transitioning = True
                self.root.after(0, self._minimize_to_tray)
        except Exception:
            pass

    def _minimize_to_tray(self):
        try:
            self._ui_visible = False
            self.root.withdraw()
            self._tray.update_menu()
            self._tray.update_tooltip()
            self._tray.show_notification()
        except Exception:
            pass
        finally:
            self.root.after(500, lambda: setattr(self, '_tray_transitioning', False))

    def _hide_to_tray(self):
        try:
            self._ui_visible = False
            self.root.withdraw()
            self._tray.update_menu()
            self._tray.update_tooltip()
        except Exception:
            pass

    def _force_quit_from_tray(self):
        self._net_watch_stop = True
        self._signal_server_stop()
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

    def _start_network_watch(self):
        """启动网卡状态监听线程，用于同步系统侧手动开关热点等变化。"""
        if self._net_watch_started:
            return
        self._net_watch_started = True
        self._net_watch_stop = False
        threading.Thread(target=self._network_watch_loop, daemon=True).start()

    def _network_watch_loop(self):
        while not self._net_watch_stop:
            try:
                if not (getattr(self, "server_running", False) or self._ui_visible):
                    time.sleep(_NET_WATCH_INTERVAL)
                    continue
                entries = _scan_win_adapters(ttl=0.0)
                sig = tuple(sorted(entries))
                if self._net_watch_sig is None:
                    self._net_watch_sig = sig
                elif sig != self._net_watch_sig:
                    prev = self._net_watch_sig
                    self._net_watch_sig = sig
                    prev_hotspot = any(kind == "hotspot" for _, kind in prev)
                    cur_hotspot = any(kind == "hotspot" for _, kind in entries)
                    self.root.after(0, lambda: self._on_network_changed(prev_hotspot, cur_hotspot))
            except Exception:
                pass
            time.sleep(_NET_WATCH_INTERVAL)

    def _on_network_changed(self, prev_hotspot: bool, cur_hotspot: bool):
        """主线程处理网络变化：热点被系统/外部开关后同步开关与展示状态。"""
        if getattr(self, "_hotspot_busy", False):
            return
        if cur_hotspot and app_state.config.hotspot_enabled:
            self._set_hotspot_status(f"已开启", "#27ae60")
        elif prev_hotspot and not cur_hotspot:
            if app_state.config.hotspot_enabled:
                self.hotspot_started_by_us = False
                self.hotspot_enabled_var.set(False)
                app_state.config.hotspot_enabled = False
                self._on_hotspot_stopped_ui()
                logger.append("检测到热点已被系统关闭，开关已同步关闭", "INFO")
            else:
                logger.append("检测到热点已关闭，已刷新地址列表", "INFO")
        self._captive_cache.clear()
        self._captive_hidden_ips.clear()
        self._captive_probe_ts = 0.0
        self._refresh_main_hotspot_display()
        self._refresh_url_display()
        self._net_warn_dismissed = False
        self._net_check_ts = 0.0
        self._check_net_access_async()

    def _check_update_async(self):
        threading.Thread(target=self._check_update_thread, args=(True,), daemon=True).start()
    
    def _fetch_releases(self):
        """拉取发布列表，返回 (发布列表, 错误信息)。
        优先使用列表接口，这样可以按版本号挑选最新发布，而不依赖 tag 命名是否规范。"""
        headers = {"User-Agent": f"{APP_ID}/{APP_VERSION}", "Accept": "application/json"}
        try:
            resp = requests.get(
                GITEE_RELEASES_API,
                params={"per_page": 30, "direction": "desc"},
                headers=headers,
                timeout=15,
            )
            if resp.status_code == 404:
                return None, "仓库暂无发布版本"
            resp.raise_for_status()
            data = resp.json()
            if isinstance(data, list):
                return data, ""
            if isinstance(data, dict):
                return [data], ""
            return [], "发布信息格式异常"
        except requests.exceptions.ConnectionError:
            return None, "无法连接到 Gitee，请检查网络连接"
        except requests.exceptions.Timeout:
            return None, "请求超时，请稍后重试"
        except Exception:
            pass

        try:
            resp = requests.get(GITEE_RELEASE_API, headers=headers, timeout=15)
            if resp.status_code == 404:
                return None, "仓库暂无发布版本"
            resp.raise_for_status()
            data = resp.json()
            return ([data] if isinstance(data, dict) else data), ""
        except requests.exceptions.ConnectionError:
            return None, "无法连接到 Gitee，请检查网络连接"
        except requests.exceptions.Timeout:
            return None, "请求超时，请稍后重试"
        except Exception as e:
            return None, f"获取发布信息失败：{e}"

    def _pick_release(self, releases):
        """从发布列表中挑选版本号最高的一条发布（忽略预发布）。"""
        best = None
        best_ver = None
        for rel in releases:
            if not isinstance(rel, dict) or rel.get("prerelease"):
                continue
            asset, _ = self._find_update_asset(rel)
            ver = self._extract_release_version(rel, asset)
            if ver is None:
                continue
            if best is None or _is_version_newer(ver, best_ver):
                best, best_ver = rel, ver
        if best is not None:
            return best
        return releases[0] if releases else None
    
    def _fetch_latest_commit_messages(self, count=3):
        try:
            resp = requests.get(GITEE_COMMITS_API, params={"per_page": count}, timeout=15)
            if resp.status_code == 404:
                return ""
            resp.raise_for_status()
            commits = resp.json()
            if not commits:
                return ""
            lines = []
            for c in commits:
                commit_info = c.get("commit", {})
                msg = (commit_info.get("message") or "").strip()
                if not msg:
                    continue
                first_line = msg.split("\n")[0].strip()
                author = commit_info.get("author", {}).get("date", "")[:10]
                if author:
                    lines.append(f"  · {first_line}  ({author})")
                else:
                    lines.append(f"  · {first_line}")
            return "\n".join(lines)
        except Exception:
            return ""
    
    def _find_update_asset(self, data):
        """在发布资源中寻找可下载的安装包。
        Gitee 的发布可能附带源码归档链接（形如 /archive/...），这类资源不是安装包，必须排除。"""
        assets = [a for a in data.get("assets", []) if isinstance(a, dict)]
        real_assets = [
            a for a in assets
            if "/archive/" not in (a.get("browser_download_url") or "")
        ]
        exe_assets = [a for a in real_assets if (a.get("name") or "").lower().endswith(".exe")]
        if exe_assets:
            best = max(exe_assets, key=lambda a: _parse_version(a.get("name", "")) or (-1, ()))
            return best, "exe"
        for asset in real_assets:
            asset_name = (asset.get("name") or "").lower()
            if asset_name.endswith(".zip"):
                return asset, "zip"
        return None, None

    def _extract_release_version(self, data, asset):
        """按优先级从 tag、发布标题、资源文件名中提取版本号。
        tag 规范时（如 v1.2.3）可直接比较；tag 为 latest 等非版本值时回退到资源文件名。"""
        candidates = [
            data.get("tag_name", ""),
            data.get("name", ""),
        ]
        if asset:
            candidates.append(asset.get("name", ""))
        for text in candidates:
            ver = _parse_version(text)
            if ver is not None:
                return ver
        return None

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
    
    def _fetch_manifest(self):
        """读取仓库根目录的 update.json 清单，返回 (清单, 错误信息)。
        清单由发布脚本自动生成，内含版本号、下载地址、大小与 SHA256，可绕开 Releases 接口限流。"""
        headers = {"User-Agent": f"{APP_ID}/{APP_VERSION}", "Accept": "application/json"}
        try:
            resp = requests.get(
                UPDATE_MANIFEST_URL,
                params={"t": int(time.time())},
                headers=headers,
                timeout=10,
            )
            if resp.status_code == 404:
                return None, "清单不存在"
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict):
                return None, "清单格式异常"
            if not data.get("version") or not data.get("url"):
                return None, "清单缺少必要字段"
            return data, ""
        except requests.exceptions.ConnectionError:
            return None, "无法连接到 Gitee"
        except requests.exceptions.Timeout:
            return None, "请求超时"
        except Exception as e:
            return None, f"读取清单失败：{e}"

    def _resolve_update(self):
        """解析可用的更新目标：优先 update.json 清单，不可用时回退到 Releases 接口。
        返回 (发布数据, 资源, 资源类型, 错误信息)。"""
        manifest, manifest_error = self._fetch_manifest()
        if manifest:
            version = _parse_version(manifest.get("version"))
            url = (manifest.get("url") or "").strip()
            if version is not None and url:
                file_name = (manifest.get("file") or "").strip()
                if not file_name:
                    file_name = os.path.basename(urllib.parse.urlparse(url).path) or "update.exe"
                asset = {
                    "name": file_name,
                    "browser_download_url": url,
                    "size": manifest.get("size") or 0,
                    "sha256": (manifest.get("sha256") or "").strip().lower(),
                }
                asset_type = "exe" if file_name.lower().endswith(".exe") else "zip"
                data = {
                    "tag_name": manifest.get("tag") or f"v{_format_version(version)}",
                    "name": manifest.get("title") or f"v{_format_version(version)}",
                    "body": manifest.get("notes") or "",
                    "created_at": manifest.get("published_at") or "",
                    "assets": [asset],
                }
                return data, asset, asset_type, ""

        releases, error = self._fetch_releases()
        if releases is None:
            return None, None, None, error or manifest_error or "获取版本信息失败"
        data = self._pick_release(releases)
        if not data:
            return None, None, None, "仓库暂无可用发布版本"
        asset, asset_type = self._find_update_asset(data)
        if asset is None:
            return None, None, None, "该版本未提供可下载的安装包"
        return data, asset, asset_type, ""

    def _check_update_thread(self, manual=False):
        try:
            data, exe_asset, asset_type, error = self._resolve_update()
            if data is None:
                if manual:
                    self.root.after(0, lambda: messagebox.showinfo("检查更新", error or "获取版本信息失败，请检查网络连接"))
                return

            self._mark_update_checked()

            remote_version = self._extract_release_version(data, exe_asset)
            local_version = self.current_version
            local_ver_str = _format_version(local_version)
            remote_ver_str = _format_version(remote_version)

            if _is_version_newer(remote_version, local_version):
                self.update_available = True
                self.latest_release_data = data
                if manual:
                    commit_messages = self._fetch_latest_commit_messages(3)
                    self.root.after(0, lambda: self._prompt_update(data, exe_asset, asset_type, local_ver_str, remote_ver_str, commit_messages))
                else:
                    self.root.after(0, lambda: self._tray.notify(
                        f"发现新版本 {remote_ver_str}，可在设置页检查更新",
                        f"{APP_NAME} - 版本更新"
                    ))
            elif manual:
                self.root.after(0, lambda: messagebox.showinfo(
                    "检查更新",
                    f"当前已是最新版本！\n\n当前版本: {local_ver_str}\n最新版本: {remote_ver_str}"
                ))
        except requests.exceptions.ConnectionError:
            if manual:
                self.root.after(0, lambda: messagebox.showwarning("检查更新", "无法连接到服务器，请检查网络连接"))
        except requests.exceptions.Timeout:
            if manual:
                self.root.after(0, lambda: messagebox.showwarning("检查更新", "请求超时，请稍后重试"))
        except Exception as e:
            if manual:
                self.root.after(0, lambda: messagebox.showerror("检查更新失败", f"检查更新时出错:\n{e}"))
    
    def _prompt_update(self, data, exe_asset, asset_type, local_ver_str, remote_ver_str, commit_messages=""):
        body = commit_messages.strip() or data.get("body", "").strip()
        created_at = data.get("created_at", "")[:10]
        exe_filename = exe_asset.get("name", "")
        message = "发现新版本！\n\n"
        message += f"当前版本: {local_ver_str}\n"
        message += f"最新版本: {remote_ver_str}\n"
        message += "\n"
        if body:
            clean_body = body.replace("\r\n", "\n").replace("\r", "\n")
            if len(clean_body) > 500:
                clean_body = clean_body[:500] + "..."
            if commit_messages.strip():
                message += "最近提交记录:\n"
            message += f"{clean_body}\n\n"
        message += "是否立即下载更新？"
        result = messagebox.askyesno("发现新版本", message, icon="info")
        if result:
            self._do_update(exe_asset, asset_type)
    
    def _do_update(self, exe_asset, asset_type="exe"):
        try:
            download_url = exe_asset.get("browser_download_url", "")
            file_name = exe_asset.get("name", f"{APP_ID}.exe")
            if not download_url:
                messagebox.showerror("下载失败", "获取下载链接失败")
                return
            remote_version = _parse_version(file_name)
            remote_label = _format_version(remote_version) if remote_version else file_name
            expected_sha256 = (exe_asset.get("sha256") or "").strip().lower()
            try:
                expected_size = int(exe_asset.get("size") or 0)
            except (TypeError, ValueError):
                expected_size = 0
            self._download_and_replace(download_url, file_name, remote_label, asset_type,
                                       expected_sha256, expected_size)
        except Exception as e:
            messagebox.showerror("更新失败", f"更新过程中出错:\n{e}")
    
    def _download_and_replace(self, download_url, file_name, remote_label, asset_type="exe", expected_sha256="", expected_size=0):
        current_exe = self._get_current_executable_path()
        exe_dir = os.path.dirname(os.path.abspath(current_exe)) if current_exe else None
        can_auto_replace = bool(exe_dir) and self._dir_writable(exe_dir)
        target_dir = exe_dir if can_auto_replace else tempfile.mkdtemp(prefix="czt_update_")
        if can_auto_replace:
            self._cleanup_stale_update_files(target_dir)
        if asset_type == "zip":
            download_path = os.path.join(target_dir, "__update_new__.zip")
        else:
            download_path = os.path.join(target_dir, "__update_new__" + os.path.basename(file_name or "update.exe"))
        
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

                if asset_type == "exe":
                    with open(download_path, "rb") as f:
                        magic = f.read(2)
                    if magic != b"MZ":
                        raise IOError("下载的文件不是有效的 Windows 程序，可能下载链接已失效")

                if expected_size > 0:
                    actual_size = os.path.getsize(download_path)
                    if actual_size != expected_size:
                        try:
                            os.remove(download_path)
                        except Exception:
                            pass
                        raise IOError(
                            "文件大小与清单不一致，下载可能不完整或清单已过期\n"
                            f"期望: {expected_size} 字节\n实际: {actual_size} 字节"
                        )

                if expected_sha256:
                    self.root.after(0, lambda: status_label.configure(text="正在校验文件..."))
                    actual_sha256 = self._sha256_of_file(download_path)
                    if actual_sha256 != expected_sha256:
                        try:
                            os.remove(download_path)
                        except Exception:
                            pass
                        raise IOError(
                            "文件校验失败，下载内容可能被篡改或未完整下载\n"
                            f"期望: {expected_sha256}\n实际: {actual_sha256}"
                        )

                final_exe_path = download_path
                if asset_type == "zip" and current_exe:
                    self.root.after(0, lambda: status_label.configure(text="正在解压..."))
                    extracted = self._extract_exe_from_zip(download_path, target_dir)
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
                if current_exe and can_auto_replace:
                    self.root.after(0, lambda: self._schedule_replace(current_exe, final_exe_path))
                else:
                    msg = "下载完成，但无法自动替换程序文件。\n\n"
                    msg += f"新版本已保存到:\n{final_exe_path}\n\n"
                    if current_exe:
                        msg += f"程序当前位于:\n{current_exe}\n\n"
                        msg += "该目录没有写入权限，请手动用新文件替换旧程序后重新启动。"
                    else:
                        msg += "当前为脚本运行模式，请手动将新版本文件替换到程序目录。"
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
        resp = None

        try:
            resp = requests.get(url, stream=True, timeout=30)
            resp.raise_for_status()
            total_size = int(resp.headers.get("content-length", 0) or 0)
            accept_ranges = (resp.headers.get("accept-ranges") or "").lower() == "bytes"

            if os.path.exists(dest_path) and total_size > 0:
                try:
                    existing_size = os.path.getsize(dest_path)
                except OSError:
                    existing_size = 0
                if existing_size == total_size:
                    self.root.after(0, lambda: progress_bar.set(1.0))
                    self.root.after(0, lambda: status_label.configure(text="下载完成!"))
                    return
                if existing_size > total_size:
                    try:
                        os.remove(dest_path)
                    except OSError:
                        pass

            if accept_ranges and os.path.exists(dest_path):
                try:
                    downloaded = os.path.getsize(dest_path)
                except OSError:
                    downloaded = 0
                if 0 < downloaded < total_size:
                    resp.close()
                    resp = requests.get(url, stream=True, timeout=30,
                                        headers={"Range": f"bytes={downloaded}-"})
                    resp.raise_for_status()
                    if resp.status_code == 206:
                        mode = "ab"
                    else:
                        downloaded = 0
                        mode = "wb"
                else:
                    downloaded = 0
                    mode = "wb"
            else:
                downloaded = 0
                mode = "wb"

            self.root.after(0, lambda: status_label.configure(
                text=f"下载中... {self._format_size(downloaded)}/{self._format_size(total_size)}"
            ))

            chunk_size = 65536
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

            if total_size > 0 and downloaded < total_size:
                raise IOError(f"下载不完整（{self._format_size(downloaded)}/{self._format_size(total_size)}）")

            self.root.after(0, lambda: progress_bar.set(1.0))
            self.root.after(0, lambda: status_label.configure(text="下载完成!"))
        finally:
            if resp is not None:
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
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.Popen(
                f'"{bat_path}"',
                shell=True,
                cwd=os.path.dirname(bat_path),
                env=self._clean_pyi_env(),
                creationflags=creationflags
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
                    f"请手动将以下文件复制到程序目录:\n{new_exe}\n\n"
                    f"程序目录:\n{os.path.dirname(os.path.abspath(current_exe))}"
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
    def _sha256_of_file(path):
        digest = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _cleanup_stale_update_files(dir_path):
        """清理上一次更新中断后遗留的临时文件，避免程序目录堆积垃圾文件。"""
        try:
            for name in os.listdir(dir_path):
                if name.startswith("__update_new__") or name.startswith("__update_old__"):
                    try:
                        os.remove(os.path.join(dir_path, name))
                    except OSError:
                        pass
        except Exception:
            pass

    @staticmethod
    def _dir_writable(dir_path):
        try:
            probe = os.path.join(dir_path, "__update_probe__.tmp")
            with open(probe, "w", encoding="utf-8") as f:
                f.write("probe")
            os.remove(probe)
            return True
        except Exception:
            return False
    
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
    
    def _create_replace_script(self, current_exe, new_exe):
        current_pid = os.getpid()
        dir_path = os.path.dirname(os.path.abspath(current_exe))
        old_name = os.path.basename(current_exe)
        temp_old_name = "__update_old__" + old_name
        bat_path = os.path.join(tempfile.gettempdir(), f"__update_script__{APP_ID}.bat")
        script_lines = [
            '@echo off',
            'chcp 65001 >nul',
            'setlocal',
            f'set "PID={current_pid}"',
            f'set "DIR={dir_path}"',
            f'set "OLD={old_name}"',
            f'set "TEMPOLD={temp_old_name}"',
            f'set "NEW={new_exe}"',
            'cd /d "%DIR%" || exit /b 1',
            ':wait_pid',
            'tasklist /fi "pid eq %PID%" 2>nul | find "%PID%" >nul',
            'if not errorlevel 1 (',
            '    ping -n 2 127.0.0.1 >nul',
            '    goto wait_pid',
            ')',
            'ping -n 2 127.0.0.1 >nul',
            'if exist "%TEMPOLD%" del /f /q "%TEMPOLD%" >nul 2>&1',
            'ren "%OLD%" "%TEMPOLD%"',
            'if errorlevel 1 exit /b 1',
            'move /y "%NEW%" "%OLD%" >nul',
            'if errorlevel 1 (',
            '    ren "%TEMPOLD%" "%OLD%" >nul 2>&1',
            '    exit /b 1',
            ')',
            'del /f /q "%TEMPOLD%" >nul 2>&1',
            'start "" "%OLD%"',
            'del /f /q "%~f0" >nul 2>&1',
            'exit /b 0',
        ]
        with open(bat_path, "w", encoding="utf-8") as f:
            f.write("\r\n".join(script_lines))
        return bat_path
    
    def on_close(self):
        if app_state.config.minimize_to_tray_on_close and self._tray and self._tray._running:
            self._hide_to_tray()
            return

        self._net_watch_stop = True
        if self.server_running:
            if messagebox.askokcancel("确认", "服务正在运行，确定要退出吗？"):
                self._signal_server_stop()
                self._tray.stop()
                self.root.destroy()
        else:
            self._tray.stop()
            self.root.destroy()


app = _make_upload_middleware(app)


_SINGLE_INSTANCE_MUTEX = "Local\\ChuanZhiTiao_SingleInstance"
_ERROR_ALREADY_EXISTS = 183


def _acquire_single_instance():
    """Windows 命名互斥体，确保只运行一个实例。返回 (是否首个实例, 互斥体句柄)。"""
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.SetLastError(0)
        handle = kernel32.CreateMutexW(None, False, _SINGLE_INSTANCE_MUTEX)
        if not handle:
            return True, None
        return (kernel32.GetLastError() != _ERROR_ALREADY_EXISTS), handle
    except Exception:
        return True, None


def _activate_existing_window() -> bool:
    """枚举顶层窗口，把已运行实例的主窗口拉到前台；找不到返回 False。"""
    try:
        user32 = ctypes.windll.user32
        found: list[int] = []
        wnd_enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _on_window(hwnd, _lparam):
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                if buf.value.startswith(APP_NAME):
                    found.append(hwnd)
                    return False
            return True

        user32.EnumWindows(wnd_enum_proc(_on_window), 0)
        if not found:
            return False
        hwnd = found[0]
        user32.ShowWindow(hwnd, 9)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def main():
    """主函数"""
    parser = argparse.ArgumentParser(description='传纸条 · 局域网快传')
    parser.add_argument('--dir', type=str, help='文件工作目录')
    parser.add_argument('--port', type=int, help='服务端口')
    args = parser.parse_args()

    is_first, _mutex_handle = _acquire_single_instance()
    if not is_first:
        if not _activate_existing_window():
            messagebox.showinfo(
                APP_NAME,
                f"{APP_NAME} 已在运行中。\n"
                "如果主窗口已最小化到系统托盘，请点击托盘图标打开。"
            )
        return
    
    if args.dir:
        app_state.config.save_directory = args.dir
    
    if args.port:
        app_state.config.fixed_port_enabled = True
        app_state.config.fixed_port = args.port
    
    ui = ServerUI()
    ui.root.mainloop()


if __name__ == "__main__":
    main()