import os
import sys
import re
import random
import string
import shutil
import socket
import sqlite3
import tempfile
import zipfile
import asyncio
import time
import json
import io
import hashlib
import mimetypes
import argparse
import queue
import threading
import subprocess
import webbrowser
from pathlib import Path
import urllib.parse
from urllib.parse import quote
from datetime import datetime
from contextlib import asynccontextmanager

import tkinter as tk
from tkinter import messagebox
from tkinter import font as tkfont
import customtkinter as ctk

import requests
import uvicorn
from fastapi import FastAPI, UploadFile, File, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
import aiofiles
import qrcode
from PIL import Image, ImageGrab, ImageOps

import pystray
import winreg
import ctypes

CHAT_POLL_INTERVAL_DEFAULT = 2
CHAT_POLL_INTERVAL_MIN = 1
CHAT_POLL_INTERVAL_MAX = 30

CACHE_LIMIT_MAX_BYTES = 100 * 1024 ** 3
CACHE_LIMIT_VALUE_MAX = 102400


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


def _app_base_dir() -> Path:
    """程序所在目录：打包后取 exe 同级，开发时取源码同级。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).parent


def _user_data_dir() -> Path:
    """程序目录不可写时的回退位置。不能用 _MEIPASS：那是打包后的临时解包目录，退出即消失。"""
    local = os.environ.get("LOCALAPPDATA")
    return Path(local) / APP_NAME if local else Path.home() / APP_NAME


def _probe_writable(dir_path: Path) -> bool:
    """真的写一次再删。只判断 mkdir 不够：目录已存在但只读时它照样返回成功。"""
    try:
        dir_path.mkdir(parents=True, exist_ok=True)
        probe = dir_path / ".write_test"
        probe.write_text("test", encoding="utf-8")
        probe.unlink()
        return True
    except Exception:
        return False


_DATA_DIR: Path | None = None


def _config_dir() -> Path:
    """运行时数据统一落在程序同级的 data/（打包后是 exe 同级，开发时是仓库根）。
    data/ 建不出来（装在 Program Files 这类不可写位置）就回退到用户目录；
    结果必须缓存，否则每次调用都会试写一次盘。
    CZT_CONFIG_DIR 只给 tools/capture_previews.py / smoke_test.py 用：直接指定落点，
    不再套一层 data/，截图与测试才不会碰仓库里的真实数据。"""
    global _DATA_DIR
    override = os.environ.get("CZT_CONFIG_DIR")
    if override:
        return Path(override)
    if _DATA_DIR is None:
        primary = _app_base_dir() / "data"
        _DATA_DIR = primary if _probe_writable(primary) else _user_data_dir() / "data"
    return _DATA_DIR


_LEGACY_LAYOUT_FILES = (
    "config.json", "devices.json", "chat_history.json", "chat_history.imported.json",
    "chat.db", "chat.db-wal", "chat.db-shm", "host_avatar.png",
)


def _remove_empty_dir(path: Path):
    """只删空目录。非空或文件被占用时保留，避免误删用户仍在使用的内容。"""
    try:
        path.rmdir()
    except OSError:
        pass


def _migrate_legacy_layout(base=None, data=None):
    """把散落在程序同级的旧运行时数据搬进 data/，只执行一次。

    work/ 里的文件必须物理搬走：_migrate_save_directory 只改配置指向、不搬文件，
    光改路径会让历史文件在软件里「消失」而磁盘上还在。config.json 最后搬，
    中途中断时它还没过去，下次启动会重试整个迁移。新位置已有 config.json
    就视为迁移完成，避免把用户后来产生的新数据覆盖回旧文件。"""
    if base is None and data is None and os.environ.get("CZT_CONFIG_DIR"):
        return
    base = Path(base) if base is not None else _app_base_dir()
    data = Path(data) if data is not None else _config_dir()
    try:
        if data.resolve() == base.resolve():
            return
    except OSError:
        return
    legacy_work = base / "work"
    # 迁移早已完成（data/config.json 已存在）时也要走到这里：旧 work/ 若已空，
    # 不删就会一直留在 exe / 仓库旁边，用户会以为那是软件该有的目录。
    _remove_empty_dir(legacy_work)
    if (data / "config.json").exists():
        return
    legacy_files = [base / name for name in _LEGACY_LAYOUT_FILES]
    legacy_avatars = sorted(base.glob("device_avatar_*.png"))
    if not any(p.exists() for p in legacy_files) and not legacy_avatars \
            and not legacy_work.is_dir():
        return

    avatars_dir = data / "avatars"
    try:
        avatars_dir.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        logger.append(f"创建 {avatars_dir} 失败，暂不迁移: {e}", "ERROR")
        return

    moved = 0
    if legacy_work.is_dir():
        target = data / "work"
        try:
            target.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            logger.append(f"创建 {target} 失败，暂不迁移: {e}", "ERROR")
            return
        for p in legacy_work.iterdir():
            if not p.is_file():
                continue
            try:
                shutil.move(str(p), str(target / p.name))
                moved += 1
            except Exception as e:
                logger.append(f"迁移缓存文件 {p.name} 失败: {e}", "WARN")
        _remove_empty_dir(legacy_work)

    for p in legacy_avatars:
        try:
            shutil.move(str(p), str(avatars_dir / p.name))
            moved += 1
        except Exception as e:
            logger.append(f"迁移头像 {p.name} 失败: {e}", "WARN")

    for p in legacy_files:
        if not p.exists():
            continue
        dest = (avatars_dir if p.name == "host_avatar.png" else data) / p.name
        if dest.exists():
            continue
        try:
            shutil.move(str(p), str(dest))
            moved += 1
        except Exception as e:
            logger.append(f"迁移 {p.name} 失败: {e}", "WARN")

    logger.append(f"运行时数据已迁移到 {data}（{moved} 个文件）", "INFO")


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
    """线程安全的日志管理器。

    日志分两条通道：界面（Textbox，2000 行上限）与文件（data/logs/app.log，按大小滚动）。
    文件那条是事后查证的唯一凭据，必须全量写；界面那条可以靠筛选器降噪。
    """

    MAX_LOG_LINES = 2000
    FILE_MAX_BYTES = 1024 * 1024
    FILE_KEEP = 3

    def __init__(self):
        self.root = None
        self.log_text = None
        self.status_label = None
        self.log_lines = []
        self._paused = False
        self._filter_level = "ALL"
        self._filter_keyword = ""
        self._file_lock = threading.Lock()
        self._file = None
        self._file_bytes = 0
        self._file_broken = False
        self._banner_written = False
        self._file_path = _config_dir() / "logs" / "app.log"

    @property
    def log_file_path(self):
        return self._file_path

    def set_ui(self, root, log_text, status_label):
        self.root = root
        self.log_text = log_text
        self.status_label = status_label

    def append(self, message, level="INFO", ui=True):
        """ui=False 只进文件不进界面，留给「接收中」这类高频且已被进度条覆盖的日志。"""
        timestamp = time.strftime("%H:%M:%S")
        self._write_file(timestamp, level, message)

        def _do():
            self.log_lines.append((timestamp, level, message))
            if len(self.log_lines) > self.MAX_LOG_LINES * 2:
                self.log_lines = self.log_lines[-self.MAX_LOG_LINES:]
            if ui and self._should_display(level, message) and not self._paused:
                self._insert_line(timestamp, level, message)
            if self.status_label and ui:
                self.status_label.configure(text=message[:60])

        if self.root is None:
            return

        if threading.current_thread() is threading.main_thread():
            _do()
        else:
            try:
                self.root.after(0, _do)
            except Exception:
                # 退出过程中 root 已销毁，后台线程（缓存清理、网络重查）还在打日志。
                pass

    def _open_log_file(self):
        path = self._file_path
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._rotate_if_needed(path)
            self._file = open(path, "a", encoding="utf-8", buffering=1)
            try:
                self._file_bytes = path.stat().st_size
            except OSError:
                self._file_bytes = 0
            if not self._banner_written:
                # 每次启动都留一行分隔，但绝不清空上一轮：要查的往往正是上次崩溃的现场。
                self._file.write(f"\n==== 启动 v{APP_VERSION} "
                                 f"{time.strftime('%Y-%m-%d %H:%M:%S')} ====\n")
                self._banner_written = True
        except Exception:
            # 日志写不了不能拖垮主程序：标记后本次运行不再尝试。
            self._file_broken = True
            self._file = None

    def _rotate_if_needed(self, path: Path):
        try:
            if not path.exists() or path.stat().st_size < self.FILE_MAX_BYTES:
                return
        except OSError:
            return
        try:
            oldest = path.with_name(f"{path.name}.{self.FILE_KEEP - 1}")
            if oldest.exists():
                oldest.unlink()
            for i in range(self.FILE_KEEP - 2, 0, -1):
                src = path.with_name(f"{path.name}.{i}")
                if src.exists():
                    os.replace(src, path.with_name(f"{path.name}.{i + 1}"))
            os.replace(path, path.with_name(f"{path.name}.1"))
        except OSError:
            pass

    def _write_file(self, timestamp, level, message):
        if self._file_broken:
            return
        with self._file_lock:
            if self._file is None:
                self._open_log_file()
                if self._file is None:
                    return
            try:
                line = (f"[{time.strftime('%Y-%m-%d')} {timestamp}] "
                        f"[{level}] {message}\n")
                self._file.write(line)
                self._file_bytes += len(line.encode("utf-8"))
                if self._file_bytes >= self.FILE_MAX_BYTES:
                    try:
                        self._file.close()
                    finally:
                        self._file = None
            except Exception:
                self._file_broken = True
                try:
                    self._file.close()
                except Exception:
                    pass
                self._file = None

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
        # 用户点「清空」就是不想留，文件一起清掉；否则点开目录还看到一堆旧行会很困惑。
        with self._file_lock:
            try:
                if self._file is not None:
                    self._file.close()
            except Exception:
                pass
            self._file = None
            try:
                self._file_path.write_text("", encoding="utf-8")
                self._file_bytes = 0
            except OSError:
                pass

    def export(self, filepath):
        from datetime import datetime
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(f"# {APP_FULL_NAME} - 日志导出\n")
            f.write(f"# 导出时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write(f"# 共 {len(self.log_lines)} 条记录\n\n")
            for timestamp, level, message in self.log_lines:
                f.write(f"[{timestamp}] [{level}] {message}\n")

logger = Logger()


def _atomic_write_json(path, data, indent=None):
    """整体覆盖 JSON 一律先写临时文件再 os.replace。
    直接 open('w') 覆盖时，写到一半断电/崩溃会留下半截文件，下次加载解析失败，
    调用方只能回退成默认配置或空聊天记录，等于把用户数据写没了。"""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=indent)
        os.replace(tmp, path)
        return True
    except Exception as e:
        logger.append(f"保存 {path.name} 失败: {e}", "ERROR")
        _discard_temp_file(tmp)
        return False


def _discard_temp_file(path):
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


def _backup_corrupt_file(path):
    """加载失败时把原文件改名留档：不备份的话，下一次保存就会把它覆盖成默认值，
    用户连「文件曾经存在但坏了」都看不出来。"""
    path = Path(path)
    backup = path.with_name(path.stem + ".corrupt" + path.suffix)
    try:
        os.replace(path, backup)
        logger.append(f"{path.name} 解析失败，已备份为 {backup.name}", "WARN")
    except Exception as e:
        logger.append(f"备份损坏文件 {path.name} 失败: {e}", "WARN")


# ============================================================
# 配置管理 - 简化版，不再使用加密
# ============================================================

class ConfigManager:

    def __init__(self, config_file: str = None):
        if config_file is None:
            self.config_file = _config_dir() / "config.json"
        else:
            self.config_file = Path(config_file)
        self._migrated = False
        self.config = self._load_config()
        if self._migrated:
            self.save()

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
                _backup_corrupt_file(self.config_file)
        self._migrate_save_directory(config)
        self._migrate_cache_limit(config)
        self._migrate_legacy_keys(config)
        self._migrate_host_avatar_path(config)
        return config

    def _migrate_save_directory(self, config: dict):
        """旧版允许自定义工作目录，新版固定为 data/work。只改配置指向，不搬文件：
        旧值可能是 E:\\图片 这类通用目录，动它的内容才是事故（旧布局的 work/
        由 _migrate_legacy_layout 在配置加载前物理搬走）。
        用户目录回退值要放行，否则每次启动都会「迁移 → 不可写 → 回退」来回写盘。"""
        default_dir = str(_config_dir() / "work")
        allowed = (default_dir, str(_user_data_dir() / "data" / "work"))
        current = config.get("save_directory") or ""
        try:
            same = os.path.normcase(os.path.abspath(current)) in {
                os.path.normcase(os.path.abspath(p)) for p in allowed
            }
        except Exception:
            same = False
        if same:
            config["save_directory"] = current
            return
        logger.append(f"工作目录由 {current} 迁移为固定缓存目录 {default_dir}", "WARN")
        config["save_directory"] = default_dir
        self._migrated = True

    def _migrate_cache_limit(self, config: dict):
        """旧版有「保留时长 + 容量上限 + 自动清理开关」三件套，新版只留容量上限。
        关闭自动清理的旧配置直接折算成 0（不清理），保持用户原本的意图。
        判据是旧键是否存在，不能看 cache_limit_value —— 默认配置里已经预置了它。"""
        if not any(k in config for k in ("cache_max_mb", "cache_clean_enabled", "cache_clean_hours")):
            return
        try:
            max_mb = int(config.get("cache_max_mb", 2048))
        except (TypeError, ValueError):
            max_mb = 2048
        enabled = bool(config.get("cache_clean_enabled", True))
        config["cache_limit_value"] = max(0, max_mb) if enabled else 0
        config["cache_limit_unit"] = "MB"
        for legacy in ("cache_clean_enabled", "cache_clean_hours", "cache_max_mb"):
            config.pop(legacy, None)
        self._migrated = True

    def _migrate_legacy_keys(self, config: dict):
        """已移除的功能键：单文件上限并入缓存上限，纸条不再另存 .txt。
        旧键留着只会让 config.json 越来越脏，下次写盘时一并抹掉。"""
        for legacy in ("max_file_size_mb", "save_text_as_file"):
            if config.pop(legacy, None) is not None:
                self._migrated = True

    def _migrate_host_avatar_path(self, config: dict):
        """host_avatar 存的是绝对路径。旧布局把图片放在程序同级，迁进 data/avatars
        后旧路径失效，不重写配置的话设置页头像会突然变空。"""
        value = (config.get("host_avatar") or "").strip()
        if not value:
            return
        try:
            if Path(value).is_file():
                return
        except Exception:
            return
        target = Path(self.config_file).parent / "avatars" / "host_avatar.png"
        if target.is_file():
            config["host_avatar"] = str(target)
            self._migrated = True

    def _default_config(self) -> dict:
        return {
            "save_directory": str(_config_dir() / "work"),
            "fixed_port_enabled": True,
            "fixed_port": 8000,
            "auto_update_enabled": True,
            "auto_download_update": False,
            "update_last_check": "",
            "view_mode": "large",
            "hotspot_enabled": False,
            "hotspot_ssid": "",
            "hotspot_password": "",
            "minimize_to_tray_on_close": True,
            "auto_start_windows": False,
            "hide_main_window_on_start": False,
            "ui_font_family": "Segoe UI",
            "ui_font_size": 12,
            "hide_captive_network": True,
            "cache_limit_value": 2,
            "cache_limit_unit": "GB",
            "chat_poll_interval_sec": CHAT_POLL_INTERVAL_DEFAULT,
            "host_display_name": "",
            "host_avatar": "",
            "host_avatar_preset": "",
            "host_avatar_bg": "",
            "last_send_dir": "",
            "last_save_dir": "",
        }

    _VALID_VIEW_MODES = ("large", "medium", "small", "details")
    
    def save(self):
        _atomic_write_json(self.config_file, self.config, indent=2)
    
    @property
    def save_directory(self) -> str:
        return self.config.get("save_directory", str(_config_dir() / "work"))
    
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
    def auto_download_update(self) -> bool:
        return self.config.get("auto_download_update", False)

    @auto_download_update.setter
    def auto_download_update(self, value: bool):
        self.config["auto_download_update"] = value
        self.save()
    
    @property
    def update_last_check(self) -> str:
        return self.config.get("update_last_check", "")
    
    @update_last_check.setter
    def update_last_check(self, value: str):
        self.config["update_last_check"] = value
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
    def cache_limit_unit(self) -> str:
        unit = str(self.config.get("cache_limit_unit", "GB")).upper()
        return unit if unit in ("MB", "GB") else "GB"

    @cache_limit_unit.setter
    def cache_limit_unit(self, value: str):
        unit = str(value).upper()
        if unit not in ("MB", "GB"):
            return
        self.config["cache_limit_unit"] = unit
        self.save()

    @property
    def cache_limit_value(self) -> int:
        try:
            value = int(self.config.get("cache_limit_value", 2))
        except (TypeError, ValueError):
            value = 2
        return max(0, min(CACHE_LIMIT_VALUE_MAX, value))

    @cache_limit_value.setter
    def cache_limit_value(self, value: int):
        try:
            value = int(value)
        except (TypeError, ValueError):
            return
        if 0 <= value <= CACHE_LIMIT_VALUE_MAX:
            self.config["cache_limit_value"] = value
            self.save()

    @property
    def cache_limit_bytes(self) -> int:
        """缓存容量上限（字节），0 表示不自动清理。按 100GB 封顶，避免填出天文数字。"""
        unit_bytes = 1024 ** 2 if self.cache_limit_unit == "MB" else 1024 ** 3
        return min(self.cache_limit_value * unit_bytes, CACHE_LIMIT_MAX_BYTES)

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
    def host_display_name(self) -> str:
        return (self.config.get("host_display_name") or "").strip()

    @host_display_name.setter
    def host_display_name(self, value: str):
        self.config["host_display_name"] = (value or "").strip()
        self.save()

    @property
    def host_avatar(self) -> str:
        return (self.config.get("host_avatar") or "").strip()

    @host_avatar.setter
    def host_avatar(self, value: str):
        self.config["host_avatar"] = (value or "").strip()
        self.save()

    @property
    def host_avatar_preset(self) -> str:
        """选定的默认动物文件名。非法值直接当空，避免手工改配置后渲染出空白头像。"""
        value = (self.config.get("host_avatar_preset") or "").strip()
        return value if value in _DEFAULT_AVATAR_FILES else ""

    @host_avatar_preset.setter
    def host_avatar_preset(self, value: str):
        self.config["host_avatar_preset"] = (value or "").strip()
        self.save()

    @property
    def host_avatar_bg(self) -> str:
        """默认动物头像的底色。只作用于默认头像，自定义图片不合成底色。"""
        value = (self.config.get("host_avatar_bg") or "").strip()
        return value if value in _CHAT_AVATAR_COLORS else ""

    @host_avatar_bg.setter
    def host_avatar_bg(self, value: str):
        self.config["host_avatar_bg"] = (value or "").strip()
        self.save()

    def host_avatar_path(self) -> Path | None:
        p = self.host_avatar
        if not p:
            return None
        try:
            path = Path(p)
            return path if path.is_file() else None
        except Exception:
            return None

    @property
    def host_avatar_preset(self) -> str:
        name = (self.config.get("host_avatar_preset") or "").strip()
        return name if name in _DEFAULT_AVATAR_FILES else ""

    @host_avatar_preset.setter
    def host_avatar_preset(self, value: str):
        name = (value or "").strip()
        self.config["host_avatar_preset"] = name if name in _DEFAULT_AVATAR_FILES else ""
        self.save()

    @property
    def host_avatar_bg(self) -> str:
        color = (self.config.get("host_avatar_bg") or "").strip().upper()
        return color if color in _CHAT_AVATAR_COLORS else ""

    @host_avatar_bg.setter
    def host_avatar_bg(self, value: str):
        color = (value or "").strip().upper()
        self.config["host_avatar_bg"] = color if color in _CHAT_AVATAR_COLORS else ""
        self.save()

    def reset_host_avatar_style(self):
        """自定义图、默认动物、底色一起清掉，回到按名字哈希的默认头像。
        三个 setter 各写一次 config.json 没必要，这里合成一次落盘。"""
        self.config["host_avatar"] = ""
        self.config["host_avatar_preset"] = ""
        self.config["host_avatar_bg"] = ""
        self.save()

    def _remember_dir(self, key: str) -> str:
        """记住上次用过的目录，供文件对话框 initialdir 使用。目录已不存在（如拔掉的 U 盘）
        就返回空串，让调用方回退到默认目录，避免对话框弹在无效路径上。"""
        value = (self.config.get(key) or "").strip()
        if not value:
            return ""
        try:
            return value if os.path.isdir(value) else ""
        except Exception:
            return ""

    def _set_remember_dir(self, key: str, value: str):
        """值没变就不写盘：每次发送都重写 config.json 是没必要的磁盘抖动。"""
        value = (value or "").strip()
        if not value or value == self.config.get(key):
            return
        self.config[key] = value
        self.save()

    @property
    def last_send_dir(self) -> str:
        return self._remember_dir("last_send_dir")

    @last_send_dir.setter
    def last_send_dir(self, value: str):
        self._set_remember_dir("last_send_dir", value)

    @property
    def last_save_dir(self) -> str:
        return self._remember_dir("last_save_dir")

    @last_save_dir.setter
    def last_save_dir(self, value: str):
        self._set_remember_dir("last_save_dir", value)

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
# 设备资料（网页端昵称 + 头像）
# ============================================================

_DEVICE_NAME_MAX = 20
_DEVICE_AVATAR_MAX_BYTES = 2 * 1024 * 1024
_DEVICE_AVATAR_SIZE = 256


class DeviceStore:
    """网页端设备资料，按请求来源 IP 固化到 devices.json。

    身份只能用 IP：聊天与上传本来就记录了 request.client.host，而 MAC 得靠 arp -a
    反查，设备离线或经热点中继时查不到，为了「IP 变了资料还在」这点收益不值得。
    头像单独存 PNG、JSON 只记昵称与是否存在，改昵称时不必重写图片数据。"""

    def __init__(self, config_dir):
        self._dir = Path(config_dir)
        self._path = self._dir / "devices.json"
        self._avatars_dir = self._dir / "avatars"
        self._lock = threading.Lock()
        self._devices: dict = {}
        self._load()

    def _load(self):
        try:
            if self._path.exists():
                with open(self._path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    for ip, info in data.items():
                        if not isinstance(info, dict):
                            continue
                        name = str(info.get("name") or "").strip()[:_DEVICE_NAME_MAX]
                        has_avatar = bool(info.get("avatar"))
                        preset = str(info.get("preset") or "").strip()
                        bg = str(info.get("bg") or "").strip()
                        if name or has_avatar or preset or bg:
                            self._devices[str(ip)] = {
                                "name": name, "avatar": has_avatar,
                                "preset": preset, "bg": bg}
        except Exception as e:
            logger.append(f"设备资料加载失败: {e}", "WARN")
            _backup_corrupt_file(self._path)

    def _save(self):
        _atomic_write_json(self._path, self._devices, indent=2)

    def _avatar_file(self, ip: str) -> Path:
        """IP 可能是 IPv6（带冒号），且会出现在 URL 里，直接用哈希当文件名最省事。
        头像数量无界，统一收进 data/avatars/，不在 data/ 根上散落。"""
        digest = hashlib.sha1((ip or "").encode("utf-8")).hexdigest()[:16]
        return self._avatars_dir / ("device_avatar_%s.png" % digest)

    def name(self, ip: str) -> str:
        info = self._devices.get(ip or "")
        return info["name"] if info else ""

    def _prune(self, ip: str):
        info = self._devices.get(ip)
        if info and not (info["name"] or info["avatar"]
                         or info.get("preset") or info.get("bg")):
            self._devices.pop(ip, None)

    def set_name(self, ip: str, name: str) -> str:
        name = (name or "").strip()[:_DEVICE_NAME_MAX]
        if not ip:
            return name
        with self._lock:
            info = self._devices.get(ip) or {"name": "", "avatar": False,
                                             "preset": "", "bg": ""}
            info["name"] = name
            self._devices[ip] = info
            self._prune(ip)
            self._save()
        return name

    def style(self, ip: str):
        """返回 (preset, bg)；空串表示跟随 IP 哈希默认，与主机端配置语义一致。"""
        info = self._devices.get(ip or "") or {}
        return (_valid_avatar_preset(info.get("preset")),
                _valid_avatar_bg(info.get("bg")))

    def set_style(self, ip: str, preset, bg):
        """选默认动物/底色会顶掉自定义图片，与桌面端「点选动物即替换图片」一致。"""
        preset = _valid_avatar_preset(preset)
        bg = _valid_avatar_bg(bg)
        if not ip:
            return preset, bg
        self.clear_avatar(ip)
        with self._lock:
            info = self._devices.get(ip) or {"name": "", "avatar": False,
                                             "preset": "", "bg": ""}
            info["preset"] = preset
            info["bg"] = bg
            self._devices[ip] = info
            self._prune(ip)
            self._save()
        return preset, bg

    def avatar_path(self, ip: str):
        p = self._avatar_file(ip)
        return p if p.is_file() else None

    def set_avatar(self, ip: str, data: bytes):
        """PIL 归一化到 256×256：手机原图动辄几 MB，直接落盘会撑爆配置目录。"""
        im = _decode_image(io.BytesIO(data), (_DEVICE_AVATAR_SIZE, _DEVICE_AVATAR_SIZE),
                           mode="RGBA", crop=True)
        target = self._avatar_file(ip)
        tmp = target.with_name(target.name + ".tmp")
        self._avatars_dir.mkdir(parents=True, exist_ok=True)
        im.save(tmp, "PNG")
        os.replace(tmp, target)
        with self._lock:
            info = self._devices.get(ip) or {"name": "", "avatar": False,
                                             "preset": "", "bg": ""}
            info["avatar"] = True
            self._devices[ip] = info
            self._save()
        return target

    def clear_avatar(self, ip: str):
        p = self._avatar_file(ip)
        try:
            p.unlink()
        except FileNotFoundError:
            pass
        except OSError as e:
            logger.append(f"删除设备头像失败: {e}", "WARN")
        with self._lock:
            info = self._devices.get(ip)
            if info is not None:
                info["avatar"] = False
                self._prune(ip)
                self._save()

    def entries(self) -> dict:
        """IP → {name, avatar, avatar_url, default_avatar, default_avatar_bg, preset, bg}。
        顺带自愈：头像文件被手工删掉时清掉标记。"""
        result = {}
        with self._lock:
            snapshot = {ip: dict(info) for ip, info in self._devices.items()}
        for ip, info in snapshot.items():
            path = self.avatar_path(ip) if info["avatar"] else None
            if info["avatar"] and path is None:
                with self._lock:
                    if ip in self._devices:
                        self._devices[ip]["avatar"] = False
                        self._prune(ip)
                        self._save()
                info["avatar"] = False
            url = ""
            if path is not None:
                try:
                    url = "/api/device_avatar/%s?v=%d" % (
                        quote(ip, safe=""), int(os.stat(path).st_mtime))
                except OSError:
                    url = "/api/device_avatar/%s" % quote(ip, safe="")
            preset = _valid_avatar_preset(info.get("preset"))
            bg = _valid_avatar_bg(info.get("bg"))
            result[ip] = {"name": info["name"], "avatar": bool(url), "avatar_url": url,
                          "default_avatar": "/static/avatars/"
                                            + (preset or _default_avatar_file(ip)),
                          "default_avatar_bg": bg or _avatar_color(ip),
                          "preset": preset, "bg": bg}
        return result


# ============================================================
# 全局状态管理
# ============================================================

_CHAT_SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    direction    TEXT NOT NULL DEFAULT 'in',
    text         TEXT NOT NULL DEFAULT '',
    time         TEXT NOT NULL DEFAULT '',
    sender       TEXT NOT NULL DEFAULT '',
    file_name    TEXT,
    file_size    INTEGER NOT NULL DEFAULT 0,
    file_deleted INTEGER NOT NULL DEFAULT 0,
    file_batch   TEXT,
    file_error   TEXT,
    file_src     TEXT
);
CREATE INDEX IF NOT EXISTS idx_messages_file ON messages(file_name);
"""


def _chat_row_to_message(row) -> dict:
    entry = {"id": row[0], "direction": row[1], "text": row[2],
             "time": row[3], "sender": row[4]}
    if row[5]:
        file_info = {"name": row[5], "size": int(row[6] or 0)}
        if row[7]:
            file_info["deleted"] = True
        if row[8]:
            file_info["batch"] = row[8]
        if row[9]:
            file_info["error"] = row[9]
        if row[10]:
            file_info["src"] = row[10]
        entry["file"] = file_info
    return entry


def _chat_file_columns(file) -> tuple:
    """把消息里的 file 子字典拆成列：单列存储才能按文件名批量打失效标记，
    不必把整条消息读出来再改 JSON。"""
    if not isinstance(file, dict) or not file.get("name"):
        return (None, 0, 0, None, None, None)
    return (
        str(file["name"]),
        int(file.get("size") or 0),
        1 if file.get("deleted") else 0,
        str(file.get("batch") or "") or None,
        str(file.get("error") or "") or None,
        str(file.get("src") or "") or None,
    )


class ChatStore:
    """聊天与文件传输记录，落在与程序同级的 chat.db。

    chat_history.json 以前每发一条消息都要把整份历史重新序列化并整体覆盖，
    条数一多就是几百毫秒卡顿；现在一条消息对应一行 INSERT，文件失效只 UPDATE
    对应行。sqlite3 是标准库，不引入 ORM / 第三方驱动。

    库文件打不开（损坏 / 目录只读）时降级为内存模式：聊天在本次运行内可用，
    只是不落盘，不能因为一个坏库就让整个程序起不来。"""

    def __init__(self, config_dir):
        self._dir = Path(config_dir)
        self._path = self._dir / "chat.db"
        self._lock = threading.RLock()
        self._conn = None
        self._open()

    @property
    def path(self) -> Path:
        return self._path

    def _connect(self):
        conn = sqlite3.connect(str(self._path), check_same_thread=False, timeout=10.0)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.executescript(_CHAT_SCHEMA)
            conn.commit()
        except Exception:
            # 必须先关掉这个半成品连接：异常 traceback 会一直引用它，Windows 上文件
            # 被占用就改不了名，损坏库备份会失败
            conn.close()
            raise
        return conn

    def _open(self):
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            self._conn = self._connect()
        except sqlite3.DatabaseError as e:
            self._close_conn()
            # 「打不开」多半是目录只读 / 权限不足，文件本身没坏，改名备份反而弄丢原库
            if "unable to open" in str(e).lower():
                logger.append(f"聊天库无法打开（目录只读或权限不足），本次聊天不落盘: {e}",
                              "ERROR")
                self._conn = None
                return
            logger.append(f"聊天库损坏，已留档并重建: {e}", "ERROR")
            try:
                if self._path.exists():
                    backup = self._path.with_name("chat.corrupt.db")
                    os.replace(self._path, backup)
                    logger.append(f"损坏的聊天库已备份为 {backup.name}", "WARN")
                # -wal/-shm 是旧库的附属文件，留着会让新库把旧日志回放进来
                for suffix in ("-wal", "-shm"):
                    side = self._path.with_name(self._path.name + suffix)
                    if side.exists():
                        side.unlink()
                self._conn = self._connect()
            except Exception as be:
                logger.append(f"重建聊天库失败，本次聊天不落盘: {be}", "ERROR")
                self._conn = None
        except Exception as e:
            logger.append(f"打开聊天库失败，本次聊天不落盘: {e}", "ERROR")
            self._conn = None

    def _close_conn(self):
        try:
            if self._conn is not None:
                self._conn.close()
        except Exception:
            pass
        self._conn = None

    def close(self):
        with self._lock:
            self._close_conn()

    def _exec(self, sql, params=()):
        with self._lock:
            if self._conn is None:
                return None
            try:
                cur = self._conn.execute(sql, params)
                self._conn.commit()
                return cur
            except sqlite3.Error as e:
                logger.append(f"聊天库操作失败: {e}", "ERROR")
                return None

    def count(self) -> int | None:
        """库不可用时返回 None：调用方据此跳过「导入旧 JSON」，避免数据只进坏库。"""
        with self._lock:
            if self._conn is None:
                return None
            try:
                return int(self._conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
            except sqlite3.Error as e:
                logger.append(f"读取聊天库失败: {e}", "ERROR")
                return None

    def count_messages(self, sender: str | None = None,
                       direction: str | None = None) -> int | None:
        """按设备/方向统计条数，供详情卡片用；库不可用时返回 None，界面显示「—」。"""
        sql = "SELECT COUNT(*) FROM messages WHERE 1=1"
        params: list = []
        if sender is not None:
            sql += " AND sender = ?"
            params.append(sender)
        if direction is not None:
            sql += " AND direction = ?"
            params.append(direction)
        with self._lock:
            if self._conn is None:
                return None
            try:
                return int(self._conn.execute(sql, tuple(params)).fetchone()[0])
            except sqlite3.Error as e:
                logger.append(f"统计聊天条数失败: {e}", "ERROR")
                return None

    def load_recent(self, limit: int) -> list[dict]:
        with self._lock:
            if self._conn is None:
                return []
            try:
                rows = self._conn.execute(
                    "SELECT id, direction, text, time, sender, file_name, file_size, "
                    "file_deleted, file_batch, file_error, file_src "
                    "FROM messages ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
            except sqlite3.Error as e:
                logger.append(f"读取聊天库失败: {e}", "ERROR")
                return []
        return [_chat_row_to_message(r) for r in reversed(rows)]

    def append(self, direction: str, text: str, time: str, sender: str, file) -> int:
        columns = _chat_file_columns(file)
        cur = self._exec(
            "INSERT INTO messages (direction, text, time, sender, file_name, file_size, "
            "file_deleted, file_batch, file_error, file_src) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (direction, text, time, sender, *columns))
        return int(cur.lastrowid) if cur is not None else 0

    def delete_before(self, min_id: int):
        self._exec("DELETE FROM messages WHERE id < ?", (int(min_id),))

    def delete_by_id(self, msg_id: int) -> bool:
        cur = self._exec("DELETE FROM messages WHERE id = ?", (int(msg_id),))
        return bool(cur is not None and cur.rowcount)

    def delete_many(self, msg_ids) -> int:
        """删整批消息。整批删除是低频操作，但一次可能几十条，按 500 一批避开
        SQLite 的单语句变量上限。"""
        ids = [int(i) for i in msg_ids]
        if not ids:
            return 0
        removed = 0
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            placeholders = ",".join("?" for _ in chunk)
            cur = self._exec(f"DELETE FROM messages WHERE id IN ({placeholders})",
                             tuple(chunk))
            if cur is not None:
                removed += max(0, cur.rowcount)
        return removed

    def delete_all(self):
        """只清 messages 表并复位自增序号：id 必须从 1 重新开始，否则网页端
        按 since_id 增量拉取时认不出「记录已清空」。"""
        with self._lock:
            if self._conn is None:
                return
            try:
                self._conn.execute("DELETE FROM messages")
                self._conn.execute("DELETE FROM sqlite_sequence WHERE name = 'messages'")
                self._conn.commit()
            except sqlite3.Error as e:
                logger.append(f"清空聊天库失败: {e}", "ERROR")

    def mark_files_deleted(self, names) -> bool:
        names = list(names)
        if not names:
            return False
        changed = False
        # SQLite 单条语句的变量上限是 999，缓存清理一次可能删几十个，按 500 一批
        for start in range(0, len(names), 500):
            chunk = names[start:start + 500]
            placeholders = ",".join("?" for _ in chunk)
            cur = self._exec(
                f"UPDATE messages SET file_deleted = 1 "
                f"WHERE file_name IN ({placeholders}) AND file_deleted = 0", tuple(chunk))
            if cur is not None and cur.rowcount > 0:
                changed = True
        return changed

    def replace_file(self, msg_id: int, file) -> bool:
        columns = _chat_file_columns(file)
        cur = self._exec(
            "UPDATE messages SET file_name = ?, file_size = ?, file_deleted = ?, "
            "file_batch = ?, file_error = ?, file_src = ? WHERE id = ?",
            (*columns, int(msg_id)))
        return cur is not None and cur.rowcount > 0

    def import_messages(self, msgs: list[dict]) -> int:
        """一次性导入旧 JSON 里的消息，保持原顺序（id 由自增列重新分配）。"""
        if not msgs:
            return 0
        with self._lock:
            if self._conn is None:
                return 0
            try:
                self._conn.executemany(
                    "INSERT INTO messages (direction, text, time, sender, file_name, file_size, "
                    "file_deleted, file_batch, file_error, file_src) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [(m.get("direction") or "in", m.get("text") or "",
                      m.get("time") or "", m.get("sender") or "",
                      *_chat_file_columns(m.get("file"))) for m in msgs])
                self._conn.commit()
                return len(msgs)
            except sqlite3.Error as e:
                logger.append(f"导入旧聊天记录失败: {e}", "ERROR")
                return 0


class AppState:

    CHAT_LIMIT = 500
    # 条数上限之外再给文本总量设一道闸：500 条 × 32 KB 最坏能到 16MB。库是逐行写入，
    # 单条插入本身不慢，但整片聊天区的渲染与轮询返回体积仍随文本量线性增长。
    CHAT_TEXT_BUDGET_CHARS = 4 * 1024 * 1024
    # 网页端按轮询间隔反复访问，超过这个窗口没有任何请求就当它已经不在了。
    ONLINE_WINDOW_SECONDS = 120
    # 活跃记录比在线窗口留得久：详情卡片要显示「x 分钟前活跃」，2 分钟外就删会永远显示离线。
    PRESENCE_RETENTION_SECONDS = 86400

    def __init__(self):
        self.config = ConfigManager()
        self.devices = DeviceStore(Path(self.config.config_file).parent)
        self.chat_store = ChatStore(Path(self.config.config_file).parent)
        self.server = None
        self.on_shutdown_request = None
        self.on_chat_received = None
        self.on_device_profile_changed = None
        self._chat_lock = threading.Lock()
        self._presence_lock = threading.Lock()
        self._device_seen: dict[str, float] = {}
        self.chat_messages: list[dict] = []
        self.chat_revision = 0
        self.chat_state_revision = 0
        self.chat_poll_tick = 0
        self._next_chat_id = 1
        self.cache_drive_warning = False
        self._load_chat()
        self._ensure_save_directory()
        self._heal_chat_file_refs()

    @property
    def save_directory(self) -> str:
        """动态获取工作目录，确保始终使用最新配置"""
        return self.config.save_directory

    @save_directory.setter
    def save_directory(self, value: str):
        """设置工作目录时同步更新配置"""
        self.config.save_directory = value

    def mark_device_seen(self, ip: str):
        """只记录内存里的最近访问时间，不落盘、不鉴权：本实例只服务自己网段。"""
        if not ip:
            return
        with self._presence_lock:
            self._device_seen[ip] = time.time()

    def device_last_seen(self, ip: str) -> float:
        """最近一次请求的时间戳，0 表示本次运行没见过它。保留期比在线窗口长，
        详情卡片才能区分「在线」和「刚离线不久」。"""
        with self._presence_lock:
            return float(self._device_seen.get((ip or "").strip(), 0.0))

    def device_online(self, ip: str, window: float | None = None) -> bool:
        cutoff = time.time() - (window or self.ONLINE_WINDOW_SECONDS)
        return self.device_last_seen(ip) >= cutoff

    def online_device_count(self, window: float | None = None) -> int:
        cutoff = time.time() - (window or self.ONLINE_WINDOW_SECONDS)
        keep_cutoff = time.time() - self.PRESENCE_RETENTION_SECONDS
        with self._presence_lock:
            # 只清理很久没出现的 IP：2 分钟窗口外就删掉，详情卡片会永远显示离线。
            for ip in [k for k, ts in self._device_seen.items() if ts < keep_cutoff]:
                self._device_seen.pop(ip, None)
            return sum(1 for ts in self._device_seen.values() if ts >= cutoff)

    @property
    def max_file_size_bytes(self) -> int:
        """单文件上限直接取缓存上限：传进来的文件注定要被容量清理删掉，不如在写入前拒绝。
        缓存上限为 0（不清理）时按 100GB 兜底，只防误传写满磁盘。"""
        return self.config.cache_limit_bytes or CACHE_LIMIT_MAX_BYTES

    def _chat_file(self) -> Path:
        """旧版聊天记录的位置，只在首次迁移时读一次。"""
        return Path(self.config.config_file).parent / "chat_history.json"

    def _load_chat(self):
        if self.chat_store.count() == 0:
            self._import_legacy_chat_json()
        self.chat_messages = self.chat_store.load_recent(self.CHAT_LIMIT)
        self._next_chat_id = (self.chat_messages[-1]["id"] if self.chat_messages else 0) + 1

    def _import_legacy_chat_json(self):
        """旧版 chat_history.json 一次性导入 chat.db。导入成功就把 JSON 改名留档，
        失败则按损坏文件备份——两条路都不删原数据，回滚只需把留档改回原名。"""
        p = self._chat_file()
        if not p.exists():
            return
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, list):
                raise ValueError("根节点不是数组")
            msgs = []
            for m in data:
                if not isinstance(m, dict):
                    continue
                if "text" not in m and not isinstance(m.get("file"), dict):
                    continue
                entry = {
                    "direction": m.get("direction", "in"),
                    "text": m.get("text", ""),
                    "time": m.get("time", ""),
                    "sender": str(m.get("sender") or ""),
                }
                file_info = m.get("file")
                if isinstance(file_info, dict) and file_info.get("name"):
                    entry["file"] = {
                        "name": str(file_info["name"]),
                        "size": int(file_info.get("size") or 0),
                    }
                    if file_info.get("deleted"):
                        entry["file"]["deleted"] = True
                    if file_info.get("batch"):
                        entry["file"]["batch"] = str(file_info["batch"])
                    if file_info.get("error"):
                        entry["file"]["error"] = str(file_info["error"])
                    if file_info.get("src"):
                        entry["file"]["src"] = str(file_info["src"])
                msgs.append(entry)
        except Exception as e:
            logger.append(f"旧聊天记录解析失败: {e}", "ERROR")
            _backup_corrupt_file(p)
            return
        imported = self.chat_store.import_messages(msgs)
        if not imported and msgs:
            logger.append("旧聊天记录导入失败，保留 JSON 未改名", "ERROR")
            return
        recent = self.chat_store.load_recent(self.CHAT_LIMIT)
        if recent and (self.chat_store.count() or 0) > len(recent):
            self.chat_store.delete_before(recent[0]["id"])
        try:
            target = p.with_name("chat_history.imported.json")
            os.replace(p, target)
            logger.append(f"聊天记录已迁移到 chat.db（{imported} 条），"
                          f"旧文件留档为 {target.name}", "INFO")
        except Exception as e:
            logger.append(f"旧聊天记录改名留档失败: {e}", "WARN")

    def _heal_chat_file_refs(self):
        """按工作目录现状补齐 deleted 标记。文件被手工删掉、或清理后没走删除接口时，
        聊天里的下载入口会指向不存在的文件，这里一次性纠正，避免用户点了才报错。"""
        save_dir = self.save_directory
        if not os.path.isdir(save_dir):
            return
        try:
            names = set(os.listdir(save_dir))
        except OSError:
            return
        stale = set()
        for m in list(self.chat_messages):
            f = m.get("file")
            if (isinstance(f, dict) and f.get("name") and not f.get("deleted")
                    and not f.get("error") and f["name"] not in names):
                stale.add(f["name"])
        if stale:
            self.mark_file_deleted(stale)

    def chat_snapshot(self) -> list[dict]:
        """返回消息的浅层副本（含 file 子字典）。路由拿到列表后是在锁外做 JSON
        编码的，若此时清理线程正给 file 加 deleted 键，编码器会撞上
        「dictionary changed size during iteration」直接 500。"""
        with self._chat_lock:
            out = []
            for m in self.chat_messages:
                item = dict(m)
                f = m.get("file")
                if isinstance(f, dict):
                    item["file"] = dict(f)
                out.append(item)
            return out

    def _append_chat(self, direction: str, text: str, file: dict | None = None,
                     sender: str = "", time: str = "") -> dict:
        """调用方必须已持有 _chat_lock：这里要同时改内存列表和库里的行。"""
        # 兜底截断：网页端已在入口按 _TEXT_MAX_CHARS 拒绝，桌面端直接粘贴的超长文本
        # 走这里，不能让 MB 级文本进库后每次轮询都整段回传。
        if text and len(text) > _TEXT_MAX_CHARS:
            logger.append(f"消息过长（{len(text)} 字符），已截断到 {_TEXT_MAX_CHARS}", "WARN")
            text = text[:_TEXT_MAX_CHARS]
        entry = {
            "direction": direction,
            "text": text,
            # time 由调用方传入时沿用：发送中的占位卡片和落库后的消息必须同属一个
            # 时间点，否则首批落库会多插一条时间分隔条，触发整片聊天区重排。
            "time": time or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "sender": sender,
        }
        if file:
            entry["file"] = file
        new_id = self.chat_store.append(direction, entry["text"], entry["time"],
                                       sender, entry.get("file"))
        # 库写不进去（只读目录 / 坏库）时退回内存自增 id，本次运行内聊天仍可用
        entry["id"] = new_id or self._next_chat_id
        self._next_chat_id = max(self._next_chat_id, entry["id"] + 1)
        self.chat_messages.append(entry)
        dropped = 0
        if len(self.chat_messages) > self.CHAT_LIMIT:
            dropped += len(self.chat_messages) - self.CHAT_LIMIT
            del self.chat_messages[:dropped]
        total_chars = sum(len(m.get("text") or "") for m in self.chat_messages)
        while total_chars > self.CHAT_TEXT_BUDGET_CHARS and self.chat_messages:
            head = self.chat_messages.pop(0)
            total_chars -= len(head.get("text") or "")
            dropped += 1
        if dropped:
            # 静默截断会让用户以为记录丢了却找不到原因，至少留一条日志。
            logger.append(
                f"聊天记录超出上限，已丢弃最早的 {dropped} 条", "WARN")
            if self.chat_messages:
                self.chat_store.delete_before(self.chat_messages[0]["id"])
        self.chat_revision += 1
        return entry

    def record_incoming_chat(self, text: str, file: dict | None = None,
                             sender: str = "", notify: bool = True) -> dict:
        """设备 → 主机：记入聊天并通知桌面端刷新/托盘提示（存文件由调用方处理）。
        notify=False 用于上传失败这类不需要亮未读角标的记录。"""
        with self._chat_lock:
            entry = self._append_chat("in", text, file, sender=sender)
        if notify and self.on_chat_received is not None:
            try:
                self.on_chat_received(entry)
            except Exception as e:
                logger.append(f"纸条回调异常: {e}", "WARN")
        return entry

    def replace_chat_file(self, msg_id: int, file: dict) -> bool:
        """重试成功后原地改写失败消息，避免同一次发送留下两条记录。"""
        with self._chat_lock:
            for m in self.chat_messages:
                if m.get("id") == msg_id and isinstance(m.get("file"), dict):
                    m["file"] = file
                    self.chat_store.replace_file(msg_id, file)
                    self.chat_revision += 1
                    self.chat_state_revision += 1
                    return True
        return False

    def send_outgoing_chat(self, text: str, file: dict | None = None,
                           time: str = "") -> dict:
        """主机 → 设备：主机发出的消息，供网页端拉取显示。"""
        with self._chat_lock:
            return self._append_chat("out", text, file, time=time)

    def file_batches(self) -> dict:
        """文件名 → 批次号，供 /api/files 与打包下载按批筛选。
        同名文件取最新一条记录：文件删掉后重传会拿到新名字，正常不会出现同名两条。"""
        mapping = {}
        with self._chat_lock:
            for m in reversed(self.chat_messages):
                f = m.get("file")
                if not isinstance(f, dict) or not f.get("name") or f["name"] in mapping:
                    continue
                mapping[f["name"]] = f.get("batch") or ""
        return mapping

    def delete_chat_message(self, msg_id: int) -> bool:
        """按 id 删掉一条聊天记录，只动记录不动工作目录里的文件。
        删中间的消息不改变 max_id，网页端靠 state_revision 变化做一次全量重拉，
        否则增量轮询永远看不到「某条消失了」。"""
        mid = int(msg_id or 0)
        if mid <= 0:
            return False
        with self._chat_lock:
            removed = False
            for i, m in enumerate(self.chat_messages):
                if m.get("id") == mid:
                    del self.chat_messages[i]
                    removed = True
                    break
            removed = self.chat_store.delete_by_id(mid) or removed
            if removed:
                self.chat_revision += 1
                self.chat_state_revision += 1
            return removed

    def delete_chat_messages(self, msg_ids) -> int:
        """整批删除（批次卡片右键）。内存里只留最近 CHAT_LIMIT 条，更早的记录只
        在库里，所以必须两边都删、并且按库里实际删掉的行数回报。"""
        ids = {int(i) for i in msg_ids if int(i or 0) > 0}
        if not ids:
            return 0
        with self._chat_lock:
            before = len(self.chat_messages)
            self.chat_messages[:] = [m for m in self.chat_messages
                                     if m.get("id") not in ids]
            removed_mem = before - len(self.chat_messages)
            removed_db = self.chat_store.delete_many(ids)
            if removed_mem or removed_db:
                self.chat_revision += 1
                self.chat_state_revision += 1
            return max(removed_mem, removed_db)

    def mark_file_deleted(self, names) -> bool:
        """文件被删除后给引用它的聊天消息打标，避免聊天框继续给出已失效的下载入口。
        批量传入名字时只落盘一次，缓存清理会一次删掉几十个文件。"""
        if isinstance(names, str):
            names = [names]
        names = set(names)
        if not names:
            return False
        changed = False
        with self._chat_lock:
            for m in self.chat_messages:
                f = m.get("file")
                if (isinstance(f, dict) and f.get("name") in names
                        and not f.get("deleted") and not f.get("error")):
                    f["deleted"] = True
                    changed = True
            # 库里的行也一起改：内存只保留最近 CHAT_LIMIT 条，更早的引用靠这条 UPDATE
            if self.chat_store.mark_files_deleted(names):
                changed = True
            if changed:
                self.chat_revision += 1
                self.chat_state_revision += 1
        return changed

    def clean_cache(self):
        """只按容量上限清理：超出上限时从最旧的文件开始删，上限为 0 表示不自动清理。
        上传中的 .part 临时文件不参与，避免删掉正在写入的半成品。"""
        save_dir = self.save_directory
        if not os.path.isdir(save_dir):
            return
        limit = self.config.cache_limit_bytes
        if limit <= 0:
            return
        entries = []
        for name in os.listdir(save_dir):
            if name.startswith(".") or name.endswith(_PART_SUFFIX):
                continue
            path = os.path.join(save_dir, name)
            if not os.path.isfile(path):
                continue
            try:
                st = os.stat(path)
            except OSError:
                continue
            entries.append((st.st_mtime, st.st_size, name))
        if not entries:
            return
        total = sum(e[1] for e in entries)
        removed = []
        freed = 0
        for mtime, size, name in sorted(entries):
            if total <= limit:
                break
            try:
                os.remove(os.path.join(save_dir, name))
            except OSError:
                continue
            total -= size
            freed += size
            removed.append(name)
        if removed:
            logger.append(
                f"缓存清理：删除 {len(removed)} 个文件，释放 {_human_size(freed)}", "INFO")
            self.mark_file_deleted(removed)

    def clear_chat(self):
        """清空聊天记录（不动工作目录里的文件）。id 从头开始，网页端下次增量轮询
        会因 max_id < since_id 拿到 reset=True，自动丢弃本地缓存全量重拉。"""
        with self._chat_lock:
            self.chat_store.delete_all()
            self.chat_messages.clear()
            self._next_chat_id = 1
            self.chat_revision += 1
            self.chat_state_revision += 1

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
        except Exception as e:
            logger.append(f"工作目录 {save_dir} 不可写（{e}），改用用户目录", "WARN")
            fallback_dir = str(_user_data_dir() / "data" / "work")
            self.config.save_directory = fallback_dir
            os.makedirs(fallback_dir, exist_ok=True)
        self._check_cache_drive()

    def _check_cache_drive(self):
        """缓存目录在系统盘时只标记，不阻断启动：打包到 C: 盘是常见用法。"""
        try:
            drive = os.path.splitdrive(self.save_directory)[0].upper()
            system_drive = os.environ.get("SystemDrive", "C:").upper()
            self.cache_drive_warning = bool(drive) and drive == system_drive
        except Exception:
            self.cache_drive_warning = False

# ============================================================
# FastAPI 应用
# ============================================================

_migrate_legacy_layout()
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

def _upload_error_text(err) -> str:
    """把本地落盘异常压成卡片上能完整显示的短原因。"""
    if isinstance(err, PermissionError):
        return "无权限"
    if isinstance(err, OSError):
        if getattr(err, "errno", None) == 28 or getattr(err, "winerror", None) == 112:
            return "磁盘不足"
    return "写入失败"


def _record_failed_upload(filename: str, size: int, batch: str, sender: str,
                          error: str, replace_id: int = 0) -> int:
    """上传失败也落一条聊天记录：卡片保留失败原因，设备端可见，不亮未读角标。"""
    file_info = {"name": filename, "size": int(size or 0), "error": error}
    if batch:
        file_info["batch"] = batch
    if replace_id and app_state.replace_chat_file(replace_id, file_info):
        return replace_id
    entry = app_state.record_incoming_chat("", file_info, sender=sender, notify=False)
    return entry["id"]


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
        batch = params.get("batch", "")
        try:
            replace_id = int(params.get("replace_id", "0") or 0)
        except (TypeError, ValueError):
            replace_id = 0
        client = scope.get("client")
        sender = client[0] if client else ""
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
            chat_id = _record_failed_upload(
                _sanitize_filename(filename_raw), declared_length, batch, sender,
                "超过上限", replace_id)
            await _json_response(send, 413, {
                "detail": f"文件大小超过限制 ({_human_size(max_size)})",
                "chat_id": chat_id})
            return
        
        try:
            free_bytes = shutil.disk_usage(save_dir).free
            if free_bytes - declared_length < 100 * 1024 * 1024:
                chat_id = _record_failed_upload(
                    _sanitize_filename(filename_raw), total_size, batch, sender,
                    "磁盘不足", replace_id)
                await _json_response(send, 507, {
                    "detail": f"磁盘空间不足（剩余 {free_bytes // 1024 // 1024}MB）",
                    "chat_id": chat_id})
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
                                logger.append(f"接收中 {current_mb:.1f}MB / {total_mb:.1f}MB",
                                              "INFO", ui=False)
                            else:
                                logger.append(f"接收中 {current_mb:.1f}MB", "INFO", ui=False)
                            last_log_mb[0] = current_mb
                    
                    if not message.get("more_body", False):
                        break
            
            if aborted:
                _discard_part_file(part_path)
                logger.append(f"上传中断，已清理: {filename}", "WARN")
                _record_failed_upload(filename, received, batch, sender, "已中断", replace_id)
                return
            
            if oversized:
                _discard_part_file(part_path)
                logger.append(f"文件过大已拒绝 ({filename})", "ERROR")
                chat_id = _record_failed_upload(
                    filename, received, batch, sender, "超过上限", replace_id)
                await _json_response(send, 413, {
                    "detail": f"文件大小超过限制 ({_human_size(max_size)})",
                    "chat_id": chat_id})
                return

            filename, _ = _commit_part_file(save_dir, part_path, filename)
            logger.append(f"已保存: {filename} ({received / 1024 / 1024:.2f}MB)", "SUCCESS")
            file_info = {"name": filename, "size": received}
            if batch:
                file_info["batch"] = batch
            if not (replace_id and app_state.replace_chat_file(replace_id, file_info)):
                app_state.record_incoming_chat("", file_info, sender=sender)
            
            await _json_response(send, 200, {
                "status": "success",
                "message": "成功上传文件",
                "files": [filename],
                "size": received
            })
            
        except Exception as e:
            _discard_part_file(part_path)
            logger.append(f"写入失败: {e}", "ERROR")
            chat_id = _record_failed_upload(
                filename, received, batch, sender, _upload_error_text(e), replace_id)
            await _json_response(send, 500, {
                "detail": f"写入失败: {str(e)}",
                "chat_id": chat_id})
    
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

_PREVIEW_INLINE_BLOCKED = {
    "text/html",
    "application/xhtml+xml",
    "image/svg+xml",
    "text/xml",
    "application/xml",
    "text/javascript",
    "application/javascript",
}


def _make_security_headers_middleware(app):
    """给所有响应补 X-Content-Type-Options: nosniff。

    同网段不全是熟人（宿舍、办公室、公共 WiFi），上传的 .html/.svg 一旦被
    浏览器当可执行内容渲染，就能在同源里读聊天、下载他人文件。
    """
    async def middleware(scope, receive, send):
        if scope["type"] != "http":
            await app(scope, receive, send)
            return

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                if not any(k.lower() == b"x-content-type-options" for k, _ in headers):
                    headers.append((b"x-content-type-options", b"nosniff"))
                message = {**message, "headers": headers}
            await send(message)

        await app(scope, receive, send_wrapper)

    return middleware

def _make_presence_middleware(app):
    """记录每个来源 IP 最近一次访问时间，供桌面端显示「在线设备」。

    网页端每次轮询都会续期，所以「在线」约等于「网页开着」。只存在内存里：
    重启即清零，不写 devices.json，也不参与任何鉴权判断。
    """
    async def middleware(scope, receive, send):
        if scope["type"] == "http":
            client = scope.get("client")
            if client:
                app_state.mark_device_seen(client[0])
        await app(scope, receive, send)

    return middleware

@asynccontextmanager
async def lifespan(app: FastAPI):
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
    # Windows 的 mimetypes 库里没有 .webmanifest，不注册会被当成 octet-stream 下发，
    # 部分浏览器会因此忽略 manifest（主屏图标与全屏打开就失效了）。
    mimetypes.add_type("application/manifest+json", ".webmanifest")
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

# ============================================================
# 网页端页面（内容在 static/index.html，启动时读入内存）
# ============================================================

def _load_index_html() -> str:
    path = Path(STATIC_DIR or "") / "index.html"
    try:
        return path.read_text(encoding="utf-8")
    except OSError as e:
        logger.append(f"网页端页面加载失败（{path}）: {e}", "ERROR")
        return "<h1>无法加载网页端页面</h1><p>请确认 static/index.html 存在。</p>"

MAIN_HTML = _load_index_html()


# ============================================================
# API 路由
# ============================================================

def _host_profile_payload() -> dict:
    """主机聊天资料：名字 + 是否自定义头像 + 带 mtime 的头像 URL。
    URL 带 v= 是为了换头像后击穿浏览器缓存，否则设备端 img 会命中旧图。"""
    path = app_state.config.host_avatar_path()
    avatar_url = ""
    if path is not None:
        try:
            avatar_url = "/api/host_avatar?v=%d" % int(os.stat(path).st_mtime)
        except OSError:
            avatar_url = "/api/host_avatar"
    return {
        "name": app_state.config.host_display_name,
        "avatar": path is not None,
        "avatar_url": avatar_url,
        "default_avatar": "/static/avatars/" + _host_default_avatar_file(),
        "default_avatar_bg": _host_default_avatar_color(),
    }

def _json_for_html(obj) -> str:
    """注入 <script> 前把 < > 转义成 \\u003c \\u003e：昵称是用户输入，
    直接塞进 JSON 时出现 </script> 会把页面截断。"""
    return json.dumps(obj, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e")


def _client_ip(request: Request) -> str:
    return getattr(request.client, "host", "") or ""


def _device_profiles_payload(ip: str) -> dict:
    devices = app_state.devices.entries()
    return {
        "self_ip": ip,
        "self": devices.get(ip) or {"name": "", "avatar": False, "avatar_url": "",
                                    "default_avatar": _default_avatar_url(ip),
                                    "default_avatar_bg": _avatar_color(ip),
                                    "preset": "", "bg": ""},
        "devices": devices,
    }


def _device_info_payload(ip: str) -> dict:
    """设备详情卡片：头像/昵称/IP/在线状态/消息条数。按需拉取，不进每轮轮询。"""
    devices = app_state.devices.entries()
    info = devices.get(ip) or {
        "name": "", "avatar": False, "avatar_url": "",
        "default_avatar": _default_avatar_url(ip),
        "default_avatar_bg": _avatar_color(ip),
        "preset": "", "bg": "",
    }
    return {
        "kind": "device",
        "ip": ip,
        "name": info.get("name") or "",
        "avatar": bool(info.get("avatar")),
        "avatar_url": info.get("avatar_url") or "",
        "default_avatar": info.get("default_avatar") or "",
        "default_avatar_bg": info.get("default_avatar_bg") or "",
        "online": app_state.device_online(ip),
        "last_seen": app_state.device_last_seen(ip),
        "messages": app_state.chat_store.count_messages(sender=ip, direction="in"),
    }


def _host_info_payload() -> dict:
    base = _host_profile_payload()
    return {
        "kind": "host",
        "ip": get_local_ip(),
        "name": base.get("name") or "",
        "avatar": bool(base.get("avatar")),
        "avatar_url": base.get("avatar_url") or "",
        "default_avatar": base.get("default_avatar") or "",
        "default_avatar_bg": base.get("default_avatar_bg") or "",
        "online": True,
        "last_seen": 0.0,
        "messages": app_state.chat_store.count_messages(direction="out"),
    }


def _notify_device_profile_changed():
    cb = app_state.on_device_profile_changed
    if cb is None:
        return
    try:
        cb()
    except Exception as e:
        logger.append(f"设备资料回调异常: {e}", "WARN")


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    poll_ms = app_state.config.chat_poll_interval_sec * 1000
    html = MAIN_HTML.replace("__CHAT_POLL_MS__", str(poll_ms))
    html = html.replace("__HOST_PROFILE__", _json_for_html(_host_profile_payload()))
    html = html.replace("__DEVICE_PROFILE__",
                        _json_for_html(_device_profiles_payload(_client_ip(request))))
    return html

@app.get("/api/host_profile")
async def host_profile():
    return _host_profile_payload()

@app.get("/api/device_profile")
async def device_profile(request: Request):
    return _device_profiles_payload(_client_ip(request))

@app.post("/api/device_profile")
async def set_device_profile(request: Request):
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="请求体必须是JSON")
    name = data.get("name")
    if not isinstance(name, str):
        raise HTTPException(status_code=400, detail="缺少 name 字段")
    ip = _client_ip(request)
    if not ip:
        raise HTTPException(status_code=400, detail="无法识别设备地址")
    app_state.devices.set_name(ip, name)
    style = data.get("style")
    if style is not None:
        if not isinstance(style, dict):
            raise HTTPException(status_code=400, detail="style 必须是对象")
        app_state.devices.set_style(ip, style.get("preset"), style.get("bg"))
    _notify_device_profile_changed()
    return {"status": "ok", "profile": _device_profiles_payload(ip)}

@app.get("/api/device_info/{ip}")
async def device_info(ip: str):
    return _device_info_payload(ip)


@app.get("/api/host_info")
async def host_info():
    return _host_info_payload()


@app.post("/api/device_avatar")
async def upload_device_avatar(request: Request):
    ip = _client_ip(request)
    if not ip:
        raise HTTPException(status_code=400, detail="无法识别设备地址")
    try:
        declared = int(request.headers.get("content-length", "0") or 0)
    except ValueError:
        declared = 0
    if declared > _DEVICE_AVATAR_MAX_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"头像图片过大（上限 {_human_size(_DEVICE_AVATAR_MAX_BYTES)}）")
    chunks = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > _DEVICE_AVATAR_MAX_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"头像图片过大（上限 {_human_size(_DEVICE_AVATAR_MAX_BYTES)}）")
        chunks.append(chunk)
    if not size:
        raise HTTPException(status_code=400, detail="缺少图片数据")
    try:
        app_state.devices.set_avatar(ip, b"".join(chunks))
    except Exception:
        raise HTTPException(status_code=400, detail="无法解析图片，请换一张")
    _notify_device_profile_changed()
    return {"status": "ok", "profile": _device_profiles_payload(ip)}

@app.delete("/api/device_avatar")
async def delete_device_avatar(request: Request):
    ip = _client_ip(request)
    if not ip:
        raise HTTPException(status_code=400, detail="无法识别设备地址")
    app_state.devices.clear_avatar(ip)
    _notify_device_profile_changed()
    return {"status": "ok", "profile": _device_profiles_payload(ip)}

@app.get("/api/device_avatar/{ip}")
async def device_avatar(ip: str):
    path = app_state.devices.avatar_path(ip)
    if path is None:
        raise HTTPException(status_code=404, detail="该设备未设置头像")
    return FileResponse(str(path), media_type="image/png")

@app.get("/api/host_avatar")
async def host_avatar():
    path = app_state.config.host_avatar_path()
    if path is None:
        raise HTTPException(status_code=404, detail="未设置头像")
    return FileResponse(str(path))

@app.post("/upload")
async def upload_file(request: Request, files: list[UploadFile] = File(...)):
    saved_files = []
    save_dir = app_state.save_directory
    max_size = app_state.max_file_size_bytes
    batch = request.query_params.get("batch", "")
    sender = getattr(request.client, "host", "") or ""
    
    try:
        total, used, free = shutil.disk_usage(save_dir)
        if free < 100 * 1024 * 1024:
            raise HTTPException(
                status_code=507,
                detail=f"磁盘空间不足（剩余 {free // 1024 // 1024}MB）"
            )
    except HTTPException:
        _record_failed_upload(
            _sanitize_filename(files[0].filename or "") if files else "",
            0, batch, sender, "磁盘不足")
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
                        _record_failed_upload(
                            filename, file_size, batch, sender, "超过上限")
                        raise HTTPException(
                            status_code=413,
                            detail=f"文件大小超过限制 ({_human_size(max_size)})"
                        )
                    await f.write(chunk)
            filename, _ = _commit_part_file(save_dir, part_path, filename)
        except BaseException as e:
            _discard_part_file(part_path)
            if not isinstance(e, HTTPException):
                _record_failed_upload(
                    filename, file_size, batch, sender, _upload_error_text(e))
            raise
        
        saved_files.append(filename)
        logger.append(f"已保存: {filename} ({file_size / 1024 / 1024:.2f}MB)", "SUCCESS")
        file_info = {"name": filename, "size": file_size}
        if batch:
            file_info["batch"] = batch
        app_state.record_incoming_chat("", file_info, sender=sender)
    
    return {
        "status": "success",
        "message": f"成功上传 {len(saved_files)} 个文件",
        "files": saved_files
    }

@app.get("/api/files")
async def get_files():
    save_dir = app_state.save_directory
    # 每个文件一次 isfile + stat，目录大时是几毫秒到几十毫秒的阻塞；网页端每 2 秒拉一次
    files = await run_in_threadpool(list_save_directory_files, save_dir)
    batches = app_state.file_batches()
    for f in files:
        f["batch"] = batches.get(f["name"], "")
    return {"files": files}

@app.delete("/files/{filename}")
async def delete_file(filename: str):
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
        if app_state.mark_file_deleted(filename):
            logger.append(f"聊天记录已标记文件失效: {filename}", "INFO")
        return {"status": "success", "message": f"已删除 {filename}"}
    except PermissionError:
        raise HTTPException(status_code=500, detail="没有权限删除该文件")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"删除失败: {str(e)}")

@app.get("/download/{filename}")
async def download_file(filename: str):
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

    if mime_type in _PREVIEW_INLINE_BLOCKED:
        return FileResponse(real_filepath, media_type=mime_type, filename=filename)

    return FileResponse(
        real_filepath,
        media_type=mime_type
    )

_thumbnail_cache = {}
_THUMBNAIL_MAX_SIZE = 256
_THUMBNAIL_CACHE_LIMIT = 200

def _render_thumbnail(real_filepath: str) -> bytes:
    """在线程池中解码并缩放图片，避免阻塞事件循环"""
    img = _decode_image(real_filepath, (_THUMBNAIL_MAX_SIZE, _THUMBNAIL_MAX_SIZE))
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


class _ZipQueueWriter(io.RawIOBase):
    """把 zipfile 的写入切成块塞进队列，供 HTTP 响应边生成边下发。

    缓存上限能到 GB 级，先落一个完整 zip 到系统 temp 再返回会让磁盘占用翻倍，
    大包时可能把 C 盘 temp 塞满。队列有界，客户端慢时反压回压缩线程。
    """

    def __init__(self, q: "queue.Queue", stop: threading.Event, chunk: int = 256 * 1024):
        self._q = q
        self._stop = stop
        self._chunk = chunk
        self._buf = bytearray()
        self._pos = 0

    def writable(self) -> bool:
        return True

    def seekable(self) -> bool:
        """必须返回 False：zipfile 只有认为不可 seek 时才会用 data descriptor 写本地头。
        否则它要回头填压缩后的大小，流式输出就没意义了。"""
        return False

    def tell(self) -> int:
        return self._pos

    def write(self, data) -> int:
        data = bytes(data)
        self._buf += data
        self._pos += len(data)
        while len(self._buf) >= self._chunk:
            self._emit(self._buf[:self._chunk])
            del self._buf[:self._chunk]
        return len(data)

    def flush(self):
        while self._buf:
            chunk = self._buf[:self._chunk]
            del self._buf[:self._chunk]
            self._emit(chunk)

    def _emit(self, chunk: bytes):
        # bytearray 切片仍是 bytearray，而 StreamingResponse 只认 bytes。
        chunk = bytes(chunk)
        while not self._stop.is_set():
            try:
                self._q.put(chunk, timeout=0.2)
                return
            except queue.Full:
                continue


_ZIP_STREAM_END = object()


def _stream_zip(save_dir: str, filenames: list[str]):
    """逐块产出 ZIP 字节流；压缩线程与响应协程通过有界队列解耦。"""
    q: queue.Queue = queue.Queue(maxsize=4)
    stop = threading.Event()
    writer = _ZipQueueWriter(q, stop)
    err: list[Exception] = []

    def _worker():
        try:
            with zipfile.ZipFile(writer, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
                for filename in filenames:
                    filepath = os.path.join(save_dir, filename)
                    if os.path.isfile(filepath):
                        zf.write(filepath, filename,
                                 compress_type=_zip_compress_type(filename))
            writer.flush()
        except Exception as e:
            err.append(e)
        finally:
            while not stop.is_set():
                try:
                    q.put(_ZIP_STREAM_END, timeout=0.2)
                    break
                except queue.Full:
                    continue

    threading.Thread(target=_worker, daemon=True).start()
    try:
        while True:
            item = q.get()
            if item is _ZIP_STREAM_END:
                break
            yield item
    finally:
        stop.set()

    if err:
        # 响应头已发出，改不了状态码，只能记日志；客户端会收到一个截断的包。
        logger.append(f"流式打包失败: {err[0]}", "ERROR")

@app.get("/download_all")
async def download_all(batch: str = ""):
    """batch 为空时打包工作目录全部文件（兼容旧调用）；给定批次号时只打包该批，
    避免「这次传的一堆」和之前没清理的老文件混在同一个压缩包里。"""
    save_dir = app_state.save_directory
    
    if not os.path.exists(save_dir):
        raise HTTPException(status_code=404, detail="工作目录不存在")
    
    files_to_zip = [f["name"] for f in list_save_directory_files(save_dir)]
    if batch:
        batches = app_state.file_batches()
        if batch == _BATCH_LEGACY:
            files_to_zip = [n for n in files_to_zip if not batches.get(n)]
        else:
            files_to_zip = [n for n in files_to_zip if batches.get(n) == batch]
    
    # 打包期间文件可能被删，先按当前实际存在的过滤一遍，避免返回空压缩包。
    files_to_zip = [n for n in files_to_zip if os.path.isfile(os.path.join(save_dir, n))]
    if not files_to_zip:
        raise HTTPException(status_code=404, detail="没有可下载的文件")
    
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    return StreamingResponse(
        _stream_zip(save_dir, files_to_zip),
        media_type='application/zip',
        headers={'Content-Disposition': f'attachment; filename="files_{timestamp}.zip"'},
    )

@app.post("/shutdown")
async def shutdown(request: Request):
    """退出程序（仅允许本地访问）；服务常驻，没有单独的「只关服务」语义。"""
    client_ip = request.client.host
    if client_ip not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(status_code=403, detail="仅允许本地访问")
    logger.append("收到退出程序请求", "WARN")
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
    save_dir = app_state.save_directory
    files = list_save_directory_files(save_dir)

    return {
        "pending_files": len(files),
        "save_directory": app_state.save_directory
    }

@app.get("/api/view")
async def get_view_mode():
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

_TEXT_MAX_CHARS = 32 * 1024


async def _handle_incoming_text(text: str, sender: str = "") -> dict:
    """设备 → 主机：记入聊天并通知桌面端。文本本身已由 chat.db 持久化，
    工作目录只当缓存，再落一份 .txt 只会在文件列表里制造噪音。
    单条上限 32 KB：聊天记录会整段回传给轮询的网页端，MB 级文本会让每次轮询
    都拖慢一片，超限直接拒绝比静默截断更容易让用户发现。"""
    if len(text) > _TEXT_MAX_CHARS:
        raise HTTPException(
            status_code=413, detail=f"消息过长，单条上限 {_TEXT_MAX_CHARS // 1024} KB")

    entry = app_state.record_incoming_chat(text, sender=sender)
    preview = text if len(text) <= 40 else text[:40] + "…"
    logger.append(f"收到纸条: {preview}", "SUCCESS")

    return {
        "status": "success",
        "id": entry["id"],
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
    sender = getattr(request.client, "host", "") or ""
    return await _handle_incoming_text(text, sender=sender)


@app.get("/api/chat")
async def get_chat(since_id: int = 0):
    """返回聊天消息；带 since_id 时只返回新增部分（网页端增量轮询）。
    reset=True 表示记录被清空或重建，客户端需丢弃本地缓存全量重拉。
    state_revision 随「文件状态变化」（删除 / 失败改写）与「删掉聊天消息」递增；
    删中间的消息不改变 max_id，只能靠它触发客户端全量重拉，否则网页端看不到记录消失。
    每 3 次轮询做一次自愈，把外部删除的文件标记为已删除。"""
    app_state.chat_poll_tick += 1
    if app_state.chat_poll_tick % 3 == 0:
        # 自愈要扫一遍工作目录，不能占着事件循环；轮询一多就会把其它请求一起拖慢
        await run_in_threadpool(app_state._heal_chat_file_refs)
    msgs = app_state.chat_snapshot()
    max_id = msgs[-1]["id"] if msgs else 0
    rev = app_state.chat_revision
    srev = app_state.chat_state_revision
    if since_id <= 0:
        return {"messages": list(msgs), "max_id": max_id, "reset": False,
                "revision": rev, "state_revision": srev}
    return {
        "messages": [m for m in msgs if m["id"] > since_id],
        "max_id": max_id,
        "reset": max_id < since_id,
        "revision": rev,
        "state_revision": srev,
    }

@app.get("/api/chat/head")
async def get_chat_head():
    """只返回最新 id，供网页端在文件列表页轻量判断是否有新纸条（未读小红点），
    避免为了一个数字把整份聊天记录拉下来。"""
    msgs = app_state.chat_messages
    return {
        "max_id": msgs[-1]["id"] if msgs else 0,
        "revision": app_state.chat_revision,
        "state_revision": app_state.chat_state_revision,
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


def _human_size(num_bytes: int) -> str:
    value = float(max(num_bytes, 0))
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def _new_batch_id() -> str:
    """一次「用户发送动作」对应一个批次号：网页多选上传、桌面多选发送都只生成一次，
    之后这些文件在聊天里能被识别成同一组，批量下载/另存才有依据。"""
    return f"{datetime.now().strftime('%Y%m%d%H%M%S')}-{random.getrandbits(24):06x}"


_BATCH_LEGACY = "__legacy__"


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


def _existing_source_name(save_dir: str, src: str, base: str) -> str:
    """源文件本身就是工作目录里的正式文件时返回它的文件名，否则返回空串。
    要求 base 未被 _sanitize_filename 改写，否则 .czt-upload-*.part 这类半成品
    会被当成正式文件登记进聊天记录。"""
    if base != os.path.basename(src):
        return ""
    try:
        src_dir = os.path.realpath(os.path.dirname(os.path.abspath(src)))
        if os.path.normcase(src_dir) != os.path.normcase(os.path.realpath(save_dir)):
            return ""
    except Exception:
        return ""
    path = _resolve_safe_path(save_dir, base)
    return base if path and os.path.isfile(path) else ""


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
            try:
                stat = os.stat(filepath)
            except OSError:
                # isfile 与 stat 之间文件可能被缓存清理线程删掉，跳过即可
                continue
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


_WIFI_ADAPTER_HINTS = ("wi-fi", "wifi", "wlan", "wireless", "无线", "802.11")


def _net_label_from_adapter(ip: str, info: dict | None, hotspot_ip: str = "") -> str:
    """把网卡信息转成地址卡片里的网络提示：热点 / 无线：SSID / 有线：网卡名。
    无线网络名取 Windows 网络配置文件名称（即 SSID），有线取网卡名称；无法判定时返回空串。"""
    if not ip:
        return ""
    if hotspot_ip and ip == hotspot_ip:
        return "热点"
    if not isinstance(info, dict):
        return ""
    alias = str(info.get("alias") or "").strip()
    profile = str(info.get("profile") or "").strip()
    media = str(info.get("media") or "").strip()
    desc = str(info.get("desc") or "").strip()
    kind = _classify_adapter(f"{alias} {desc}")
    if kind == "hotspot":
        return "热点"
    if any(h in f"{alias} {desc} {media}".lower() for h in _WIFI_ADAPTER_HINTS):
        name = profile or alias
        return f"无线：{name}" if name else "无线网络"
    if kind == "virtual":
        return ""
    name = alias or desc
    return f"有线：{name}" if name else "有线网络"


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

NET_CHECK_PS_SCRIPT = r'''param([string]$Ips = "", [string]$AppPath = "")
$ErrorActionPreference = "SilentlyContinue"
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
$fwPublic = $false
$fw = Get-NetFirewallProfile -Name Public
if ($fw) { $fwPublic = [bool]$fw.Enabled }
$fwEnabled = $false
foreach ($p in (Get-NetFirewallProfile)) { if ($p.Enabled) { $fwEnabled = $true } }
# 按程序路径匹配已有入站放行规则：Windows 首次弹窗点「允许」生成的规则名不可预知，
# 按显示名查会漏判；Get-NetFirewallApplicationFilter 在非管理员下会 Access denied，
# 只能读注册表里的 FirewallRules 值（普通权限可读）。
$ruleExists = $false
if ($AppPath) {
    try {
        $key = Get-Item "HKLM:\SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy\FirewallRules"
        if ($key) {
            $pat = "App=" + [regex]::Escape($AppPath) + "(\||$)"
            foreach ($n in $key.GetValueNames()) {
                $v = [string]$key.GetValue($n)
                if ($v -match $pat -and $v -match "Action=Allow" -and $v -match "Dir=In" -and $v -notmatch "Active=FALSE") {
                    $ruleExists = $true
                    break
                }
            }
        }
    } catch {}
}
$items = @()
foreach ($ip in ($Ips -split ",")) {
    $ip = $ip.Trim()
    if (-not $ip) { continue }
    $addr = Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -eq $ip } | Select-Object -First 1
    if (-not $addr) { continue }
    $prof = Get-NetConnectionProfile -InterfaceIndex $addr.InterfaceIndex | Select-Object -First 1
    $ad = Get-NetAdapter -InterfaceIndex $addr.InterfaceIndex
    $items += [pscustomobject]@{
        ip       = $ip
        index    = [int]$addr.InterfaceIndex
        alias    = [string]$addr.InterfaceAlias
        profile  = $(if ($prof) { [string]$prof.Name } else { "" })
        category = $(if ($prof) { [string]$prof.NetworkCategory } else { "Unknown" })
        media    = $(if ($ad) { [string]$ad.PhysicalMediaType } else { "" })
        desc     = $(if ($ad) { [string]$ad.InterfaceDescription } else { "" })
    }
}
[pscustomobject]@{
    firewallPublic  = $fwPublic
    firewallEnabled = $fwEnabled
    ruleExists      = $ruleExists
    adapters        = @($items)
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


def check_lan_access(ips: list[str], app_path: str = "") -> dict:
    """检测展示用 IP 所在网卡的网络类别、防火墙状态，以及本程序是否已有入站放行规则。
    返回 {"checked", "firewall_public", "firewall_enabled", "rule_exists", "public", "adapters"}"""
    result = {"checked": False, "firewall_public": False, "firewall_enabled": False,
              "rule_exists": False, "public": [], "adapters": []}
    if not ips:
        return result
    args = ["-Ips", ",".join(ips)]
    if app_path:
        args += ["-AppPath", app_path]
    # 规则枚举比单纯查网卡慢，超时放宽到 12 秒（仍在后台线程）
    data = _run_net_ps(NET_CHECK_PS_SCRIPT, args, timeout=12.0)
    if not isinstance(data, dict):
        return result
    result["checked"] = True
    result["firewall_public"] = bool(data.get("firewallPublic"))
    result["firewall_enabled"] = bool(data.get("firewallEnabled"))
    result["rule_exists"] = bool(data.get("ruleExists"))
    adapters = data.get("adapters") or []
    if isinstance(adapters, dict):
        adapters = [adapters]
    result["adapters"] = [a for a in adapters if isinstance(a, dict)]
    for a in adapters:
        if isinstance(a, dict) and str(a.get("category", "")).lower() == "public":
            result["public"].append(a)
    return result


def fix_lan_access(indexes: list[int], timeout: float = 60.0) -> tuple[bool, str]:
    """提权把指定网卡改为专用网络，并为当前程序添加入站放行规则。
    indexes 为空时只补防火墙规则（网卡已是专用、仅缺放行规则的场景）。
    通过 UAC 提权运行 PowerShell，结果写入临时文件后轮询读取。"""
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
        items.append(pystray.MenuItem("重启服务", self._on_toggle_server))
        items.append(pystray.MenuItem(
            lambda item: "关闭热点" if app_state.config.hotspot_enabled else "开启热点",
            self._on_toggle_hotspot,
        ))
        pending = _load_pending_update()
        if pending:
            items.append(pystray.MenuItem(
                f"更新到 {_pending_version_label(pending)} 并重启",
                lambda icon, item: self.ui._on_tray_apply_update(icon, item),
            ))
        items.append(pystray.Menu.SEPARATOR)
        items.append(pystray.MenuItem("打开工作目录", self._on_open_dir))
        items.append(pystray.MenuItem("清空聊天记录", self._on_clear_chat))
        items.append(pystray.Menu.SEPARATOR)
        items.append(pystray.MenuItem("设置", self._on_settings))
        items.append(pystray.MenuItem("退出", self._on_quit))

        return pystray.Menu(*items)

    def _tray_copy_url(self, url):
        try:
            self.ui.copy_url(url)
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
            _clear_layered_style(self.ui.root)
            self.ui.root.focus_force()
            self.ui.root.attributes('-topmost', True)
            self.ui.root.after(200, lambda: self.ui.root.attributes('-topmost', False))
            # 人已经回到纸条页了，未读角标该跟着清掉，否则会一直挂着
            if self.ui._current_page == "chat" and self.ui._unread_chat:
                self.ui._unread_chat = 0
                self.ui._set_nav_badge("chat", 0)
        except Exception:
            pass

    def _on_toggle_server(self, icon=None, item=None):
        self.ui.root.after(0, self._do_toggle_server)

    def _do_toggle_server(self):
        self.ui.restart_server()
        if self._qr_window and self._qr_window.winfo_exists():
            self._refresh_qr_window()

    def _on_toggle_hotspot(self, icon=None, item=None):
        self.ui.root.after(0, self.ui._tray_toggle_hotspot)

    def _on_open_dir(self, icon=None, item=None):
        self.ui.root.after(0, self.ui.open_directory)

    def _on_clear_chat(self, icon=None, item=None):
        self.ui.root.after(0, self.ui._clear_chat_history)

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
            font=ctk.CTkFont(family="Segoe UI", size=20),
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
            font=ctk.CTkFont(family="Segoe UI", size=20),
            fg_color="transparent", hover_color=("#e0e0e0", "#3a3a3a"),
            text_color=self.ui.TEXT_PRIMARY, corner_radius=btn_size // 2,
            command=lambda: self._qr_go(1),
        )
        self._qr_next_btn.grid(row=0, column=2, padx=(gap, outer_pad), pady=(outer_pad, 0), sticky="e")

        self._qr_url_label = ctk.CTkLabel(
            win, text="", anchor="center", justify="center",
            font=ctk.CTkFont(family="Segoe UI", size=12),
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

# ============================================================
# Tkinter UI
# ============================================================


def _resolve_ui_color(color):
    if isinstance(color, (tuple, list)):
        return color[1] if ctk.get_appearance_mode() == "Dark" else color[0]
    return color


class _LayoutFrame(tk.Frame):
    """纯布局容器。CTkFrame 即使 fg_color="transparent" 也会附带一个 CTkCanvas，
    聊天页几百个控件时创建与滚动重绘成本翻倍；原生 tk.Frame 只要自己跟住外观模式
    刷新底色，就既省控件又不会在系统深浅色切换后留下旧色。"""

    def __init__(self, master, color, **kwargs):
        super().__init__(master, bg=_resolve_ui_color(color), bd=0,
                         highlightthickness=0, **kwargs)
        self._layout_color = color
        ctk.AppearanceModeTracker.add(self._refresh_layout_bg, self)

    def _refresh_layout_bg(self, _mode=None):
        try:
            self.configure(bg=_resolve_ui_color(self._layout_color))
        except Exception:
            pass

    def set_color(self, color):
        self._layout_color = color
        self._refresh_layout_bg()

    def destroy(self):
        ctk.AppearanceModeTracker.remove(self._refresh_layout_bg)
        super().destroy()


_CHAT_THUMB_SIZE = 40
_CHAT_FILE_NAME_W = 200
_CHAT_FILE_BUBBLE_W = _CHAT_FILE_NAME_W + 10 + _CHAT_THUMB_SIZE + 8 + 10
_CHAT_THUMB_CACHE_LIMIT = 80
_CHAT_AVATAR_CACHE_LIMIT = 64
_CHAT_GROUP_AUTO_EXPAND = 3
_CHAT_REFRESH_COALESCE_MS = 120
_CHAT_THUMB_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".ico"}
_CHAT_OPEN_GUARD_MS = 800
_CHAT_DANGEROUS_EXTS = {
    "exe", "msi", "bat", "cmd", "ps1", "psm1", "vbs", "vbe", "wsf", "wsh",
    "scr", "com", "cpl", "reg", "hta", "msc", "pif", "jar", "apk",
}
_CHAT_ICON_WORD_EXTS = {"doc", "docx", "rtf", "odt", "wps", "wpt"}
_CHAT_ICON_EXCEL_EXTS = {"xls", "xlsx", "ods", "csv", "tsv", "et", "ett"}
_CHAT_ICON_PPT_EXTS = {"ppt", "pptx", "odp", "pps", "ppsx", "dps", "dpt"}
_CHAT_ICON_TXT_EXTS = {"txt", "md", "markdown", "log", "rst"}
_CHAT_ICON_CODE_EXTS = {"html", "htm", "css", "scss", "sass", "less", "js", "jsx", "ts", "tsx", "vue", "svelte", "mjs", "cjs", "py", "pyi", "java", "kt", "go", "rs", "rb", "php", "swift", "c", "cpp", "h", "cs", "sh", "bat", "cmd", "ps1", "yml", "yaml", "toml", "ini", "sql", "json", "xml"}
_CHAT_ICON_DATA_EXTS = {"db", "sqlite", "sqlite3", "parquet", "avro"}
_CHAT_ICON_AUDIO_EXTS = {"mp3", "wav", "ogg", "m4a", "aac", "flac", "opus", "weba", "aiff", "alac", "wma"}
_CHAT_ICON_VIDEO_EXTS = {"mp4", "webm", "mov", "m4v", "ogv", "avi", "mkv", "flv", "wmv", "3gp"}
_CHAT_ICON_IMAGE_EXTS = {"jpg", "jpeg", "png", "gif", "bmp", "webp", "svg", "ico", "avif", "heic", "heif", "psd", "ai", "eps", "sketch", "fig", "xd", "cdr", "vsd", "vsdx", "odg"}
_CHAT_ICON_FONT_EXTS = {"woff", "woff2", "ttf", "otf", "eot"}
_CHAT_ICON_ARCHIVE_EXTS = {"zip", "rar", "7z", "tar", "gz", "bz2", "xz", "tgz", "tbz2", "lz", "lzma", "zst", "iso"}
_CHAT_ICON_EBOOK_EXTS = {"epub", "mobi", "azw3", "fb2"}
_CHAT_ICON_EXE_EXTS = {"exe", "msi", "apk", "ipa", "bin", "dll"}


def _file_icon_color(name: str) -> tuple[str, str]:
    ext = Path(name).suffix.lower().lstrip(".")
    if ext in _CHAT_ICON_WORD_EXTS:
        return ("#2B579A", "#3A6FB5")
    if ext in _CHAT_ICON_EXCEL_EXTS:
        return ("#217346", "#2E8B5C")
    if ext in _CHAT_ICON_PPT_EXTS:
        return ("#C43E1C", "#D9533B")
    if ext == "pdf":
        return ("#D93025", "#E5534B")
    if ext in _CHAT_ICON_TXT_EXTS:
        return ("#5D6D7E", "#7F8C9B")
    if ext in _CHAT_ICON_CODE_EXTS:
        return ("#2C3E50", "#41556A")
    if ext in _CHAT_ICON_DATA_EXTS:
        return ("#16A085", "#1ABC9C")
    if ext in _CHAT_ICON_AUDIO_EXTS:
        return ("#E67E22", "#EB984E")
    if ext in _CHAT_ICON_VIDEO_EXTS:
        return ("#2980B9", "#3E95CE")
    if ext in _CHAT_ICON_IMAGE_EXTS:
        return ("#8E44AD", "#A569BD")
    if ext in _CHAT_ICON_FONT_EXTS:
        return ("#6C3483", "#8E44AD")
    if ext in _CHAT_ICON_ARCHIVE_EXTS:
        return ("#B9770E", "#CA8F1E")
    if ext in _CHAT_ICON_EBOOK_EXTS:
        return ("#117A65", "#148F77")
    if ext in _CHAT_ICON_EXE_EXTS:
        return ("#1F4E79", "#2E6499")
    return ("#7F8C8D", "#95A5A6")


def _text_cells(text: str) -> int:
    """估算显示宽度：中日韩等全角字符占 2 格，其余占 1 格"""
    return sum(2 if ord(c) > 0x2E7F or 0x1100 <= ord(c) <= 0x115F else 1 for c in text)


_CHAT_NAME_BREAK_CHARS = set(" -_·.,，。、：；（）()《》【】[]")


def _chat_wrap_name(name: str, line_budget: int) -> str:
    """按显示宽度硬断成两行，优先断在空格/标点处，避免把英文单词从中间劈开。
    自己插入换行而不是交给 Tk，否则 Tk 按词换行可能把长文件名挤到第三行。"""
    total = _text_cells(name)
    if total <= line_budget:
        return name
    prefix = 0
    hard_break = 1
    best_break = None
    for i, ch in enumerate(name):
        if i and prefix <= line_budget and total - prefix <= line_budget:
            if ch in _CHAT_NAME_BREAK_CHARS or name[i - 1] in _CHAT_NAME_BREAK_CHARS:
                best_break = i
        prefix += _text_cells(ch)
        if prefix <= line_budget:
            hard_break = i + 1
    cut = best_break or hard_break
    return name[:cut].rstrip() + "\n" + name[cut:].lstrip()


def _chat_display_name(name: str, wraplength: int) -> str:
    """文件名最多占两行：超出时截断尾部并保留扩展名，保证所有文件卡片等宽。
    wraplength 是像素值，12px Segoe UI 下单格约 7px，据此换算出每行的字符预算。"""
    line_budget = max(10, int(wraplength / 7))
    if _text_cells(name) <= line_budget:
        return name
    budget = line_budget * 2
    if _text_cells(name) > budget:
        ext = Path(name).suffix
        head_budget = budget - _text_cells(ext) - 1
        if head_budget < 4:
            ext, head_budget = "", budget - 1
        kept = []
        cells = 0
        for ch in name:
            w = _text_cells(ch)
            if cells + w > head_budget:
                break
            kept.append(ch)
            cells += w
        name = "".join(kept) + "…" + ext
    return _chat_wrap_name(name, line_budget)


_CHAT_INLINE_W = 240
_CHAT_INLINE_H = 300
_CHAT_GROUP_GAP = 180
_CHAT_TIME_SEP_GAP = 300
_CHAT_TEXT_MAX_LINES = 12
_CHAT_TEXT_MAX_CHARS = 600
_CHAT_SEND_FILE_LABEL = "＋"
_CHAT_SEND_TEXT_LABEL = "发送"
_CHAT_SEND_W = 64
_CHAT_INPUT_MIN_H = 32
_CHAT_INPUT_MAX_H = 132
_CHAT_INPUT_PLACEHOLDER = "输入文字 / 网址 / 代码，Enter 发送，Shift+Enter 换行"
_CHAT_AVATAR_SIZE = 36
_CHAT_AVATAR_RADIUS = 6
_CHAT_AVATAR_COLORS = (
    "#5B8FF9", "#5AD8A6", "#F6BD16", "#E8684A",
    "#6DC8EC", "#9270CA", "#FF9D4D", "#269A99",
    "#FF99C3", "#73C0DE", "#FC7C7B", "#9D6FE0",
)
_HOTSPOT_QR_SIZE = 116
_ACCESS_QR_SIZE = 128


def _chat_ts(m: dict):
    try:
        return int(datetime.strptime(m.get("time") or "", "%Y-%m-%d %H:%M:%S").timestamp())
    except Exception:
        return None


def _chat_time_label(time_str: str) -> str:
    try:
        dt = datetime.strptime(time_str or "", "%Y-%m-%d %H:%M:%S")
    except Exception:
        return time_str or ""
    now = datetime.now()
    if dt.date() == now.date():
        return dt.strftime("%H:%M")
    if (now.date() - dt.date()).days == 1:
        return "昨天 " + dt.strftime("%H:%M")
    if dt.year == now.year:
        return dt.strftime("%m月%d日 %H:%M")
    return dt.strftime("%Y年%m月%d日 %H:%M")


def _chat_needs_collapse(text: str) -> bool:
    if not text:
        return False
    if len(text) > _CHAT_TEXT_MAX_CHARS:
        return True
    return text.count("\n") + 1 > _CHAT_TEXT_MAX_LINES


def _chat_collapse_text(text: str) -> str:
    lines = text.split("\n")
    if len(lines) > _CHAT_TEXT_MAX_LINES:
        return "\n".join(lines[:_CHAT_TEXT_MAX_LINES]) + "\n…"
    if len(text) > _CHAT_TEXT_MAX_CHARS:
        return text[:_CHAT_TEXT_MAX_CHARS] + "…"
    return text


def _chat_sender_key(m: dict) -> str:
    """分组用的发送方身份：主机发出统一算 host，设备按 IP 区分。"""
    if m.get("direction") == "out":
        return "host"
    return (m.get("sender") or "").strip() or "unknown"


def _chat_file_row_sig(m: dict) -> tuple:
    """一行文件的状态指纹：只有它变化时才重建那一行，其余行原样保留。"""
    f = m.get("file") if isinstance(m.get("file"), dict) else {}
    return (int(m.get("id") or 0), str(m.get("pid") or ""),
            str(f.get("name") or ""), int(f.get("size") or 0),
            int(bool(f.get("pending"))), int(bool(f.get("deleted"))),
            str(f.get("error") or ""))


def _chat_batch_sig(msgs: list) -> tuple:
    """批次卡片的整体指纹：卡片 key 只绑批次号，内容变化靠它触发原地更新。"""
    return (str(msgs[0].get("time") or ""), str(msgs[0].get("direction") or ""),
            tuple(_chat_file_row_sig(m) for m in msgs))


def _avatar_color(key: str) -> str:
    h = int(hashlib.md5((key or "?").encode("utf-8")).hexdigest(), 16)
    return _CHAT_AVATAR_COLORS[h % len(_CHAT_AVATAR_COLORS)]


_DEFAULT_AVATAR_FILES = (
    "bear.png", "buffalo.png", "chick.png", "chicken.png", "cow.png",
    "crocodile.png", "dog.png", "duck.png", "elephant.png", "frog.png",
    "giraffe.png", "goat.png", "gorilla.png", "hippo.png", "horse.png",
    "monkey.png", "moose.png", "narwhal.png", "owl.png", "panda.png",
    "parrot.png", "penguin.png", "pig.png", "rabbit.png", "rhino.png",
    "sloth.png", "snake.png", "walrus.png", "whale.png", "zebra.png",
)
_DEFAULT_AVATAR_SCALE = 0.78


def _default_avatar_file(key: str) -> str:
    """默认头像按设备 key 稳定取一张动物。这里用 animal| 前缀单独算一次哈希，
    避免与 _avatar_color 同源导致「配色和动物被绑死」（组合数 60 → 360）。"""
    h = int(hashlib.md5(("animal|" + (key or "?")).encode("utf-8")).hexdigest(), 16)
    return _DEFAULT_AVATAR_FILES[h % len(_DEFAULT_AVATAR_FILES)]


def _default_avatar_url(key: str) -> str:
    return "/static/avatars/" + _default_avatar_file(key)


def _valid_avatar_preset(value) -> str:
    value = str(value or "").strip()
    return value if value in _DEFAULT_AVATAR_FILES else ""


def _valid_avatar_bg(value) -> str:
    value = str(value or "").strip().upper()
    return value if value in _CHAT_AVATAR_COLORS else ""


def _avatar_art_path(art_file: str):
    if not STATIC_DIR or not art_file:
        return None
    path = Path(STATIC_DIR) / "avatars" / art_file
    return path if path.is_file() else None


def _default_avatar_path(key: str):
    return _avatar_art_path(_default_avatar_file(key))


def _host_default_avatar_file() -> str:
    """主机默认头像用的动物文件。用户选过 preset 就用它，否则按 "host" 哈希取。
    底色单独存 host_avatar_bg，不要伪造 key 去拼哈希——那会让底色跟着动物一起变。"""
    preset = app_state.config.host_avatar_preset
    return preset or _default_avatar_file("host")


def _host_default_avatar_color() -> str:
    return app_state.config.host_avatar_bg or _avatar_color("host")


_AVATAR_ART_PHOTO_CACHE: dict = {}


def _avatar_art_photo(art_file: str, size: int):
    """选头像网格里用的动物图形：保留透明底，让底色由按钮 fg_color 铺上去，
    这样换底色只需改按钮颜色，不用重画 30 张 PIL 图。"""
    key = (art_file, size)
    cached = _AVATAR_ART_PHOTO_CACHE.get(key)
    if cached is not None:
        return cached
    path = _avatar_art_path(art_file)
    if path is None:
        return None
    try:
        art = _decode_image(path, (size, size), mode="RGBA")
    except Exception:
        return None
    photo = ctk.CTkImage(light_image=art, dark_image=art, size=(size, size))
    _AVATAR_ART_PHOTO_CACHE[key] = photo
    return photo


def _chat_avatar_radius(size: int) -> int:
    """头像用圆角方块，圆角比例对齐网页端 border-radius:6px / 36px"""
    return max(2, round(size * _CHAT_AVATAR_RADIUS / _CHAT_AVATAR_SIZE))


def _make_default_avatar_pil(name: str, key: str, size: int = 72,
                             art_file: str = "", color: str = "") -> Image.Image:
    """默认头像 = 底色圆角方块 + static/avatars 里的动物图形。
    art_file / color 为空时按 key 哈希取（设备端走这条），主机传用户选定的值。
    素材缺失时退回首字母，避免 static 被裁剪或漏打包时头像变成空白块。"""
    from PIL import ImageDraw, ImageFont
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((0, 0, size - 1, size - 1),
                           radius=_chat_avatar_radius(size),
                           fill=color or _avatar_color(key))
    art_path = _avatar_art_path(art_file or _default_avatar_file(key))
    if art_path is not None:
        try:
            art = Image.open(art_path).convert("RGBA")
            side = max(1, round(size * _DEFAULT_AVATAR_SCALE))
            art = art.resize((side, side), Image.LANCZOS)
            img.paste(art, ((size - side) // 2, (size - side) // 2), art)
            return img
        except Exception:
            pass
    letter = (name or "?").strip()[:1].upper() or "?"
    try:
        font = ImageFont.truetype("arial.ttf", int(size * 0.5))
    except Exception:
        font = ImageFont.load_default()
    bbox = draw.textbbox((0, 0), letter, font=font)
    draw.text(
        ((size - (bbox[2] - bbox[0])) / 2 - bbox[0],
         (size - (bbox[3] - bbox[1])) / 2 - bbox[1]),
        letter, fill="white", font=font)
    return img


def _round_corners_pil(img, radius):
    from PIL import ImageDraw
    img = img.convert("RGBA")
    w, h = img.size
    r = max(0, min(radius, min(w, h) // 2))
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=r, fill=255)
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    out.paste(img, (0, 0), mask)
    return out


def _decode_image(source, size=None, mode="RGB", radius=0, crop=False) -> Image.Image:
    """统一解码入口：EXIF 摆正 → 缩放（crop 时居中裁成正方形）→ 转 mode → 可选圆角。

    缩略图、聊天内联图、大图预览、头像都走这里。散在五处各写一遍时，
    EXIF 摆正 / 模式转换漏掉一处就会出现「手机竖拍图躺倒」或「PNG 透明底变黑」。
    """
    with Image.open(source) as img:
        img = ImageOps.exif_transpose(img)
        if size is not None:
            if crop:
                img = ImageOps.fit(img, size, method=Image.LANCZOS)
            else:
                img.thumbnail(size)
        if img.mode != mode:
            img = img.convert(mode)
        out = img.copy()
    return _round_corners_pil(out, radius) if radius else out


def _make_photo_avatar_pil(path, size: int = 72) -> Image.Image:
    return _decode_image(path, (size, size), mode="RGBA",
                         radius=_chat_avatar_radius(size), crop=True)


def _crop_square_pil(img, left: float, top: float, side: float,
                     out: int = 256) -> Image.Image:
    """按裁切框（原图坐标，允许小数）裁出正方形并缩到 out×out。

    裁切框先夹回图片边界，避免浮点误差让 crop 落到图外；夹完仍保证是正方形，
    这样保存下来的头像不会被拉伸变形。
    """
    w, h = img.size
    left = max(0.0, min(left, w - 1))
    top = max(0.0, min(top, h - 1))
    side = max(1.0, min(side, w - left, h - top))
    box = (round(left), round(top), round(left + side), round(top + side))
    return img.crop(box).resize((out, out), Image.LANCZOS)


_WM_DROPFILES = 0x0233
_GWLP_WNDPROC = -4
_GWL_EXSTYLE = -20
_WS_EX_LAYERED = 0x00080000


def _clear_layered_style(root) -> None:
    """Tk 只要执行过一次 wm attributes -alpha，顶层窗口就会挂上 WS_EX_LAYERED，
    之后设回 1.0 也不会摘掉。分层窗口走 DWM 的另一条合成路径，拖动或滚动时内容
    更新稍慢就留下拖影；淡入结束后必须显式清掉这一位。"""
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
    except Exception:
        return
    for hwnd in _FileDropHook._target_hwnds(root):
        try:
            style = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
            if style & _WS_EX_LAYERED:
                user32.SetWindowLongW(hwnd, _GWL_EXSTYLE, style & ~_WS_EX_LAYERED)
        except Exception:
            continue


def _clipboard_payload():
    """读剪贴板，返回 (文件路径列表, 图片或 None)。
    截图拿到的是一张图，资源管理器里 Ctrl+C 复制的文件拿到的是路径列表，
    纯文本两种情况都不返回，交给 Tk 自带的粘贴逻辑。"""
    try:
        data = ImageGrab.grabclipboard()
    except Exception:
        return [], None
    if isinstance(data, list):
        files = [p for p in data if isinstance(p, str) and os.path.isfile(p)]
        return files, None
    if data is not None and hasattr(data, "save"):
        return [], data
    return [], None


_GMEM_MOVEABLE = 0x0002
_CF_UNICODETEXT = 13
_CF_HDROP = 15


def _copy_files_to_clipboard(paths) -> bool:
    """把文件本体放进剪贴板（CF_HDROP），同时附一份路径文本（CF_UNICODETEXT）。
    两种格式各取所需：资源管理器/微信读 CF_HDROP 粘出文件，记事本这类只认文本的
    程序读 CF_UNICODETEXT 粘出路径。只写前者会出现「粘贴毫无反应」。
    GlobalAlloc 返回 64 位句柄，ctypes 默认 restype 是 int 会截断高位，必须显式声明。"""
    paths = [os.path.abspath(p) for p in paths if p]
    if not paths:
        return False

    class DROPFILES(ctypes.Structure):
        _fields_ = [("pFiles", ctypes.c_uint32),
                    ("pt", ctypes.c_uint32 * 2),
                    ("fNC", ctypes.c_uint32),
                    ("fWide", ctypes.c_uint32)]

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.OpenClipboard.restype = ctypes.c_bool
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.SetClipboardData.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint32, ctypes.c_size_t]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]

    # 剪贴板可能被别的程序短暂占用，重试比直接失败体验好
    opened = False
    for _ in range(10):
        if user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.05)
    if not opened:
        return False

    def _put(fmt, raw):
        h = kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(raw))
        if not h:
            return False
        ptr = kernel32.GlobalLock(h)
        if not ptr:
            kernel32.GlobalFree(h)
            return False
        ctypes.memmove(ptr, raw, len(raw))
        kernel32.GlobalUnlock(h)
        # SetClipboardData 成功后内存归系统所有，再 GlobalFree 会崩
        if not user32.SetClipboardData(fmt, h):
            kernel32.GlobalFree(h)
            return False
        return True

    ok = False
    try:
        user32.EmptyClipboard()
        header = DROPFILES()
        header.pFiles = ctypes.sizeof(DROPFILES)
        header.fWide = 1
        head_raw = ctypes.string_at(ctypes.byref(header), ctypes.sizeof(header))
        body = ("".join(p + "\0" for p in paths) + "\0").encode("utf-16-le")
        hdrop_ok = _put(_CF_HDROP, head_raw + body)
        _put(_CF_UNICODETEXT, ("\r\n".join(paths)).encode("utf-16-le") + b"\0\0")
        ok = hdrop_ok
    finally:
        user32.CloseClipboard()
    return ok


class _FileDropHook:
    """把主窗口登记成系统文件拖放目标，拖入的文件丢进队列交给 Tk 主线程处理。
    窗口过程里只做「取路径 + 入队」，不碰任何 Tk 对象：消息泵正处在 Tcl 调用栈里，
    此时再调 Tcl 属于重入，容易出玄学问题。"""

    def __init__(self, root, drop_queue):
        self._queue = drop_queue
        self._user32 = None
        self._shell32 = None
        self._callbacks = []
        self._old_procs = {}
        self._install(root)

    def _install(self, root):
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        self._user32 = user32
        self._shell32 = shell32

        shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
        shell32.DragQueryFileW.restype = wintypes.UINT
        shell32.DragQueryFileW.argtypes = [
            ctypes.c_void_p, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
        shell32.DragFinish.argtypes = [ctypes.c_void_p]
        user32.CallWindowProcW.restype = ctypes.c_ssize_t
        user32.CallWindowProcW.argtypes = [
            ctypes.c_void_p, wintypes.HWND, wintypes.UINT,
            wintypes.WPARAM, wintypes.LPARAM]

        get_long = getattr(user32, "GetWindowLongPtrW", None) or user32.GetWindowLongW
        get_long.restype = ctypes.c_void_p
        get_long.argtypes = [wintypes.HWND, ctypes.c_int]
        set_long = getattr(user32, "SetWindowLongPtrW", None) or user32.SetWindowLongW
        set_long.restype = ctypes.c_void_p
        set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]

        proc_type = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
            wintypes.WPARAM, wintypes.LPARAM)

        for hwnd in self._target_hwnds(root):
            try:
                old_proc = get_long(hwnd, _GWLP_WNDPROC)
                if not old_proc:
                    continue

                def _proc(h, msg, wparam, lparam, _old=old_proc):
                    if msg == _WM_DROPFILES:
                        try:
                            paths = self._read_paths(wparam)
                        except Exception:
                            paths = []
                        if paths:
                            self._queue.put(paths)
                        return 0
                    try:
                        return user32.CallWindowProcW(_old, h, msg, wparam, lparam)
                    except Exception:
                        return 0

                callback = proc_type(_proc)
                self._callbacks.append(callback)
                set_long(hwnd, _GWLP_WNDPROC, ctypes.cast(callback, ctypes.c_void_p))
                self._old_procs[hwnd] = old_proc
                shell32.DragAcceptFiles(hwnd, True)
            except Exception:
                continue

    @staticmethod
    def _target_hwnds(root):
        """外层框架窗口收系统拖放，Tk 自己的顶层窗口盖在客户区上，两个都登记。"""
        hwnds = []
        for name in ("wm_frame", "winfo_id"):
            try:
                value = getattr(root, name)()
            except Exception:
                continue
            try:
                hwnd = int(value, 16) if isinstance(value, str) else int(value)
            except (TypeError, ValueError):
                continue
            if hwnd and hwnd not in hwnds:
                hwnds.append(hwnd)
        return hwnds

    def _read_paths(self, hdrop):
        shell32 = self._shell32
        total = shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)
        paths = []
        for index in range(int(total or 0)):
            length = int(shell32.DragQueryFileW(hdrop, index, None, 0) or 0)
            if length <= 0:
                continue
            buf = ctypes.create_unicode_buffer(length + 1)
            shell32.DragQueryFileW(hdrop, index, buf, length + 1)
            if buf.value:
                paths.append(buf.value)
        shell32.DragFinish(hdrop)
        return paths


class ServerUI:
    
    ACCENT_COLOR = ("#0078d7", "#2a92d6")
    ACCENT_HOVER = ("#106ebe", "#3da0e0")
    BTN_SECONDARY_BG = ("#f0f0f0", "#333333")
    BTN_SECONDARY_HOVER = ("#e0e0e0", "#444444")
    BG_CONTENT = ("#f3f3f3", "#202020")
    BG_SIDEBAR = ("#fafafa", "#2b2b2b")
    BG_CARD = ("#ffffff", "#2d2d2d")
    BG_NAV_HOVER = ("#e5e5e5", "#3a3a3a")
    CHAT_BG = ("#ededed", "#181818")
    TEXT_PRIMARY = ("#000000", "#ffffff")
    TEXT_SECONDARY = ("#616161", "#a0a0a0")
    TEXT_DANGER = ("#c42b1c", "#ff8a8a")

    # ============================================================
    # 初始化与主窗口
    # ============================================================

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
        self._restart_pending = False
        self.url = ""
        self.urls: list[str] = []
        self.current_port = 0
        self._access_page = 0
        self.update_available = False
        self.latest_release_data = None
        self.current_version = _get_current_version()
        self._silent_update_busy = False

        self._nav_buttons = {}
        self._nav_bars = {}
        self._nav_labels = {}
        self._unread_chat = 0
        self._pages = {}
        self._current_page = None

        self._expanded_batches: set[str] = set()
        self._chat_thumb_cache: dict[tuple, ctk.CTkImage] = {}
        self._chat_thumb_loading: set[tuple] = set()
        self._chat_thumb_waiters: dict[tuple, list] = {}
        self._chat_inline_cache: dict[tuple, ctk.CTkImage] = {}
        self._chat_inline_loading: set[tuple] = set()
        self._chat_inline_waiters: dict[str, list] = {}
        self._chat_avatar_cache: dict = {}
        self._chat_widgets = {}
        self._chat_pack = {}
        self._chat_order = []
        self._chat_sig = {}
        self._chat_expanded_texts: set[int] = set()
        self._chat_batch_widget: dict = {}
        self._chat_text_widget: dict = {}
        self._chat_pending: dict[str, dict] = {}
        self._chat_pending_seq = 0
        self._chat_refresh_pending = False
        self._chat_heal_tick = 0
        self._chat_heal_busy = False
        self._chat_menu = None
        self._chat_open_guard = None
        self._chat_input_height = _CHAT_INPUT_MIN_H
        self._drop_queue = queue.Queue()
        self._file_drop_hook = None
        self._chat_preview_overlay = None
        self._chat_preview_holder = None
        self._chat_preview_pil = None
        self._chat_preview_image = None
        self._chat_preview_token = 0
        self._chat_preview_resize_job = None

        self.hotspot_manager = HotspotManager()
        self.hotspot_started_by_us = False
        self._hotspot_gen = 0
        self._hotspot_busy = False
        self._hotspot_on = False
        self._hotspot_applied = ("", "")
        self._display_hotspot_ip = ""

        self._ui_visible = True
        self._net_watch_sig = None
        self._net_watch_stop = False
        self._net_watch_started = False
        self._cache_stop = threading.Event()

        self._net_check_ts = 0.0
        self._net_check_busy = False
        self._net_fix_busy = False
        self._net_fix_indexes = []
        self._net_adapter_info: dict[str, dict] = {}

        self._captive_hidden_ips: set[str] = set()
        self._captive_cache: dict[str, tuple[float, str]] = {}
        self._captive_probe_busy = False
        self._captive_probe_ts = 0.0

        self._tray = TrayIcon(self)

        self._build_layout()

        self.create_chat_page()
        self.create_settings_page()
        self.create_log_area()
        self.create_status_bar()

        self._show_page("chat")

        self.center_window()
        self._enable_file_drop()

        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.bind("<Unmap>", self._on_window_minimized)

        self.root.after(100, self._maybe_start_tray)
        self.root.after(300, self._chat_tick)
        self.root.after(500, self._start_update_check)
        self.root.after(0, self.start_server)
        self.root.after(1200, self._start_network_watch)
        self.root.after(1500, self._restore_hotspot_if_enabled)
        threading.Thread(target=self._cache_clean_loop, daemon=True).start()

        if app_state.cache_drive_warning:
            logger.append("缓存目录位于系统盘，建议将程序移到非系统盘", "WARN")

        if app_state.config.hide_main_window_on_start:
            self.root.after(150, self._start_hidden_to_tray)
        else:
            self._reveal_main_window()

    def _reveal_main_window(self):
        """居中与首屏布局都在 alpha=0 期间做完，聊天滚到底后再一次性显示窗口。
        否则用户会先看到窗口出现、再看到会话列表跳到最底部。"""
        try:
            canvas = self._chat_scroll._parent_canvas
            for _ in range(12):
                self.root.update_idletasks()
                if canvas.winfo_height() > 1:
                    self._chat_pinned = True
                    canvas.configure(scrollregion=canvas.bbox("all"))
                    canvas.yview_moveto(1.0)
                    self._chat_initial_scrolled = True
                    break
                self.root.update()
        except Exception:
            pass
        self.root.attributes('-alpha', 1.0)
        _clear_layered_style(self.root)

    # ============================================================
    # 布局与导航
    # ============================================================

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
            font=ctk.CTkFont(family="Segoe UI", size=15),
            text_color=self.TEXT_PRIMARY,
        ).pack(anchor="w", padx=16)
        ctk.CTkLabel(
            brand,
            text=APP_SUBTITLE,
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=self.TEXT_SECONDARY,
        ).pack(anchor="w", padx=16)

        self.nav_container = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        self.nav_container.pack(fill=tk.X, pady=(4, 0))

        self._build_conn_panel()

        self.content_frame = ctk.CTkFrame(body, fg_color="transparent")
        self.content_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.page_container = ctk.CTkFrame(self.content_frame, fg_color="transparent")
        self.page_container.pack(fill=tk.BOTH, expand=True, padx=16, pady=(8, 8))

    def _add_nav_item(self, key, label, icon):
        # 选中态用左侧 3px 竖条而不是整块底色：竖条只占一行，右侧仍留给 hover。
        # 行与竖条都必须用原生 Frame：CTkFrame 默认请求 200px 高，会把每行撑到 200。
        row = _LayoutFrame(self.nav_container, self.BG_SIDEBAR)
        row.pack(fill=tk.X, padx=8, pady=1)
        bar = _LayoutFrame(row, self.BG_SIDEBAR, width=3)
        bar.pack(side=tk.LEFT, fill=tk.Y)
        btn = ctk.CTkButton(
            row,
            text=f"  {icon}  {label}" if icon else f"  {label}",
            anchor="w",
            height=36,
            corner_radius=0,
            fg_color="transparent",
            hover_color=self.BG_NAV_HOVER,
            text_color=self.TEXT_PRIMARY,
            font=ctk.CTkFont(family="Segoe UI", size=13),
            command=lambda: self._show_page(key),
        )
        btn.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self._nav_buttons[key] = btn
        self._nav_bars[key] = bar
        self._nav_labels[key] = label

    def _set_nav_bar_active(self, key, active):
        bar = self._nav_bars.get(key)
        if bar is None:
            return
        bar.set_color(self.ACCENT_COLOR if active else self.BG_SIDEBAR)

    def _set_nav_badge(self, key, count):
        """未读计数直接拼进导航项文字，不新增控件：窗口在后台时靠它提示新消息。"""
        btn = self._nav_buttons.get(key)
        label = self._nav_labels.get(key)
        if btn is None or label is None:
            return
        btn.configure(text=f"  {label}  ({count})" if count else f"  {label}")

    def _show_page(self, key):
        if getattr(self, "_chat_preview_overlay", None) is not None:
            self._close_chat_preview()
        for k, frame in self._pages.items():
            frame.pack_forget()
        for k, btn in self._nav_buttons.items():
            if k == key:
                btn.configure(fg_color="transparent", text_color=self.ACCENT_COLOR)
            else:
                btn.configure(fg_color="transparent", text_color=self.TEXT_PRIMARY)
            self._set_nav_bar_active(k, k == key)
        if key in self._pages:
            self._pages[key].pack(fill=tk.BOTH, expand=True)
        self._current_page = key
        if key == "chat" and not self._chat_initial_scrolled:
            self.root.after_idle(self._chat_scroll_to_bottom)
        if key == "chat" and self._unread_chat:
            # 离开期间累积的未读，切回时若仍停在历史位置就转成浮标计数，
            # 否则用户只看到角标消失、内容却没跟上。
            if not self._chat_is_at_bottom():
                self._chat_pin_count += self._unread_chat
            self._unread_chat = 0
            self._set_nav_badge("chat", 0)
        self._chat_update_pin()

    def _make_card(self, parent, title=None):
        card = ctk.CTkFrame(parent, fg_color=self.BG_CARD, corner_radius=6, border_width=1, border_color=("#e5e5e5", "#404040"))
        card.pack(fill=tk.X, pady=(0, 8))
        if title:
            ctk.CTkLabel(
                card,
                text=title,
                font=ctk.CTkFont(family="Segoe UI", size=13),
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

    # ============================================================
    # 侧栏连接区（网络提示 + 热点卡片）
    # ============================================================

    def _build_conn_panel(self):
        """侧栏底部的连接区：网络提示 + 热点卡片（二维码 / 名称密码 / 开关状态）。"""
        panel = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        panel.pack(side=tk.BOTTOM, fill=tk.X, padx=8, pady=(4, 8))

        self._net_warn_card = ctk.CTkFrame(panel, fg_color=("#fff8e1", "#33291a"), corner_radius=4,
                                           border_width=1, border_color=("#e0a800", "#8a6d3b"))
        warn_row = ctk.CTkFrame(self._net_warn_card, fg_color="transparent")
        warn_row.pack(fill=tk.X, padx=6, pady=4)
        self._net_warn_label = ctk.CTkLabel(
            warn_row, text="", anchor="w", justify="left", wraplength=92,
            font=ctk.CTkFont(family="Segoe UI", size=10),
            text_color=("#8a6d00", "#f0c36d"))
        self._net_warn_label.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self._net_fix_btn = ctk.CTkButton(
            warn_row, text="修复", width=40, height=20, corner_radius=4,
            font=ctk.CTkFont(family="Segoe UI", size=10),
            fg_color="#e0a800", hover_color="#c99a00", text_color="#1a1a1a",
            command=self._fix_net_access)
        self._net_fix_btn.pack(side=tk.RIGHT, padx=(4, 0))
        self._net_warn_card.pack(fill=tk.X, pady=(0, 6))
        self._net_warn_card.pack_forget()

        self._access_card = ctk.CTkFrame(
            panel, fg_color=self.BG_CARD, corner_radius=6,
            border_width=1, border_color=("#e5e5e5", "#404040"))
        self._access_card.pack(fill=tk.X, pady=(0, 8))
        self._addr_font = ctk.CTkFont(family="Segoe UI", size=10)
        self._access_entries = []
        self._access_page = 0
        self._show_qr_placeholder()

        self._hotspot_card = ctk.CTkFrame(
            panel, fg_color=self.BG_CARD, corner_radius=6,
            border_width=1, border_color=("#e5e5e5", "#404040"))
        self._hotspot_card.pack(fill=tk.X)

        self.hotspot_qr_container = ctk.CTkFrame(self._hotspot_card, fg_color="transparent")
        self.hotspot_qr_container.pack(fill=tk.X, pady=(8, 0))

        self.hotspot_hint_label = ctk.CTkLabel(
            self._hotspot_card, text="", anchor="center", height=14,
            font=ctk.CTkFont(family="Segoe UI", size=10),
            text_color=self.TEXT_SECONDARY)
        self.hotspot_hint_label.pack(fill=tk.X, pady=(4, 0))

        self.hotspot_cred_label = ctk.CTkLabel(
            self._hotspot_card, text="未启动热点\n开启后显示名称与密码", anchor="center",
            justify="center", wraplength=148,
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=self.TEXT_SECONDARY)
        self.hotspot_cred_label.pack(fill=tk.X, padx=4, pady=(2, 6))

        self._hotspot_sep = ctk.CTkFrame(
            self._hotspot_card, height=1, fg_color=("#e5e5e5", "#404040"))
        self._hotspot_sep.pack(fill=tk.X, padx=8)

        hs_row = self._hotspot_switch_row = ctk.CTkFrame(
            self._hotspot_card, fg_color="transparent")
        hs_row.pack(fill=tk.X, padx=8, pady=(6, 8))
        self.hotspot_enabled_var = tk.BooleanVar(value=app_state.config.hotspot_enabled)
        self.hotspot_switch = ctk.CTkSwitch(
            hs_row, text="热点", variable=self.hotspot_enabled_var,
            command=self._on_hotspot_toggle,
            font=ctk.CTkFont(family="Segoe UI", size=11),
            switch_width=34, switch_height=18)
        self.hotspot_switch.pack(side=tk.LEFT)
        self._bind_tooltip(
            self.hotspot_switch,
            lambda: f"开启后创建热点「{app_state.config.hotspot_ssid}」，密码 {app_state.config.hotspot_password}（可在设置页修改）")
        self.hotspot_status_label = ctk.CTkLabel(
            hs_row, text="未开启", anchor="e",
            font=ctk.CTkFont(family="Segoe UI", size=10),
            text_color=self.TEXT_SECONDARY)
        self.hotspot_status_label.pack(side=tk.RIGHT)

        self._refresh_hotspot_qr()

    # ============================================================
    # 纸条页：消息渲染与图片预览
    # ============================================================

    def create_chat_page(self):
        self._add_nav_item("chat", "纸条", "")
        page = ctk.CTkFrame(self.page_container, fg_color="transparent")
        self._pages["chat"] = page
        self._chat_last_key = None
        self._chat_initial_scrolled = False
        self._chat_pin_count = 0
        self._chat_pin_shown = False

        wrap = ctk.CTkFrame(page, fg_color=self.CHAT_BG, corner_radius=6,
                            border_width=1, border_color=("#e5e5e5", "#404040"))
        wrap.pack(fill=tk.BOTH, expand=True)
        self._chat_scroll = ctk.CTkScrollableFrame(wrap, fg_color="transparent", corner_radius=0)
        self._chat_scroll.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)
        self._chat_scroll._parent_canvas.bind("<Configure>", self._chat_scroll_to_bottom, add="+")
        # 贴底是状态，不是一次动作：scrollregion 由 CTkScrollableFrame 自己的
        # <Configure> 异步刷新，启动/图片回填/窗口缩放时内容高度都是「后到」的，
        # 一次 yview_moveto(1.0) 只能落在旧 region 的「假底部」。盯着内容自身的
        # <Configure>，只要还贴底就补滚一次，视口才会和滚动条对齐。
        self._chat_pinned = True
        self._chat_origin_px = None
        self._chat_scroll.bind("<Configure>", self._chat_on_content_configure, add="+")
        # 滚轮、拖滚动条、yview_moveto 都会经过 yscrollcommand，包一层才能统一同步
        # 「N 条新消息」浮标的显隐，而不是只在收到消息那一刻判断一次。
        self._chat_scroll._parent_canvas.configure(yscrollcommand=self._chat_on_yscroll)
        # 聊天区空白处右键直接给「清空记录」入口，不为此新增任何可见控件
        for _blank in (self._chat_scroll, self._chat_scroll._parent_canvas):
            _blank.bind("<Button-3>", lambda e: self._show_chat_menu(
                e, [("清空聊天记录", self._clear_chat_history)]))
        self._chat_scroll_retry = 0

        input_card = ctk.CTkFrame(page, fg_color=self.BG_CARD, corner_radius=6,
                                  border_width=1, border_color=("#e5e5e5", "#404040"))
        input_card.pack(fill=tk.X, pady=(8, 0))
        input_bar = ctk.CTkFrame(input_card, fg_color="transparent")
        input_bar.pack(fill=tk.X, padx=8, pady=(8, 6))
        self._chat_input = ctk.CTkTextbox(
            input_bar, height=_CHAT_INPUT_MIN_H, corner_radius=4, wrap="word",
            fg_color=("#f7f7f7", "#343434"), border_width=0,
            text_color=self.TEXT_PRIMARY,
            font=ctk.CTkFont(family="Segoe UI", size=13))
        self._chat_input.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self._chat_input.bind("<Return>", self._on_chat_return)
        self._chat_input.bind("<Control-Return>", self._on_chat_ctrl_return)
        self._chat_input.bind("<Control-v>", self._on_chat_paste)
        self._chat_input.bind("<Control-V>", self._on_chat_paste)
        self._chat_input.bind("<KeyRelease>", self._on_chat_input_key)
        self._chat_placeholder = ctk.CTkLabel(
            self._chat_input, text=_CHAT_INPUT_PLACEHOLDER, anchor="w", height=20,
            text_color=("#9a9a9a", "#7a7a7a"),
            font=ctk.CTkFont(family="Segoe UI", size=12))
        self._chat_placeholder.place(x=10, y=4)
        self._chat_placeholder.bind("<Button-1>", self._focus_chat_input)
        self._chat_menu = tk.Menu(self.root, tearoff=0)
        self._chat_submenus = []
        self._chat_send_btn = ctk.CTkButton(
            input_bar, text=_CHAT_SEND_FILE_LABEL, width=_CHAT_SEND_W,
            height=_CHAT_INPUT_MIN_H, corner_radius=4,
            font=ctk.CTkFont(family="Segoe UI", size=13),
            command=self._send_chat)
        self._chat_send_btn.pack(side=tk.RIGHT, padx=(8, 0), anchor="s")
        self._chat_send_mode = "file"
        self._bind_tooltip(
            self._chat_send_btn,
            "输入框为空时点这里选文件；有文字就变成发送按钮。文件也可直接拖进窗口或按 Ctrl+V 粘贴")

        # 用户上翻看历史时新消息会静默插入，浮标是唯一提示；贴底即自动消失，
        # 不常驻、不占聊天区空间。x 留出 24px 避开右侧滚动条。
        self._chat_pin_btn = ctk.CTkButton(
            wrap, text="", width=112, height=26, corner_radius=4,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            command=self._chat_jump_latest)

        self._refresh_chat_ui()

    def _chat_tick(self):
        try:
            self._retry_chat_thumb()
            self._retry_chat_inline()
            self._chat_heal_tick += 1
            if self._chat_heal_tick % 3 == 0:
                self._heal_chat_async()
            if self._chat_heal_tick % 2 == 0:
                self._update_online_label()
            self._refresh_chat_ui()
        finally:
            self.root.after(1500, self._chat_tick)

    def _heal_chat_async(self):
        """自愈要 os.listdir 工作目录，缺文件时还会整份重写聊天记录。放在 Tk 主线程
        上跑，文件一多就会周期性顿一下；丢到后台线程，结果只改数据不碰控件。"""
        if self._chat_heal_busy:
            return
        self._chat_heal_busy = True

        def _worker():
            try:
                app_state._heal_chat_file_refs()
            except Exception as e:
                logger.append(f"聊天文件自愈异常: {e}", "WARN")
            finally:
                self._chat_heal_busy = False

        threading.Thread(target=_worker, daemon=True).start()

    def _refresh_chat_ui(self):
        msgs = app_state.chat_messages
        cur_key = (msgs[-1]["id"] if msgs else 0, app_state.chat_revision,
                   self._chat_pending_seq, len(self._chat_pending))
        if cur_key == getattr(self, "_chat_last_key", None):
            return
        self._chat_last_key = cur_key
        self._sync_chat_view()

    def _sync_chat_view(self):
        """按渲染项的 key 增量更新：已有的复用、缺的补上、多的删掉。
        整表重建会让缩略图重复解码、滚动位置抖动，长会话下尤其明显。"""
        items = self._chat_render_items(app_state.chat_messages)
        widgets = self._chat_widgets
        pack_opts = self._chat_pack
        old_order = list(self._chat_order)

        stick, top_px, total_before = self._chat_capture_scroll()

        wanted = {it["key"] for it in items}
        for key in list(widgets):
            if key in wanted:
                continue
            w = widgets.pop(key)
            pack_opts.pop(key, None)
            self._chat_sig.pop(key, None)
            self._unregister_toggle_widget(w)
            try:
                w.destroy()
            except Exception:
                pass

        created = False
        for it in items:
            key = it["key"]
            sig = it.get("sig")
            w = widgets.get(key)
            if w is not None:
                if sig is None or self._chat_sig.get(key) == sig:
                    continue
                updater = getattr(w, "_update_sig", None)
                if updater is not None:
                    self._chat_sig[key] = sig
                    try:
                        updater(it["group"])
                        continue
                    except Exception as e:
                        logger.append(f"更新纸条失败: {e}", "ERROR")
                widgets.pop(key, None)
                pack_opts.pop(key, None)
                self._chat_sig.pop(key, None)
                self._unregister_toggle_widget(w)
                try:
                    w.destroy()
                except Exception:
                    pass
            try:
                widget, opts = self._create_chat_item(it)
            except Exception as e:
                logger.append(f"渲染纸条失败: {e}", "ERROR")
                continue
            widgets[key] = widget
            pack_opts[key] = opts
            if sig is not None:
                self._chat_sig[key] = sig
            created = True

        new_order = [it["key"] for it in items]
        if created or new_order != old_order:
            append_only = bool(old_order) and new_order[:len(old_order)] == old_order
            if append_only:
                for key in new_order[len(old_order):]:
                    w = widgets.get(key)
                    if w is None:
                        continue
                    try:
                        w.pack(**pack_opts[key])
                    except Exception:
                        pass
            else:
                # 顺序在中间发生变化（展开/折叠/删除中间项）时，对已 pack 的控件再次
                # pack 不会改变它们的顺序，新建控件会落在末尾。必须先 forget 再按新
                # 顺序逐个 pack，才能让展开的批次原地出现而不是跳到最底部。
                for key in new_order:
                    w = widgets.get(key)
                    if w is None:
                        continue
                    try:
                        w.pack_forget()
                        w.pack(**pack_opts[key])
                    except Exception:
                        pass
        self._chat_order = new_order

        self._chat_restore_scroll(stick, top_px, total_before)

    def _chat_capture_scroll(self):
        """返回 (是否贴底, 视口顶部在 canvas 内容坐标系中的绝对像素, 内容总高)。
        展开/折叠会改变内容总高度，按像素锚定才能让上方内容纹丝不动。"""
        try:
            canvas = self._chat_scroll._parent_canvas
            self._chat_sync_scrollregion(canvas)
            first, last = canvas.yview()
            stick = last >= 0.999
            region = canvas.bbox("all")
            total_h = (region[3] - region[1]) if region else 1
            return stick, (first * total_h if total_h > 0 else 0), total_h
        except Exception:
            return True, 0, 0

    def _chat_sync_scrollregion(self, canvas):
        """CTkScrollableFrame 只在自身 <Configure> 里更新 scrollregion，而展开/折叠只改
        卡片内部控件、不改外框尺寸，这个事件可能压根不触发。不同步就会拿旧的总高算
        比例：收起后视口停在收缩前的位置（已在内容之外），只能手动往上拉。"""
        try:
            canvas.update_idletasks()
            canvas.configure(scrollregion=canvas.bbox("all"))
        except Exception:
            pass

    def _chat_restore_scroll(self, stick, top_px, total_before=None):
        try:
            canvas = self._chat_scroll._parent_canvas
            self._chat_sync_scrollregion(canvas)
            region = canvas.bbox("all")
            total_h = (region[3] - region[1]) if region else 1
            # 内容总高没变就不必动视口：发送多文件时每完成一个都会走一轮同步，
            # 每轮都 moveto 一次就是肉眼可见的闪。
            if total_before is not None and total_h == total_before:
                return
            if stick:
                canvas.yview_moveto(1.0)
            elif total_h > 0:
                canvas.yview_moveto(min(1.0, max(0.0, top_px / total_h)))
        except Exception:
            pass

    def _unregister_toggle_widget(self, w):
        kind = getattr(w, "_chat_toggle_kind", None)
        tid = getattr(w, "_chat_toggle_id", None)
        if kind == "batch" and self._chat_batch_widget.get(tid) is w:
            self._chat_batch_widget.pop(tid, None)
        elif kind == "text" and self._chat_text_widget.get(tid) is w:
            self._chat_text_widget.pop(tid, None)

    def _chat_scroll_to_bottom(self, event=None):
        """首次打开聊天页时滚到最后一条。
        after_idle / Configure 触发时窗口可能尚未映射，canvas 高度还是默认值 1，
        此时 yview_moveto 是空操作。必须等 canvas 拿到真实高度再滚，并在未就绪时
        保留 _chat_initial_scrolled=False 让后续 Configure / 重试有机会补滚。"""
        if self._chat_initial_scrolled:
            return
        try:
            canvas = self._chat_scroll._parent_canvas
            canvas.update_idletasks()
            if canvas.winfo_height() <= 1:
                self._chat_scroll_retry = getattr(self, "_chat_scroll_retry", 0) + 1
                if self._chat_scroll_retry <= 40:
                    self.root.after(50, self._chat_scroll_to_bottom)
                return
            self._chat_scroll_retry = 0
            self._chat_pinned = True
            canvas.configure(scrollregion=canvas.bbox("all"))
            canvas.yview_moveto(1.0)
            self._chat_initial_scrolled = True
        except Exception:
            pass

    def _chat_on_yscroll(self, first, last):
        try:
            self._chat_scroll._scrollbar.set(first, last)
        except Exception:
            pass
        try:
            self._chat_track_pin(first, last)
            # 贴底时清掉计数：用户手动滚到底，或点浮标跳转，都走这里统一收口。
            if float(last) >= 0.999 and self._chat_pin_count:
                self._chat_pin_count = 0
            self._chat_update_pin()
        except Exception:
            pass

    def _chat_track_pin(self, first, last):
        """贴底是状态，不是一次动作。内容变高时 canvas 会拿新总高重算比例，last 立刻
        小于 1，但那不是用户上翻；只有视口顶端的绝对像素真的移动了才算用户滚动，
        否则一次图片回填就会把「贴底」关掉，后面再变高就没人补滚，视口停在假底部。"""
        try:
            region = str(self._chat_scroll._parent_canvas.cget("scrollregion")).split()
            total = float(region[3]) - float(region[1]) if len(region) == 4 else 0.0
        except Exception:
            total = 0.0
        origin = float(first) * total
        prev = getattr(self, "_chat_origin_px", None)
        self._chat_origin_px = origin
        if prev is None or abs(origin - prev) > 0.5:
            self._chat_pinned = float(last) >= 0.999

    def _chat_on_content_configure(self, event=None):
        """内容高度一变就补滚。scrollregion 由 CTkScrollableFrame 自己的 <Configure>
        回调刷新，而 Tk 的 Configure 要等事件循环投递：启动时（alpha=0 期间）标签还没
        画出真实高度，yview_moveto(1.0) 只能落在旧 region 的「假底部」；等 region 变大，
        滚动条滑块滑到接近底部，视口却停在上面，最后几条被裁掉，只能手动上下拉一次。
        图片回填、窗口缩放同理。贴底时每次高度变化都补滚，才和滚动条对齐。"""
        if not getattr(self, "_chat_pinned", False):
            return
        try:
            canvas = self._chat_scroll._parent_canvas
            canvas.configure(scrollregion=canvas.bbox("all"))
            canvas.yview_moveto(1.0)
        except Exception:
            pass

    def _chat_is_at_bottom(self):
        try:
            _first, last = self._chat_scroll._parent_canvas.yview()
            return last >= 0.999
        except Exception:
            return True

    def _chat_update_pin(self):
        btn = getattr(self, "_chat_pin_btn", None)
        if btn is None:
            return
        show = self._chat_pin_count > 0 and getattr(self, "_current_page", None) == "chat"
        text = f"{self._chat_pin_count} 条新消息 ↓" if show else ""
        # 滚动时 yscrollcommand 每帧都回调，状态没变就直接返回，避免重复重绘按钮。
        if show == getattr(self, "_chat_pin_shown", False) and \
                text == getattr(self, "_chat_pin_text", ""):
            return
        self._chat_pin_shown = show
        self._chat_pin_text = text
        try:
            if show:
                btn.configure(text=text, width=max(96, 14 * len(text)))
                btn.place(relx=1.0, rely=1.0, anchor="se", x=-24, y=-10)
                btn.lift()
            else:
                btn.place_forget()
        except Exception:
            pass

    def _chat_jump_latest(self):
        self._chat_pinned = True
        try:
            canvas = self._chat_scroll._parent_canvas
            self._chat_sync_scrollregion(canvas)
            canvas.yview_moveto(1.0)
        except Exception:
            pass
        self._chat_pin_count = 0
        self._chat_update_pin()

    def _create_chat_item(self, item):
        if item["kind"] == "hint":
            return self._render_chat_hint(item["label"])
        if item["kind"] == "sep":
            return self._render_chat_time_sep(item["label"])
        if item["kind"] == "files":
            return self._render_chat_files_card(item["group"])
        return self._render_chat_bubble(
            item["msg"], head=item.get("head", True), expanded=item.get("expanded", False))

    def _render_chat_hint(self, label):
        row = _LayoutFrame(self._chat_scroll, self.CHAT_BG)
        ctk.CTkLabel(
            row, text=label, text_color=self.TEXT_SECONDARY, justify="center",
            font=ctk.CTkFont(family="Segoe UI", size=12)).pack(pady=6)
        opts = {"fill": tk.X, "pady": (8, 0)}
        row.pack(**opts)
        return row, opts

    def _render_chat_time_sep(self, label):
        row = _LayoutFrame(self._chat_scroll, self.CHAT_BG)
        pill = ctk.CTkFrame(row, fg_color=("#e0e0e0", "#333333"), corner_radius=6)
        pill.pack()
        ctk.CTkLabel(
            pill, text=label, text_color=self.TEXT_SECONDARY,
            font=ctk.CTkFont(family="Segoe UI", size=10)).pack(padx=10, pady=2)
        opts = {"fill": tk.X, "pady": (6, 2)}
        row.pack(**opts)
        return row, opts

    def _chat_render_items(self, msgs):
        """把消息列表翻译成渲染项：时间分隔条 + 文件卡片 + 文本气泡。
        批次卡片 key 只绑批次号，行数/状态变化走卡片自身的原地更新；展开/折叠是
        运行时态，由卡片自身切换显隐。两者都不销毁重建，避免整片聊天区重排。"""
        items = []
        batch_items = {}
        pending_groups = self._pending_chat_groups()
        pending_batches = {g["batch"] for g in pending_groups}
        prev_ts = None
        for group in self._group_chat(msgs):
            first = group["msgs"][0]
            ts = _chat_ts(first)
            if ts is not None and (prev_ts is None or ts - prev_ts >= _CHAT_TIME_SEP_GAP):
                items.append({
                    "kind": "sep", "key": f"sep:{ts}",
                    "label": _chat_time_label(first.get("time") or "")})
            last_ts = _chat_ts(group["msgs"][-1])
            if last_ts is not None:
                prev_ts = last_ts
            # 多文件批次在发送途中会先落库 1 条，此时也必须继续用批次卡片渲染，
            # 否则它会先退化成单文件气泡、等第 2 条落库再变回卡片，来回重建。
            if group["kind"] == "files" and (len(group["msgs"]) > 1
                                             or group["batch"] in pending_batches):
                batch = group["batch"] or f"@{group['msgs'][0].get('id')}"
                item = {"kind": "files", "key": f"f:{batch}", "group": group,
                        "sig": _chat_batch_sig(group["msgs"])}
                items.append(item)
                batch_items[batch] = item
                continue
            for idx, m in enumerate(group["msgs"]):
                f = m.get("file") if isinstance(m.get("file"), dict) else None
                expanded = m["id"] in self._chat_expanded_texts
                # head 决定这一行带不带头像与发送者信息。删掉组里的第一条后，原来的
                # 第二条会变成 head，key 里必须带上它，否则控件不会重建、头像会缺一块。
                items.append({
                    "kind": "text",
                    "key": (f"m:{m['id']}:{int(bool(f and f.get('deleted')))}"
                            f":{int(bool(f and f.get('error')))}:{int(idx == 0)}"),
                    "msg": m, "head": idx == 0, "expanded": expanded})
        for group in pending_groups:
            first_pid = group["msgs"][0]["pid"]
            batch = group["batch"]
            target = batch_items.get(batch)
            if target is not None:
                target["group"]["msgs"].extend(group["msgs"])
                target["sig"] = _chat_batch_sig(target["group"]["msgs"])
                continue
            # 发送中的卡片也要按同一规则出时间分隔条，否则首批落库时会凭空多出
            # 一条分隔条插在卡片上方，把整片聊天区挤成重排。
            ts = _chat_ts(group["msgs"][0])
            if ts is not None and (prev_ts is None or ts - prev_ts >= _CHAT_TIME_SEP_GAP):
                items.append({
                    "kind": "sep", "key": f"sep:{ts}",
                    "label": _chat_time_label(group["msgs"][0].get("time") or "")})
            last_ts = _chat_ts(group["msgs"][-1])
            if last_ts is not None:
                prev_ts = last_ts
            if len(group["msgs"]) == 1:
                items.append({
                    "kind": "text",
                    "key": f"p:{first_pid}",
                    "msg": group["msgs"][0], "head": True, "expanded": False})
                continue
            item = {"kind": "files", "key": f"f:{batch}", "group": group,
                    "sig": _chat_batch_sig(group["msgs"])}
            items.append(item)
            batch_items[batch] = item
        if not items:
            items.append({
                "kind": "hint", "key": "hint:empty",
                "label": "还没有纸条\n拖文件到这里，或在下方输入文字后按回车"})
        return items

    def _pending_chat_groups(self):
        """发送中的文件只活在内存里：卡片先出现，成功即消失，失败才落成带原因的记录。"""
        groups = []
        for pid, p in list(self._chat_pending.items()):
            if p.get("silent"):
                continue
            msg = {
                "id": 0, "pid": pid, "direction": "out", "time": p["time"],
                "file": {"name": p["name"], "size": p["size"],
                         "batch": p["batch"], "pending": True},
            }
            if groups and groups[-1]["batch"] == p["batch"]:
                groups[-1]["msgs"].append(msg)
            else:
                groups.append({"kind": "files", "batch": p["batch"], "msgs": [msg]})
        return groups

    def _group_chat(self, msgs):
        """相邻 + 同批次的文件合成一张卡片；同一发送方、间隔不超过 3 分钟的连续文本合成一组。
        分组按发送方身份（主机 / 设备 IP）而不是单纯方向，否则两个设备会挤进同一组共用一个头像。
        存储层仍是一条消息一条记录：增量轮询按 id 下发，合并存储会让后追加的消息拿不到新 id。"""
        groups = []
        for m in msgs:
            f = m.get("file")
            ts = _chat_ts(m)
            skey = _chat_sender_key(m)
            if not isinstance(f, dict):
                last = groups[-1] if groups else None
                if (last is not None and last["kind"] == "text"
                        and last["sender"] == skey
                        and ts is not None and last["last_ts"] is not None
                        and 0 <= ts - last["last_ts"] <= _CHAT_GROUP_GAP):
                    last["msgs"].append(m)
                    last["last_ts"] = ts
                    continue
                groups.append({"kind": "text", "sender": skey, "msgs": [m], "last_ts": ts})
                continue
            batch = f.get("batch") or ""
            if batch and groups and groups[-1]["kind"] == "files" and groups[-1]["batch"] == batch:
                groups[-1]["msgs"].append(m)
                continue
            groups.append({"kind": "files", "batch": batch, "msgs": [m]})
        return groups

    def _chat_sender_name(self, m: dict) -> str:
        if m.get("direction") == "out":
            return app_state.config.host_display_name or "我"
        sender = (m.get("sender") or "").strip()
        return app_state.devices.name(sender) or sender or "未知设备"

    def _remember_chat_avatar(self, key, img):
        if len(self._chat_avatar_cache) >= _CHAT_AVATAR_CACHE_LIMIT:
            self._chat_avatar_cache.pop(next(iter(self._chat_avatar_cache)))
        self._chat_avatar_cache[key] = img
        return img

    def _make_chat_avatar(self, pil):
        return ctk.CTkImage(light_image=pil, dark_image=pil,
                            size=(_CHAT_AVATAR_SIZE, _CHAT_AVATAR_SIZE))

    def _chat_avatar_image(self, m: dict):
        if m.get("direction") == "out":
            kind = "host"
            path = app_state.config.host_avatar_path()
            name = app_state.config.host_display_name or "我"
        else:
            kind = "dev"
            sender = (m.get("sender") or "").strip()
            path = app_state.devices.avatar_path(sender) if sender else None
            name = self._chat_sender_name(m)
        if path is not None:
            try:
                st = os.stat(path)
                key = (kind, str(path), st.st_mtime, st.st_size)
                cached = self._chat_avatar_cache.get(key)
                if cached is None:
                    cached = self._remember_chat_avatar(
                        key, self._make_chat_avatar(_make_photo_avatar_pil(path)))
                return cached
            except Exception:
                pass
        id_key = "host" if kind == "host" else ((m.get("sender") or "").strip() or "?")
        # 主机的默认头像可换动物和底色，缓存 key 必须带上这两个值，
        # 否则换了头像但缓存命中旧图，聊天里要等重启才变。设备端同理，值取自 devices.json。
        if kind == "host":
            art_file, color = _host_default_avatar_file(), _host_default_avatar_color()
        elif id_key != "?":
            art_file, color = app_state.devices.style(id_key)
        else:
            art_file, color = "", ""
        key = ("default", id_key, art_file, color)
        cached = self._chat_avatar_cache.get(key)
        if cached is None:
            cached = self._remember_chat_avatar(
                key, self._make_chat_avatar(
                    _make_default_avatar_pil(name, id_key, art_file=art_file, color=color)))
        return cached

    def _pack_chat_avatar(self, row, m: dict, out: bool, head: bool):
        """头像放在气泡外侧（in 左 / out 右）。仅组首条显示头像，其余留同宽透明占位，
        让连续消息的气泡左/右边界对齐，不会因为没头像而顶到边上。"""
        if head:
            img = self._chat_avatar_image(m)
            widget = ctk.CTkLabel(row, image=img, text="", fg_color="transparent",
                                  cursor="hand2")
            widget.image = img
            peer = "" if out else (m.get("sender") or "").strip()
            widget.bind("<Button-1>",
                        lambda e, p=peer, h=out: self._show_peer_card(p, h))
        else:
            widget = _LayoutFrame(
                row, self.CHAT_BG, width=_CHAT_AVATAR_SIZE, height=_CHAT_AVATAR_SIZE)
            widget.pack_propagate(False)
        widget.pack(side=tk.RIGHT if out else tk.LEFT, anchor="n")
        return widget

    def _clear_chat_avatar_cache(self):
        self._chat_avatar_cache.clear()

    def _peer_card_avatar(self, ip: str, host: bool, name: str):
        """卡片头像与聊天里那个头像同源：自定义图优先，其次预设/底色，最后 IP 哈希。"""
        try:
            if host:
                path = app_state.config.host_avatar_path()
                if path is not None:
                    return _make_photo_avatar_pil(path, size=64)
                return _make_default_avatar_pil(
                    name or "我", "host", size=64,
                    art_file=_host_default_avatar_file(),
                    color=_host_default_avatar_color())
            path = app_state.devices.avatar_path(ip)
            if path is not None:
                return _make_photo_avatar_pil(path, size=64)
            art_file, color = app_state.devices.style(ip)
            return _make_default_avatar_pil(
                name or ip or "?", ip or "?", size=64, art_file=art_file, color=color)
        except Exception:
            return _make_default_avatar_pil(name or "?", ip or "?", size=64)

    def _hide_peer_card(self, force: bool = False):
        win = getattr(self, "_peer_card", None)
        if win is None:
            return
        # 打开卡片的那次点击同样会走到窗口级绑定，给个短窗口挡一下，免得「点开即关」。
        if not force and time.time() - getattr(self, "_peer_card_at", 0.0) < 0.25:
            return
        self._peer_card = None
        try:
            win.destroy()
        except Exception:
            pass

    def _show_peer_card(self, ip: str = "", host: bool = False):
        """点头像看这台设备是谁：昵称、IP、在线状态、聊过多少条。"""
        self._hide_peer_card(force=True)
        try:
            info = _host_info_payload() if host else _device_info_payload(ip)
        except Exception as e:
            logger.append(f"读取设备详情失败: {e}", "WARN")
            return
        name = (info.get("name") or "").strip() or ("我" if host else (ip or "未知设备"))
        win = tk.Toplevel(self.root)
        win.wm_overrideredirect(True)
        try:
            win.attributes("-topmost", True)
        except Exception:
            pass
        panel = ctk.CTkFrame(
            win, fg_color=self.BG_CARD, corner_radius=6, border_width=1,
            border_color=("#e5e5e5", "#404040"))
        panel.pack()
        body = ctk.CTkFrame(panel, fg_color="transparent")
        body.pack(fill="x", padx=12, pady=(12, 8))
        pil = self._peer_card_avatar(ip, host, name)
        img = ctk.CTkImage(light_image=pil, dark_image=pil, size=(44, 44))
        ctk.CTkLabel(body, image=img, text="").pack(side="left", padx=(0, 10))
        texts = ctk.CTkFrame(body, fg_color="transparent")
        texts.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(
            texts, text=name, anchor="w",
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            text_color=self.TEXT_PRIMARY).pack(anchor="w")
        ctk.CTkLabel(
            texts, text=self._peer_status_text(info), anchor="w",
            font=ctk.CTkFont(family="Segoe UI", size=10),
            text_color=self.TEXT_SECONDARY).pack(anchor="w", pady=(2, 0))
        rows = ctk.CTkFrame(panel, fg_color="transparent")
        rows.pack(fill="x", padx=12, pady=(0, 10))
        self._peer_card_row(rows, "IP", info.get("ip") or "—")
        msgs = info.get("messages")
        self._peer_card_row(rows, "消息", "—" if msgs is None else f"{msgs} 条")
        win.update_idletasks()
        try:
            x = self.root.winfo_pointerx() + 14
            y = self.root.winfo_pointery() + 14
        except Exception:
            x = y = 200
        w, h = win.winfo_reqwidth(), win.winfo_reqheight()
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        x = max(8, min(x, sw - w - 8))
        y = max(8, min(y, sh - h - 8))
        win.geometry(f"+{x}+{y}")
        self._peer_card = win
        self._peer_card_at = time.time()
        self._bind_peer_card_dismiss()

    def _bind_peer_card_dismiss(self):
        """点主窗口里任意地方都收起卡片。

        必须用 <Button-1> 并且绑在主窗口的窗口层（bindtags 里的 "."）：CustomTkinter
        在 "all" 层注册过 <Button-1>（点一下给控件设焦点），同一层只跑最具体的那条
        绑定，bind_all("<ButtonPress>") 因此被压掉，实测点了没反应。
        """
        if getattr(self, "_peer_card_bound", False):
            return
        self._peer_card_bound = True
        self.root.bind("<Button-1>", lambda e: self._hide_peer_card(), add="+")
        self.root.bind("<MouseWheel>", lambda e: self._hide_peer_card(), add="+")
        # 点程序外部时 Tk 收不到 <Button-1>（事件进了别的进程），只有焦点离开能感知到。
        self.root.bind("<FocusOut>", self._on_peer_card_focus_out, add="+")

    def _on_peer_card_focus_out(self, event=None):
        # 焦点刚切换时 focus_get 可能还没指向新窗口，延到下一轮事件再判断。
        self.root.after(0, self._peer_card_focus_check)

    def _peer_card_focus_check(self):
        win = getattr(self, "_peer_card", None)
        if win is None:
            return
        try:
            focused = self.root.focus_get()
        except Exception:
            focused = None
        if focused is not None:
            try:
                # 卡片是 overrideredirect 窗口，点它会把焦点抢过去，这不算离开。
                if focused.winfo_toplevel() is win:
                    return
            except Exception:
                pass
        self._hide_peer_card()

    def _peer_card_row(self, parent, label: str, value: str):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", pady=1)
        ctk.CTkLabel(
            row, text=label, width=32, anchor="w",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=self.TEXT_SECONDARY).pack(side="left")
        ctk.CTkLabel(
            row, text=value, anchor="w",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=self.TEXT_PRIMARY).pack(side="left")

    @staticmethod
    def _peer_status_text(info: dict) -> str:
        if info.get("online"):
            return "在线"
        last = float(info.get("last_seen") or 0)
        if not last:
            return "离线"
        gap = max(0, int(time.time() - last))
        if gap < 60:
            return "刚刚活跃"
        if gap < 3600:
            return f"{gap // 60} 分钟前活跃"
        if gap < 86400:
            return f"{gap // 3600} 小时前活跃"
        return "离线"

    def _force_rebuild_chat(self):
        """主机名字/头像变更后渲染项 key 不变，增量同步不会重建控件；这里清空全部重画。"""
        self._hide_peer_card(force=True)
        for w in self._chat_widgets.values():
            try:
                w.destroy()
            except Exception:
                pass
        self._chat_widgets.clear()
        self._chat_pack.clear()
        self._chat_order.clear()
        self._chat_sig.clear()
        self._chat_batch_widget.clear()
        self._chat_text_widget.clear()
        self._chat_last_key = None
        self._clear_chat_avatar_cache()
        self._sync_chat_view()

    def _on_host_name_changed(self):
        app_state.config.host_display_name = self.host_name_var.get()
        self._refresh_host_avatar_preview()
        self._force_rebuild_chat()

    def _refresh_host_avatar_preview(self):
        path = app_state.config.host_avatar_path()
        try:
            if path is not None:
                pil = _make_photo_avatar_pil(path, size=112)
            else:
                pil = _make_default_avatar_pil(
                    app_state.config.host_display_name or "我", "host", size=112,
                    art_file=_host_default_avatar_file(),
                    color=_host_default_avatar_color())
        except Exception:
            pil = _make_default_avatar_pil(
                app_state.config.host_display_name or "我", "host", size=112)
        img = ctk.CTkImage(light_image=pil, dark_image=pil, size=(56, 56))
        try:
            self._host_avatar_preview.configure(image=img, text="")
            self._host_avatar_preview.image = img
        except Exception:
            pass
        # 只有已经偏离「哈希默认」时「恢复默认」才有意义，置灰比点了没反应更好懂
        try:
            customized = (path is not None or app_state.config.host_avatar_preset
                          or app_state.config.host_avatar_bg)
            self.host_avatar_reset_btn.configure(
                state="normal" if customized else "disabled")
        except Exception:
            pass

    def _choose_host_avatar(self):
        """选头像弹窗：默认动物网格 + 底色，自定义图片另走裁切。
        底色只作用于默认动物；上传的图片直接按裁切结果使用，不合成底色。"""
        draft = {
            "file": _host_default_avatar_file(),
            "color": _host_default_avatar_color(),
            "changed": False,
        }
        result = {"ok": False}

        win = ctk.CTkToplevel(self.root)
        win.title("选择头像")
        win.resizable(False, False)
        win.transient(self.root)
        win.grab_set()

        wrap = ctk.CTkFrame(win, fg_color="transparent")
        wrap.pack(fill="both", expand=True, padx=14, pady=14)
        ctk.CTkLabel(
            wrap, text="选择头像", anchor="w",
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            text_color=self.TEXT_PRIMARY,
        ).pack(fill="x")

        cells = {}
        grid = ctk.CTkFrame(wrap, fg_color="transparent")
        grid.pack(pady=(8, 0))
        for i, art_file in enumerate(_DEFAULT_AVATAR_FILES):
            btn = ctk.CTkButton(
                grid, text="", image=_avatar_art_photo(art_file, 30),
                width=44, height=44, corner_radius=4,
                fg_color=draft["color"], hover_color=draft["color"],
                border_width=0, border_color=self.ACCENT_COLOR,
                command=lambda f=art_file: select_art(f))
            btn.grid(row=i // 6, column=i % 6, padx=3, pady=3)
            cells[art_file] = btn

        swatches = {}
        color_row = ctk.CTkFrame(wrap, fg_color="transparent")
        color_row.pack(pady=(8, 0))
        for color in _CHAT_AVATAR_COLORS:
            btn = ctk.CTkButton(
                color_row, text="", width=22, height=22, corner_radius=4,
                fg_color=color, hover_color=color,
                border_width=0, border_color=self.TEXT_PRIMARY,
                command=lambda c=color: select_color(c))
            btn.pack(side="left", padx=3)
            swatches[color] = btn

        ctk.CTkLabel(
            wrap,
            text=("当前使用自定义图片；点选动物或底色将替换它" if app_state.config.host_avatar_path()
                  else "点选动物后可用下方底色；上传图片则直接按裁切结果使用"),
            anchor="w", font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=self.TEXT_SECONDARY,
        ).pack(fill="x", pady=(8, 0))

        def refresh_cells():
            for name, btn in cells.items():
                btn.configure(fg_color=draft["color"], hover_color=draft["color"],
                              border_width=2 if name == draft["file"] else 0)

        def refresh_swatches():
            for color, btn in swatches.items():
                btn.configure(border_width=2 if color == draft["color"] else 0)

        def select_art(art_file):
            draft["file"] = art_file
            draft["changed"] = True
            refresh_cells()

        def select_color(color):
            draft["color"] = color
            draft["changed"] = True
            refresh_cells()
            refresh_swatches()

        def on_custom():
            # 自定义图片立即落盘并刷新，弹窗随即可关闭，不必再走「确定」
            if self._pick_host_avatar():
                win.destroy()
                return
            # 裁切窗里的 grab_set 会顶掉本弹窗的 grab，销毁后 Tk 不会自动恢复，
            # 不重新抢一次的话这个弹窗就变成非模态，能点穿到主窗口。
            try:
                win.grab_set()
            except Exception:
                pass

        def on_ok():
            result["ok"] = True
            win.destroy()

        btn_row = ctk.CTkFrame(wrap, fg_color="transparent")
        btn_row.pack(fill="x", pady=(12, 0))
        ctk.CTkButton(
            btn_row, text="自定义图片", width=88, height=28, corner_radius=4,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            fg_color=self.BTN_SECONDARY_BG, hover_color=self.BTN_SECONDARY_HOVER,
            text_color=self.TEXT_PRIMARY, command=on_custom,
        ).pack(side="left")
        ctk.CTkButton(
            btn_row, text="确定", width=72, height=28, corner_radius=4,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            fg_color=self.ACCENT_COLOR, hover_color=self.ACCENT_HOVER,
            text_color="#ffffff", command=on_ok,
        ).pack(side="right")
        ctk.CTkButton(
            btn_row, text="取消", width=72, height=28, corner_radius=4,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            fg_color=self.BTN_SECONDARY_BG, hover_color=self.BTN_SECONDARY_HOVER,
            text_color=self.TEXT_PRIMARY, command=win.destroy,
        ).pack(side="right", padx=(0, 8))

        refresh_cells()
        refresh_swatches()

        win.update_idletasks()
        w = win.winfo_reqwidth()
        h = win.winfo_reqheight()
        x = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - w) // 2)
        y = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - h) // 2)
        win.geometry(f"+{x}+{y}")
        win.lift()
        win.focus_force()
        win.wait_window()
        # 没动过任何格子就关掉时什么都不写：此时 draft 就是当前配置，
        # 写回去会白白删掉正在用的自定义图片。
        if not result["ok"] or not draft["changed"]:
            return

        # 选中的恰好就是哈希默认值时存空串，配置里不留「等于默认」的冗余值，
        # 「恢复默认」也能正确置灰。
        app_state.config.host_avatar_preset = (
            "" if draft["file"] == _default_avatar_file("host") else draft["file"])
        app_state.config.host_avatar_bg = (
            "" if draft["color"] == _avatar_color("host") else draft["color"])
        old = app_state.config.host_avatar_path()
        app_state.config.host_avatar = ""
        if old is not None:
            try:
                os.remove(old)
            except Exception:
                pass
        self._refresh_host_avatar_preview()
        self._force_rebuild_chat()

    def _pick_host_avatar(self) -> bool:
        from tkinter import filedialog
        path = filedialog.askopenfilename(
            title="选择头像图片",
            filetypes=[("图片文件", "*.png *.jpg *.jpeg *.gif *.bmp *.webp"),
                       ("所有文件", "*.*")])
        if not path:
            return False
        im = self._crop_avatar_dialog(path)
        if im is None:
            return False
        try:
            target_dir = _config_dir() / "avatars"
            target_dir.mkdir(parents=True, exist_ok=True)
            target = target_dir / "host_avatar.png"
            im.save(target, "PNG")
            app_state.config.host_avatar = str(target)
        except Exception as e:
            logger.append(f"设置头像失败: {e}", "ERROR")
            try:
                messagebox.showerror("设置头像失败", str(e))
            except Exception:
                pass
            return False
        self._refresh_host_avatar_preview()
        self._force_rebuild_chat()
        return True

    def _crop_avatar_dialog(self, path):
        """头像裁切：画布本身就是裁切框，拖动平移、滑块/滚轮缩放。

        返回裁好的 256×256 图；用户取消或读图失败返回 None。
        """
        from PIL import ImageTk
        try:
            src = _decode_image(path, (1600, 1600), mode="RGBA")
        except Exception as e:
            logger.append(f"读取头像失败: {e}", "ERROR")
            try:
                messagebox.showerror("设置头像失败", str(e))
            except Exception:
                pass
            return None

        side = 340
        st = {"img": src, "w": src.width, "h": src.height,
              "scale": 1.0, "min": 1.0, "max": 1.0,
              "ox": 0.0, "oy": 0.0, "vx": 0.0, "vy": 0.0,
              "prev": None, "pkx": 1.0, "pky": 1.0,
              "photo": None, "item": None}
        result = {"im": None}

        win = ctk.CTkToplevel(self.root)
        win.title("调整头像")
        win.resizable(False, False)
        win.transient(self.root)
        win.grab_set()

        wrap = ctk.CTkFrame(win, fg_color="transparent")
        wrap.pack(fill="both", expand=True, padx=14, pady=14)
        ctk.CTkLabel(
            wrap, text="调整头像", anchor="w",
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            text_color=self.TEXT_PRIMARY,
        ).pack(fill="x")

        canvas = tk.Canvas(wrap, width=side, height=side, highlightthickness=0,
                           bg="#111111", cursor="hand2")
        canvas.pack(pady=(10, 0))

        ctk.CTkLabel(
            wrap, text="拖动图片选择区域，滚轮或滑块缩放", anchor="w",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=self.TEXT_SECONDARY,
        ).pack(fill="x", pady=(8, 0))

        slider = ctk.CTkSlider(wrap, from_=0, to=100, height=16)
        slider.pack(fill="x", pady=(8, 0))

        pending = {"job": None}

        def render():
            s = st["scale"]
            st["ox"] = min(0.0, max(side - st["w"] * s, st["ox"]))
            st["oy"] = min(0.0, max(side - st["h"] * s, st["oy"]))
            # 只渲染裁切框内的可见区域：整图在 4 倍放大时有上千万像素，
            # 每帧整图重采样再建 PhotoImage 要几十毫秒，拖动必卡。
            x0 = max(0.0, -st["ox"] / s)
            y0 = max(0.0, -st["oy"] / s)
            x1 = min(float(st["w"]), (side - st["ox"]) / s)
            y1 = min(float(st["h"]), (side - st["oy"]) / s)
            # 缩小到 2 倍显示尺寸以上时改用预缩图采样：1600px 原图缩到 340px
            # 单帧要 30~45ms，从 680px 预缩图取样只要 9ms 左右。
            img = st["img"]
            kx = ky = 1.0
            if st["prev"] is not None and s <= st["min"] * 2:
                img = st["prev"]
                kx, ky = st["pkx"], st["pky"]
            bx0 = max(0, int(x0 * kx) - 1)
            by0 = max(0, int(y0 * ky) - 1)
            bx1 = min(img.width, int(x1 * kx) + 2)
            by1 = min(img.height, int(y1 * ky) + 2)
            st["vx"], st["vy"] = bx0 / kx, by0 / ky
            src_w = (bx1 - bx0) / kx
            src_h = (by1 - by0) / ky
            out_w = max(1, round(src_w * s))
            out_h = max(1, round(src_h * s))
            shrink = max(src_w / out_w, src_h / out_h)
            # 大幅缩小时 BOX 的均值采样比 BILINEAR 更干净且更快；放大时用 BILINEAR。
            method = Image.BOX if shrink > 1.8 else Image.BILINEAR
            disp = img.crop((bx0, by0, bx1, by1)).resize((out_w, out_h), method)
            st["photo"] = ImageTk.PhotoImage(disp)
            if st["item"] is None:
                st["item"] = canvas.create_image(0, 0, anchor="nw", image=st["photo"])
            else:
                canvas.itemconfigure(st["item"], image=st["photo"])
            canvas.coords(st["item"], st["ox"] + st["vx"] * s, st["oy"] + st["vy"] * s)

        def flush_render():
            pending["job"] = None
            try:
                render()
            except tk.TclError:
                pass

        def schedule_render():
            # 滑块 command 与滚轮会连发多次，合并成 16ms 一帧的重渲染。
            if pending["job"] is None:
                pending["job"] = win.after(16, flush_render)

        def stop_pending():
            if pending["job"] is not None:
                try:
                    win.after_cancel(pending["job"])
                except Exception:
                    pass
                pending["job"] = None

        def set_zoom(pct):
            try:
                pct = float(pct)
            except Exception:
                return
            target = st["min"] * (1 + 3 * pct / 100)
            old = st["scale"]
            if abs(target - old) < 1e-6:
                return
            cx = side / 2 - st["ox"]
            cy = side / 2 - st["oy"]
            st["scale"] = target
            st["ox"] = side / 2 - cx * (target / old)
            st["oy"] = side / 2 - cy * (target / old)
            schedule_render()

        def nudge(step):
            value = max(0.0, min(100.0, float(slider.get()) + step))
            slider.set(value)
            set_zoom(value)

        def on_wheel(event):
            nudge(6 if getattr(event, "delta", 0) > 0 else -6)

        drag = {"x": 0, "y": 0}

        def on_press(event):
            drag["x"], drag["y"] = event.x, event.y

        def on_move(event):
            st["ox"] += event.x - drag["x"]
            st["oy"] += event.y - drag["y"]
            drag["x"], drag["y"] = event.x, event.y
            schedule_render()

        def on_ok():
            stop_pending()
            s = st["scale"]
            # 拖动后立刻点确定时，节流的最后一帧可能还没执行，ox/oy 仍是未夹紧的原始值；
            # 这里按 render 同样的规则夹一次，保证导出与预览一致。
            st["ox"] = min(0.0, max(side - st["w"] * s, st["ox"]))
            st["oy"] = min(0.0, max(side - st["h"] * s, st["oy"]))
            result["im"] = _crop_square_pil(
                st["img"], -st["ox"] / s, -st["oy"] / s, side / s)
            win.destroy()

        def on_cancel():
            stop_pending()
            win.destroy()

        slider.configure(command=set_zoom)
        canvas.bind("<ButtonPress-1>", on_press)
        canvas.bind("<B1-Motion>", on_move)
        canvas.bind("<MouseWheel>", on_wheel)
        canvas.bind("<Button-4>", lambda e: nudge(6))
        canvas.bind("<Button-5>", lambda e: nudge(-6))
        win.protocol("WM_DELETE_WINDOW", on_cancel)

        btn_row = ctk.CTkFrame(wrap, fg_color="transparent")
        btn_row.pack(fill="x", pady=(12, 0))
        ctk.CTkButton(
            btn_row, text="确定", width=72, height=28, corner_radius=4,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            fg_color=self.ACCENT_COLOR, hover_color=self.ACCENT_HOVER,
            text_color="#ffffff", command=on_ok,
        ).pack(side="right")
        ctk.CTkButton(
            btn_row, text="取消", width=72, height=28, corner_radius=4,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            fg_color=self.BTN_SECONDARY_BG, hover_color=self.BTN_SECONDARY_HOVER,
            text_color=self.TEXT_PRIMARY, command=on_cancel,
        ).pack(side="right", padx=(0, 8))

        st["min"] = max(side / st["w"], side / st["h"])
        st["max"] = st["min"] * 4
        st["scale"] = st["min"]
        st["ox"] = (side - st["w"] * st["scale"]) / 2
        st["oy"] = (side - st["h"] * st["scale"]) / 2
        # CTkSlider 默认 value=50，会把滑块画在中间；初始 scale 对应 0%，必须显式归零。
        slider.set(0)
        # 预缩一张 2 倍显示尺寸的采样源：最小缩放时可见区覆盖整张原图，
        # 每帧重采样 1600px 原图要 30ms 以上，从 680px 预缩图取样只要 9ms。
        pw = min(st["w"], max(1, round(st["w"] * st["min"] * 2)))
        ph = min(st["h"], max(1, round(st["h"] * st["min"] * 2)))
        if pw < st["w"] or ph < st["h"]:
            st["prev"] = st["img"].resize((pw, ph), Image.BOX)
            st["pkx"], st["pky"] = pw / st["w"], ph / st["h"]
        render()

        win.update_idletasks()
        w = win.winfo_reqwidth()
        h = win.winfo_reqheight()
        x = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - w) // 2)
        y = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - h) // 2)
        win.geometry(f"+{x}+{y}")
        win.lift()
        win.focus_force()
        win.wait_window()
        return result["im"]

    def _clear_host_avatar(self):
        old = app_state.config.host_avatar_path()
        app_state.config.host_avatar = ""
        app_state.config.host_avatar_preset = ""
        app_state.config.host_avatar_bg = ""
        if old is not None:
            try:
                os.remove(old)
            except Exception:
                pass
        self._refresh_host_avatar_preview()
        self._force_rebuild_chat()

    def _make_file_bubble(self, parent, out):
        """创建等宽的文件卡片气泡：固定宽度由内部 1px 撑杆保证，高度随内容自适应。"""
        bubble = ctk.CTkFrame(
            parent, corner_radius=6, fg_color=self.BG_CARD,
            border_width=1, border_color=("#e5e5e5", "#404040"))
        bubble.pack(anchor="e" if out else "w")
        ctk.CTkFrame(bubble, width=_CHAT_FILE_BUBBLE_W, height=1,
                     fg_color=self.BG_CARD).pack(anchor="w")
        return bubble

    def _chat_meta_text(self, m):
        time_str = m.get("time") or ""
        short_time = (" · " + time_str[11:16]) if len(time_str) >= 16 else ""
        return self._chat_sender_name(m) + short_time

    def _render_chat_files_card(self, group):
        msgs = group["msgs"]
        out = msgs[0].get("direction") == "out"
        batch = group["batch"]
        holder = list(msgs)

        row = _LayoutFrame(self._chat_scroll, self.CHAT_BG)
        self._pack_chat_avatar(row, msgs[0], out, True)
        meta_anchor = "e" if out else "w"
        col = _LayoutFrame(row, self.CHAT_BG)
        col.pack(side=tk.RIGHT if out else tk.LEFT, padx=6)

        meta = ctk.CTkLabel(
            col, text=self._chat_meta_text(msgs[0]), anchor=meta_anchor,
            height=13, text_color=self.TEXT_SECONDARY,
            font=ctk.CTkFont(family="Segoe UI", size=10))
        meta.pack(anchor=meta_anchor, pady=(0, 2))

        bubble = self._make_file_bubble(col, out)

        body = _LayoutFrame(bubble, self.BG_CARD)
        body.pack(fill=tk.X)

        footer = _LayoutFrame(bubble, self.BG_CARD)
        footer.pack(fill=tk.X, padx=10, pady=(2, 8))
        summary = ctk.CTkLabel(
            footer, text="", anchor="e", text_color=self.TEXT_SECONDARY,
            font=ctk.CTkFont(family="Segoe UI", size=10))
        summary.pack(side=tk.RIGHT)

        expand_btn = ctk.CTkLabel(
            footer, text="展开…", anchor="w", cursor="hand2",
            text_color=self.ACCENT_COLOR,
            font=ctk.CTkFont(family="Segoe UI", size=11))
        expand_btn.bind("<Button-1>", lambda e, b=batch: self._toggle_chat_batch(b))
        collapse_btn = ctk.CTkLabel(
            footer, text="收起", anchor="w", cursor="hand2",
            text_color=self.ACCENT_COLOR,
            font=ctk.CTkFont(family="Segoe UI", size=11))
        collapse_btn.bind("<Button-1>", lambda e, b=batch: self._toggle_chat_batch(b))

        state = {"rows": [], "sigs": [], "packed": [], "btn_key": None}

        def _make_row(idx):
            m = holder[idx]
            w = self._render_chat_file_row(
                body, m["file"], pady=(6, 4) if idx == 0 else (0, 4),
                batch_msgs=holder, msg_id=m.get("id") or 0,
                retryable=out, pack=False)
            state["rows"][idx] = w
            state["sigs"][idx] = _chat_file_row_sig(m)
            return w

        def _pack_row(w, idx):
            try:
                w.pack(fill=tk.X, padx=10, pady=(6, 4) if idx == 0 else (0, 4))
            except Exception:
                pass

        def _layout():
            expanded = (batch in self._expanded_batches
                        or len(holder) <= _CHAT_GROUP_AUTO_EXPAND)
            count = len(holder) if expanded else min(len(holder), _CHAT_GROUP_AUTO_EXPAND)
            rows = state["rows"]
            visible = [rows[i] if rows[i] is not None else _make_row(i)
                       for i in range(count)]
            packed = state["packed"]
            # 只在可见集合真的变了才动 pack：每个文件完成都会走一轮 _layout，
            # 无条件 pack_forget + pack 会让整张卡片跟着抖。
            if visible != packed:
                if packed and visible[:len(packed)] == packed:
                    for idx in range(len(packed), len(visible)):
                        _pack_row(visible[idx], idx)
                else:
                    for w in packed:
                        try:
                            w.pack_forget()
                        except Exception:
                            pass
                    for idx, w in enumerate(visible):
                        _pack_row(w, idx)
                state["packed"] = visible
            total = sum(int((m.get("file") or {}).get("size") or 0) for m in holder)
            summary.configure(text=f"{len(holder)} 个文件 · {_human_size(total)}")
            btn_key = (expanded, len(holder))
            if state["btn_key"] == btn_key:
                return
            state["btn_key"] = btn_key
            if len(holder) <= _CHAT_GROUP_AUTO_EXPAND:
                for btn in (expand_btn, collapse_btn):
                    if btn.winfo_manager():
                        btn.pack_forget()
                return
            if expanded:
                if expand_btn.winfo_manager():
                    expand_btn.pack_forget()
                if not collapse_btn.winfo_manager():
                    collapse_btn.pack(side=tk.LEFT)
            else:
                if collapse_btn.winfo_manager():
                    collapse_btn.pack_forget()
                if not expand_btn.winfo_manager():
                    expand_btn.pack(side=tk.LEFT)

        def _refresh(new_msgs):
            holder[:] = list(new_msgs)
            new_sigs = [_chat_file_row_sig(m) for m in holder]
            rows, sigs = state["rows"], state["sigs"]
            while len(rows) < len(holder):
                rows.append(None)
                sigs.append(None)
            while len(rows) > len(holder):
                w = rows.pop()
                sigs.pop()
                if w is not None:
                    try:
                        w.destroy()
                    except Exception:
                        pass
            for idx, m in enumerate(holder):
                w = rows[idx]
                if w is None or sigs[idx] == new_sigs[idx]:
                    continue
                try:
                    w._update_file(m["file"], m.get("id") or 0)
                    sigs[idx] = new_sigs[idx]
                except Exception as e:
                    logger.append(f"更新文件行失败: {e}", "ERROR")
            meta.configure(text=self._chat_meta_text(holder[0]))
            _layout()

        row._update_expanded = lambda exp: _layout()
        row._update_sig = lambda g: _refresh(g["msgs"])
        row._chat_toggle_kind = "batch"
        row._chat_toggle_id = batch
        self._chat_batch_widget[batch] = row

        _refresh(msgs)
        opts = {"fill": tk.X, "pady": 3}
        row.pack(**opts)
        return row, opts

    def _toggle_chat_batch(self, batch):
        expanded = batch in self._expanded_batches
        if expanded:
            self._expanded_batches.discard(batch)
        else:
            self._expanded_batches.add(batch)
        w = self._chat_batch_widget.get(batch)
        if w is None or not w.winfo_exists():
            self._sync_chat_view()
            return
        stick, top_px, total_before = self._chat_capture_scroll()
        w._update_expanded(not expanded)
        self._chat_restore_scroll(stick, top_px, total_before)

    def _render_chat_file_row(self, parent, file_info, wraplength=_CHAT_FILE_NAME_W, pady=(0, 4),
                              batch_msgs=None, msg_id=0, retryable=False, pack=True):
        row = _LayoutFrame(parent, self.BG_CARD)
        if pack:
            row.pack(fill=tk.X, padx=10, pady=pady)
        thumb_box = ctk.CTkFrame(
            row, width=_CHAT_THUMB_SIZE, height=_CHAT_THUMB_SIZE, corner_radius=4,
            fg_color=_file_icon_color(file_info.get("name", "")))
        thumb_box.pack(side=tk.LEFT, padx=(0, 8))
        thumb_box.pack_propagate(False)
        holder = ctk.CTkLabel(
            thumb_box, text="", fg_color="transparent",
            text_color=("#ffffff", "#ffffff"),
            font=ctk.CTkFont(family="Segoe UI", size=9, weight="bold"))
        holder.pack(expand=True)

        info = _LayoutFrame(row, self.BG_CARD)
        info.pack(side=tk.LEFT, fill=tk.X, expand=True)
        name_label = ctk.CTkLabel(
            info, text="", anchor="w", justify="left",
            wraplength=wraplength, width=wraplength,
            text_color=self.TEXT_PRIMARY,
            font=ctk.CTkFont(family="Segoe UI", size=12))
        name_label.pack(anchor="w")
        size_label = ctk.CTkLabel(
            info, text="", anchor="w",
            text_color=self.TEXT_SECONDARY,
            font=ctk.CTkFont(family="Segoe UI", size=10))
        size_label.pack(anchor="w")

        parts = {"row": row, "thumb_box": thumb_box, "holder": holder,
                 "info": info, "name_label": name_label, "size_label": size_label,
                 "wraplength": wraplength, "batch_msgs": batch_msgs}
        row._chat_row_parts = parts
        self._apply_chat_file_row(parts, file_info, msg_id, retryable)
        # 发送中 → 已发送只是状态变化，原地改文案与菜单即可。整行销毁重建会让卡片
        # 重新排版，多文件发送时每个文件完成闪一次。
        row._update_file = lambda fi, mid: self._apply_chat_file_row(parts, fi, mid, retryable)
        return row

    def _apply_chat_file_row(self, parts, file_info, msg_id, retryable):
        name = file_info.get("name", "")
        deleted = bool(file_info.get("deleted"))
        error = str(file_info.get("error") or "")
        pending = bool(file_info.get("pending"))
        ext = Path(name).suffix.lower().lstrip(".")
        row = parts["row"]
        thumb_box = parts["thumb_box"]
        holder = parts["holder"]
        info = parts["info"]
        name_label = parts["name_label"]
        size_label = parts["size_label"]
        wraplength = parts["wraplength"]
        batch_msgs = parts["batch_msgs"]

        try:
            thumb_box.configure(fg_color=_file_icon_color(name))
            name_label.configure(text=_chat_display_name(name, wraplength))
            size_text = _human_size(file_info.get("size") or 0)
            if pending:
                size_text += " 发送中…"
            elif error:
                size_text += " 失败：" + error
            elif deleted:
                size_text += " 已删除"
            size_label.configure(text=size_text)
            if not deleted and not error and not pending and ("." + ext) in _CHAT_THUMB_EXTS:
                holder.configure(text="")
                self._load_chat_thumb(name, holder)
            else:
                # 缩略图可能已经挂上（文件随后被删除 / 改名成非图片），要显式清掉
                holder.configure(image="", text=(ext[:4].upper() or "FILE"))
                holder._chat_thumb_key = None
        except Exception as e:
            logger.append(f"更新文件行失败: {e}", "WARN")

        if pending:
            actions = []
        elif deleted:
            actions = [("复制文件名", lambda n=name: self._copy_chat_text(n)),
                       ("删除", [("删除这条消息",
                                 lambda i=msg_id: self._delete_chat_message(i))])]
        elif error:
            actions = [("复制文件名", lambda n=name: self._copy_chat_text(n)),
                       ("删除", [("删除这条消息",
                                 lambda i=msg_id: self._delete_chat_message(i))])]
            if retryable:
                actions.insert(
                    0, ("重试", lambda f=file_info, i=msg_id: self._retry_chat_file(f, i)))
        else:
            delete_items = [
                ("删除文件", lambda n=name: self._delete_chat_file(n)),
                ("删除这条消息", lambda i=msg_id: self._delete_chat_message(i)),
            ]
            actions = [
                ("打开所在文件夹", lambda n=name: self._open_chat_file_folder(n)),
                ("另存为", lambda n=name: self._save_chat_file_as(n)),
            ]
            if batch_msgs:
                # 批次还在追加，菜单文案按打开时的行数现算，不能在建行时就定死
                actions.append(
                    (lambda ms=batch_msgs: f"另存全部（{len(ms)} 个）",
                     lambda ms=batch_msgs: self._save_batch_files(ms)))
                # 22 个文件逐个删太折磨人；整批删除只算已落库的（发送中的还没记录可删）
                delete_items.append(
                    (lambda ms=batch_msgs: "删除这批消息（%d 个）"
                     % sum(1 for m in ms if m.get("id")),
                     lambda ms=batch_msgs: self._delete_chat_batch(ms)))
            actions.append(("复制文件", lambda n=name: self._copy_chat_file(n)))
            actions.append(("删除", delete_items))
        targets = [row, thumb_box, holder, info, name_label, size_label]
        clickable = not deleted and not error and not pending
        # CTk 控件的 bind 是 add=True，重复调用只会叠加回调；这一行会被原地改写
        # 很多次（发送中 → 已发送），不先解绑就会积累一串同名 handler：右键弹出
        # 多次菜单，旧闭包里还带着过期的 msg_id / file_info。
        for w in targets:
            try:
                w.unbind("<Button-1>")
                w.unbind("<Button-3>")
            except Exception:
                pass
            if not clickable:
                try:
                    w.configure(cursor="")
                except Exception:
                    pass
        if actions:
            self._bind_chat_menu(targets, actions)
        if clickable:
            # tkinter 的 bind 只作用于控件自身、不向父控件冒泡，必须逐个绑，
            # 否则点在图标或文件名上不会触发。
            self._bind_chat_click(targets, name)

    def _load_chat_thumb(self, name, label):
        # 同一张图可能在聊天里出现多次（发送时复用工作目录里的同名文件），卡片也可能
        # 在加载途中被重建。等待中的 label 统一按缓存 key 登记、加载完成后一起回填，
        # 否则后登记的那一行会永远停在图标底色上。
        path = self._chat_file_path(name)
        if not path:
            return
        try:
            st = os.stat(path)
        except OSError:
            return
        key = (path, st.st_mtime, st.st_size)
        # 同一行会被原地改写（发送中 → 已发送可能改了文件名），回填时按这个 key
        # 校验，避免旧的等待项把上一张图盖到已经换成别的内容的格子上。
        label._chat_thumb_key = key
        cached = self._chat_thumb_cache.get(key)
        if cached is not None:
            self._apply_chat_thumb(cached, label, key)
            return
        waiters = self._chat_thumb_waiters.setdefault(key, [])
        if label not in waiters:
            waiters.append(label)
        if key in self._chat_thumb_loading:
            return
        self._chat_thumb_loading.add(key)
        threading.Thread(target=self._chat_thumb_worker, args=(key,), daemon=True).start()

    def _chat_thumb_worker(self, key):
        try:
            pil = _decode_image(key[0], (_CHAT_THUMB_SIZE, _CHAT_THUMB_SIZE))
        except Exception as e:
            logger.append(f"缩略图加载失败 {os.path.basename(key[0])}: {e}", "WARN")
            self._chat_thumb_loading.discard(key)
            self._chat_thumb_waiters.pop(key, None)
            return
        try:
            self.root.after(0, self._finish_chat_thumb, key, pil)
        except Exception:
            # 事件循环尚未就绪时 after 会抛错，丢掉标记让 _retry_chat_thumb 重新拉起
            self._chat_thumb_loading.discard(key)

    def _finish_chat_thumb(self, key, pil):
        self._chat_thumb_loading.discard(key)
        try:
            img = ctk.CTkImage(light_image=pil, dark_image=pil,
                               size=(_CHAT_THUMB_SIZE, _CHAT_THUMB_SIZE))
        except Exception:
            self._chat_thumb_waiters.pop(key, None)
            return
        if len(self._chat_thumb_cache) >= _CHAT_THUMB_CACHE_LIMIT:
            self._chat_thumb_cache.pop(next(iter(self._chat_thumb_cache)))
        self._chat_thumb_cache[key] = img
        for label in self._chat_thumb_waiters.pop(key, []):
            self._apply_chat_thumb(img, label, key)

    def _apply_chat_thumb(self, img, label, key=None):
        try:
            if not label.winfo_exists():
                return
            if key is not None and getattr(label, "_chat_thumb_key", None) != key:
                return
            label.configure(image=img, text="")
        except Exception:
            pass

    def _retry_chat_thumb(self):
        for key in list(self._chat_thumb_waiters):
            alive = []
            for label in self._chat_thumb_waiters.get(key, []):
                try:
                    if label.winfo_exists():
                        alive.append(label)
                except Exception:
                    pass
            if not alive:
                self._chat_thumb_waiters.pop(key, None)
                continue
            self._chat_thumb_waiters[key] = alive
            if key in self._chat_thumb_loading or not os.path.exists(key[0]):
                continue
            self._chat_thumb_loading.add(key)
            threading.Thread(target=self._chat_thumb_worker, args=(key,), daemon=True).start()

    def _load_chat_inline(self, name, label):
        # 同一张图可能出现在多条消息里，也可能加载途中控件被重建：等待中的 label
        # 统一按文件名登记、加载完成后一起回填，否则后登记的那份会永远停在「加载中」。
        path = self._chat_file_path(name)
        if not path:
            return
        waiters = self._chat_inline_waiters.setdefault(name, [])
        if label not in waiters:
            waiters.append(label)
        self._start_chat_inline(name, path)

    def _start_chat_inline(self, name, path):
        labels = self._chat_inline_waiters.get(name)
        if not labels:
            return
        alive = []
        for label in labels:
            try:
                if label.winfo_exists():
                    alive.append(label)
            except Exception:
                pass
        if not alive:
            self._chat_inline_waiters.pop(name, None)
            return
        self._chat_inline_waiters[name] = alive
        try:
            st = os.stat(path)
        except OSError:
            return
        key = (path, st.st_mtime, st.st_size)
        cached = self._chat_inline_cache.get(key)
        if cached is not None:
            self._apply_chat_inline(name, cached)
            return
        if key in self._chat_inline_loading:
            return
        self._chat_inline_loading.add(key)
        threading.Thread(
            target=self._chat_inline_worker, args=(name, key), daemon=True).start()

    def _chat_inline_worker(self, name, key):
        try:
            pil = _decode_image(key[0], (_CHAT_INLINE_W, _CHAT_INLINE_H), radius=6)
        except Exception as e:
            self._chat_inline_loading.discard(key)
            try:
                logger.append(f"图片缩略图加载失败 {os.path.basename(key[0])}: {e}", "WARN")
            except Exception:
                pass
            return
        try:
            self.root.after(0, self._finish_chat_inline, name, key, pil)
        except Exception:
            # 事件循环尚未就绪时 after 会抛错，丢掉标记让 _retry_chat_inline 重新拉起
            self._chat_inline_loading.discard(key)

    def _finish_chat_inline(self, name, key, pil):
        self._chat_inline_loading.discard(key)
        try:
            img = ctk.CTkImage(light_image=pil, dark_image=pil, size=pil.size)
        except Exception:
            return
        if len(self._chat_inline_cache) >= _CHAT_THUMB_CACHE_LIMIT:
            self._chat_inline_cache.pop(next(iter(self._chat_inline_cache)))
        self._chat_inline_cache[key] = img
        self._apply_chat_inline(name, img)

    def _apply_chat_inline(self, name, img):
        # 内联图是异步加载的：首次滚动发生时图片可能还没回填，滚到的是「假底部」。
        # 回填会撑高内容、把真正的底部顶到视口下方。这里在回填前记录视口是否贴底，
        # 若是（含启动初始状态），布局完成后补滚一次到新底部；用户已手动上翻时不打扰。
        try:
            was_at_bottom = self._chat_scroll._parent_canvas.yview()[1] >= 0.999
        except Exception:
            was_at_bottom = True
        labels = self._chat_inline_waiters.pop(name, [])
        for label in labels:
            try:
                if label.winfo_exists():
                    label.configure(image=img, text="", fg_color="transparent")
            except Exception:
                pass
        if was_at_bottom and labels:
            self.root.after_idle(self._chat_stick_to_bottom)

    def _chat_stick_to_bottom(self):
        self._chat_pinned = True
        try:
            canvas = self._chat_scroll._parent_canvas
            canvas.update_idletasks()
            canvas.configure(scrollregion=canvas.bbox("all"))
            canvas.yview_moveto(1.0)
        except Exception:
            pass

    def _retry_chat_inline(self):
        for name in list(self._chat_inline_waiters):
            path = self._chat_file_path(name)
            if not path:
                self._chat_inline_waiters.pop(name, None)
                continue
            self._start_chat_inline(name, path)

    def _open_chat_preview(self, name):
        """缩略图点开就是大图预览，预览层贴在主窗口内容区上，不开新窗口。"""
        path = self._chat_file_path(name)
        if not path or not os.path.exists(path):
            self._chat_set_hint("文件已不存在")
            return
        self._show_chat_preview_shell(name)
        self._chat_preview_token += 1
        token = self._chat_preview_token
        threading.Thread(
            target=self._chat_preview_worker, args=(path, token), daemon=True).start()

    def _show_chat_preview_shell(self, name):
        self._close_chat_preview()
        overlay = ctk.CTkFrame(
            self.page_container, corner_radius=6,
            fg_color=("#1c1c1c", "#0d0d0d"))
        overlay.place(relx=0, rely=0, relwidth=1, relheight=1)
        overlay.lift()
        top = ctk.CTkFrame(overlay, fg_color="transparent")
        top.pack(fill=tk.X, padx=8, pady=(8, 0))
        ctk.CTkLabel(
            top, text=name, anchor="w", text_color="#e6e6e6",
            font=ctk.CTkFont(family="Segoe UI", size=12)).pack(side=tk.LEFT)
        ctk.CTkButton(
            top, text="关闭", width=56, height=26, corner_radius=4,
            fg_color="#ffffff", hover_color="#e8e8e8", text_color="#333333",
            font=ctk.CTkFont(family="Segoe UI", size=10),
            command=self._close_chat_preview).pack(side=tk.RIGHT)
        holder = ctk.CTkLabel(
            overlay, text="正在加载…", text_color="#9a9a9a",
            font=ctk.CTkFont(family="Segoe UI", size=11))
        holder.pack(expand=True)
        ctk.CTkLabel(
            overlay, text="点击空白处关闭", text_color="#7a7a7a",
            font=ctk.CTkFont(family="Segoe UI", size=10)).pack(pady=(0, 8))
        overlay.bind("<Button-1>", self._close_chat_preview)
        holder.bind("<Button-1>", self._close_chat_preview)
        overlay.bind("<Configure>", self._on_chat_preview_resize)
        self._chat_preview_overlay = overlay
        self._chat_preview_holder = holder
        self._chat_preview_pil = None
        self._chat_preview_image = None
        try:
            self.root.bind("<Escape>", self._close_chat_preview)
        except Exception:
            pass

    def _chat_preview_worker(self, path, token):
        try:
            pil = _decode_image(path)
        except Exception as e:
            try:
                self.root.after(0, self._chat_preview_failed, token, str(e))
            except Exception:
                pass
            return
        try:
            self.root.after(0, self._chat_preview_loaded, token, pil)
        except Exception:
            pass

    def _chat_preview_loaded(self, token, pil):
        if token != self._chat_preview_token or self._chat_preview_overlay is None:
            return
        self._chat_preview_pil = pil
        self._render_chat_preview_image()

    def _chat_preview_failed(self, token, error):
        if token != self._chat_preview_token or self._chat_preview_holder is None:
            return
        logger.append(f"预览图片失败: {error}", "ERROR")
        try:
            self._chat_preview_holder.configure(text="这张图打不开")
        except Exception:
            pass

    def _render_chat_preview_image(self):
        self._chat_preview_resize_job = None
        pil = self._chat_preview_pil
        overlay = self._chat_preview_overlay
        holder = self._chat_preview_holder
        if pil is None or overlay is None or holder is None:
            return
        try:
            box_w = overlay.winfo_width()
            box_h = overlay.winfo_height()
        except Exception:
            return
        if box_w < 60 or box_h < 100:
            self._chat_preview_resize_job = self.root.after(
                60, self._render_chat_preview_image)
            return
        avail_w = max(60, box_w - 32)
        avail_h = max(60, box_h - 92)
        scale = min(avail_w / pil.width, avail_h / pil.height, 1.0)
        size = (max(1, int(pil.width * scale)), max(1, int(pil.height * scale)))
        try:
            image = ctk.CTkImage(light_image=pil, dark_image=pil, size=size)
            holder.configure(image=image, text="")
            self._chat_preview_image = image
        except Exception:
            pass

    def _on_chat_preview_resize(self, event=None):
        if self._chat_preview_overlay is None:
            return
        if self._chat_preview_resize_job is not None:
            try:
                self.root.after_cancel(self._chat_preview_resize_job)
            except Exception:
                pass
        self._chat_preview_resize_job = self.root.after(
            120, self._render_chat_preview_image)

    def _close_chat_preview(self, event=None):
        try:
            self.root.unbind("<Escape>")
        except Exception:
            pass
        if self._chat_preview_resize_job is not None:
            try:
                self.root.after_cancel(self._chat_preview_resize_job)
            except Exception:
                pass
            self._chat_preview_resize_job = None
        self._chat_preview_token += 1
        self._chat_preview_pil = None
        self._chat_preview_image = None
        overlay = self._chat_preview_overlay
        self._chat_preview_overlay = None
        self._chat_preview_holder = None
        if overlay is not None:
            try:
                overlay.destroy()
            except Exception:
                pass

    def _save_batch_files(self, msgs):
        names = []
        for m in msgs:
            f = m.get("file")
            if not isinstance(f, dict) or not f.get("name") or f.get("deleted"):
                continue
            name = f["name"]
            path = self._chat_file_path(name)
            if path and os.path.exists(path) and name not in names:
                names.append(name)
        if not names:
            self._chat_set_hint("没有可另存的文件")
            return
        from tkinter import filedialog
        kw = {"title": "另存全部文件"}
        if app_state.config.last_save_dir:
            kw["initialdir"] = app_state.config.last_save_dir
        target = filedialog.askdirectory(**kw)
        if not target:
            return
        if os.path.normcase(os.path.abspath(target)) == \
                os.path.normcase(os.path.abspath(app_state.save_directory)):
            messagebox.showwarning("无法另存", "请选择工作目录以外的位置")
            return
        app_state.config.last_save_dir = target
        threading.Thread(target=self._save_batch_files_thread,
                         args=(names, target), daemon=True).start()

    def _save_batch_files_thread(self, names, target):
        done = 0
        failed = []
        total = len(names)
        for i, name in enumerate(names, 1):
            try:
                src = self._chat_file_path(name)
                if not src or not os.path.exists(src):
                    failed.append(name)
                    continue
                _, dst = _unique_filepath(target, name)
                shutil.copyfile(src, dst)
                done += 1
            except Exception as e:
                failed.append(name)
                logger.append(f"另存失败 ({name}): {e}", "ERROR")
        self.root.after(0, self._on_batch_saved, done, total, failed, target)

    def _on_batch_saved(self, done, total, failed, target):
        if done:
            logger.append(f"已另存 {done} 个文件到 {target}", "SUCCESS")
        if failed:
            messagebox.showerror("另存失败", "以下文件未能另存：\n" + "\n".join(failed[:10]))

    def _render_chat_bubble(self, m: dict, head: bool = True, expanded: bool = False):
        out = m.get("direction") == "out"
        text = m.get("text", "")
        file_info = m.get("file") if isinstance(m.get("file"), dict) else None
        row = _LayoutFrame(self._chat_scroll, self.CHAT_BG)
        self._pack_chat_avatar(row, m, out, head)
        meta_anchor = "e" if out else "w"
        col = _LayoutFrame(row, self.CHAT_BG)
        col.pack(side=tk.RIGHT if out else tk.LEFT, padx=6)
        time_str = m.get("time") or ""
        short_time = (" · " + time_str[11:16]) if len(time_str) >= 16 else ""
        meta = None
        if head:
            meta = ctk.CTkLabel(
                col, text=self._chat_sender_name(m) + short_time, anchor=meta_anchor,
                height=13, text_color=self.TEXT_SECONDARY,
                font=ctk.CTkFont(family="Segoe UI", size=10))
            meta.pack(anchor=meta_anchor, pady=(0, 2))
        opts = {"fill": tk.X, "pady": 3 if head else (0, 3)}

        if file_info:
            name = file_info.get("name", "")
            deleted = bool(file_info.get("deleted"))
            error = bool(file_info.get("error"))
            pending = bool(file_info.get("pending"))
            is_image = (not deleted and not error and not pending
                        and Path(name).suffix.lower() in _CHAT_THUMB_EXTS)
            if is_image:
                holder = ctk.CTkLabel(
                    col, text="图片加载中…",
                    text_color=self.TEXT_SECONDARY,
                    font=ctk.CTkFont(family="Segoe UI", size=10), cursor="hand2",
                    fg_color=("#e0e0e0", "#2c2c2c"), corner_radius=6)
                holder.pack(anchor=meta_anchor, padx=2, pady=(0, 2))
                holder.bind("<Button-1>", lambda e, n=name: self._chat_file_click(n))
                self._load_chat_inline(name, holder)
                self._bind_chat_menu(
                    [row, col, holder],
                    [("打开所在文件夹", lambda n=name: self._open_chat_file_folder(n)),
                     ("另存为", lambda n=name: self._save_chat_file_as(n)),
                     ("复制文件", lambda n=name: self._copy_chat_file(n)),
                     ("删除", [
                         ("删除文件", lambda n=name: self._delete_chat_file(n)),
                         ("删除这条消息",
                          lambda i=m.get("id") or 0: self._delete_chat_message(i))])])
            else:
                bubble = self._make_file_bubble(col, out)
                self._render_chat_file_row(
                    bubble, file_info, wraplength=_CHAT_FILE_NAME_W, pady=(6, 8),
                    msg_id=m.get("id") or 0, retryable=out)
            row.pack(**opts)
            return row, opts

        bubble = ctk.CTkFrame(
            col, corner_radius=6,
            fg_color=self.ACCENT_COLOR if out else self.BG_CARD)
        bubble.pack(anchor=meta_anchor)

        collapsed = (not expanded) and _chat_needs_collapse(text)
        shown = _chat_collapse_text(text) if collapsed else text
        txt = ctk.CTkLabel(
            bubble, text=shown, anchor="w", justify="left", wraplength=460,
            text_color="#ffffff" if out else self.TEXT_PRIMARY,
            font=ctk.CTkFont(family="Segoe UI", size=13))
        txt.pack(anchor="w", padx=10, pady=(6, 2 if _chat_needs_collapse(text) else 8))
        if _chat_needs_collapse(text):
            toggle = ctk.CTkLabel(
                bubble, text=("收起" if expanded else "展开全文"), anchor="w", cursor="hand2",
                text_color="#ffffff" if out else self.ACCENT_COLOR,
                font=ctk.CTkFont(family="Segoe UI", size=11))
            toggle.pack(anchor="w", padx=10, pady=(0, 8))
            toggle.bind("<Button-1>", lambda e, mid=m["id"]: self._toggle_chat_text(mid))
            def _set_text_expanded(exp):
                txt.configure(text=_chat_collapse_text(text) if not exp else text)
                toggle.configure(text="收起" if exp else "展开全文")
            row._update_text_expanded = _set_text_expanded
            row._chat_toggle_kind = "text"
            row._chat_toggle_id = m["id"]
            self._chat_text_widget[m["id"]] = row

        for w in (bubble, txt):
            w.bind("<Double-Button-1>", lambda e, t=text: self._copy_chat_text(t))
        self._bind_chat_menu(
            [row, col, bubble, txt, meta],
            [("复制文字", lambda t=text: self._copy_chat_text(t)),
             ("删除", [("删除这条消息",
                       lambda i=m.get("id") or 0: self._delete_chat_message(i))])])
        row.pack(**opts)
        return row, opts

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

    def _on_chat_return(self, event=None):
        if event is not None and (event.state & 0x0001):
            return None
        # 必须始终返回 "break"：_send_chat 一旦抛异常，绑定就算作没处理，
        # Tk 的 Text 类绑定会继续插入换行，输入框随即被撑成两行。
        try:
            if self._chat_input.get("1.0", "end").strip():
                self._send_chat()
        except Exception as e:
            logger.append(f"发送聊天消息失败: {e}", "ERROR")
        return "break"

    def _on_chat_ctrl_return(self, event=None):
        try:
            self._send_chat()
        except Exception as e:
            logger.append(f"发送聊天消息失败: {e}", "ERROR")
        return "break"

    def _on_chat_input_key(self, event=None):
        self._update_chat_placeholder()
        self._resize_chat_input()

    def _focus_chat_input(self, event=None):
        # 这里的 "break" 会截断 bindtags 后续的 "." 层，头像卡片的收起回调收不到，
        # 所以必须在这里显式关一次。
        self._hide_peer_card()
        try:
            self._chat_input.focus_set()
        except Exception:
            pass
        return "break"

    def _update_chat_placeholder(self):
        try:
            empty = not self._chat_input.get("1.0", "end-1c").strip()
        except Exception:
            return
        try:
            shown = bool(self._chat_placeholder.winfo_ismapped())
        except Exception:
            return
        if empty and not shown:
            self._chat_placeholder.place(x=12, y=9)
        elif not empty and shown:
            self._chat_placeholder.place_forget()
        self._sync_chat_send_btn(empty)

    def _sync_chat_send_btn(self, empty: bool):
        """输入框为空时按钮是「＋」，点一下选文件；有文字时切成「发送」，尺寸不变。"""
        btn = getattr(self, "_chat_send_btn", None)
        if btn is None:
            return
        mode = "file" if empty else "text"
        if mode == getattr(self, "_chat_send_mode", None):
            return
        self._chat_send_mode = mode
        try:
            btn.configure(text=_CHAT_SEND_FILE_LABEL if empty else _CHAT_SEND_TEXT_LABEL)
        except Exception:
            pass

    def _clear_chat_history(self):
        if not app_state.chat_messages:
            self._chat_set_hint("聊天记录已经是空的")
            return
        if not messagebox.askyesno(
                "清空聊天记录",
                "确定要清空全部聊天记录吗？\n工作目录里的文件不会被删除。"):
            return
        app_state.clear_chat()
        # 消息 id 从 1 重新开始，按 id 键控的展开状态必须一起清掉，否则新消息会继承旧的展开态
        self._chat_expanded_texts.clear()
        self._chat_text_widget.clear()
        self._chat_last_key = None
        self._unread_chat = 0
        self._chat_pin_count = 0
        self._set_nav_badge("chat", 0)
        self._chat_update_pin()
        self._refresh_chat_ui()
        logger.append("聊天记录已清空", "INFO")
        self._chat_set_hint("聊天记录已清空")

    def _chat_set_hint(self, text: str):
        """聊天页的一次性结果提示走底部状态栏，不在聊天区新增任何控件。"""
        label = getattr(self, "status_label", None)
        if label is None:
            return
        try:
            label.configure(text=text[:60])
        except Exception:
            pass

    def _resize_chat_input(self):
        try:
            lines = self._chat_input._textbox.count("1.0", "end-1c", "displaylines")
            if isinstance(lines, (tuple, list)):
                lines = lines[0] if lines else 0
            lines = int(lines or 0)
        except Exception:
            lines = 0
        lines = max(1, min(int(lines) + 1, 8))
        try:
            line_h = tkfont.Font(
                font=self._chat_input._textbox.cget("font")).metrics("linespace")
        except Exception:
            line_h = 20
        height = max(_CHAT_INPUT_MIN_H,
                     min(_CHAT_INPUT_MAX_H, (lines - 1) * int(line_h) + _CHAT_INPUT_MIN_H))
        if height == self._chat_input_height:
            return
        self._chat_input_height = height
        try:
            self._chat_input.configure(height=height)
        except Exception:
            pass

    def _toggle_chat_text(self, mid):
        expanded = mid in self._chat_expanded_texts
        if expanded:
            self._chat_expanded_texts.discard(mid)
        else:
            self._chat_expanded_texts.add(mid)
        w = self._chat_text_widget.get(mid)
        if w is None or not w.winfo_exists():
            self._sync_chat_view()
            return
        stick, top_px, total_before = self._chat_capture_scroll()
        w._update_text_expanded(not expanded)
        self._chat_restore_scroll(stick, top_px, total_before)

    def _show_chat_menu(self, event, actions):
        menu = self._chat_menu
        if menu is None:
            return
        try:
            menu.delete(0, "end")
            # 上一轮弹出的二级菜单不会随主菜单 delete 一起消失，留着只会越积越多
            for sub in self._chat_submenus:
                try:
                    sub.destroy()
                except Exception:
                    pass
            self._chat_submenus = []
            self._fill_chat_menu(menu, actions)
            menu.tk_popup(event.x_root, event.y_root)
        except Exception as e:
            logger.append(f"弹出右键菜单失败: {e}", "WARN")
        finally:
            try:
                menu.grab_release()
            except Exception:
                pass

    def _fill_chat_menu(self, menu, actions):
        """actions 项是 (文案, 命令)；命令传列表时渲染成二级菜单，用来把删除这类
        破坏性操作收进一层，避免主菜单被拉得太长。文案可以是 callable，按弹出时
        的实时数据现算（批次行数会随上传增加）。"""
        for label, cmd in actions:
            text = label() if callable(label) else label
            if isinstance(cmd, (list, tuple)):
                sub = tk.Menu(menu, tearoff=0)
                self._chat_submenus.append(sub)
                self._fill_chat_menu(sub, cmd)
                menu.add_cascade(label=text, menu=sub)
            else:
                menu.add_command(label=text, command=cmd)

    def _bind_chat_menu(self, widgets, actions):
        for w in widgets:
            if w is None:
                continue
            try:
                w.bind("<Button-3>", lambda e, a=actions: self._show_chat_menu(e, a))
            except Exception:
                pass

    def _bind_chat_click(self, widgets, name):
        for w in widgets:
            if w is None:
                continue
            try:
                w.bind("<Button-1>", lambda e, n=name: self._chat_file_click(n))
                w.configure(cursor="hand2")
            except Exception:
                pass

    # ============================================================
    # 纸条页：输入与发送
    # ============================================================

    def _send_chat(self):
        text = self._chat_input.get("1.0", "end").strip()
        if not text:
            self._send_chat_files()
            return
        app_state.send_outgoing_chat(text)
        self._chat_input.delete("1.0", "end")
        self._update_chat_placeholder()
        self._resize_chat_input()
        self._refresh_chat_ui()
        self._chat_set_hint("已发送，等待设备拉取")

    def _send_chat_files(self):
        from tkinter import filedialog
        kw = {"title": "选择要发送的文件"}
        start_dir = app_state.config.last_send_dir or app_state.save_directory
        if os.path.isdir(start_dir):
            kw["initialdir"] = start_dir
        paths = filedialog.askopenfilenames(**kw)
        if not paths:
            return
        app_state.config.last_send_dir = os.path.dirname(paths[0])
        self._start_chat_file_send(list(paths))
        self._chat_set_hint(f"正在发送 {len(paths)} 个文件…")

    def _start_chat_file_send(self, paths, cleanup=None, replace_ids=None, silent=False):
        """先登记「发送中」占位卡片再起线程，拖入文件后立刻能在对话框看到。
        silent=True 用于失败卡片重试：失败卡片留在原地，成功后原地改写，
        不再额外冒出一张同名「发送中」卡片，避免同一文件同时出现两张卡。"""
        batch = _new_batch_id()
        pids = []
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for idx, src in enumerate(paths):
            self._chat_pending_seq += 1
            pid = f"p{self._chat_pending_seq}"
            try:
                size = os.path.getsize(src)
            except OSError:
                size = 0
            self._chat_pending[pid] = {
                "name": _sanitize_filename(os.path.basename(src)),
                "size": size, "batch": batch, "time": now, "silent": silent,
                "replace_id": (replace_ids or [])[idx] if replace_ids and idx < len(replace_ids) else 0,
                "src": src,
            }
            pids.append(pid)
        self._refresh_chat_ui()
        threading.Thread(
            target=self._send_chat_files_thread, args=(list(paths), cleanup, batch, pids),
            daemon=True).start()

    def _finish_chat_pending(self, pid):
        if self._chat_pending.pop(pid, None) is None:
            return
        self._chat_pending_seq += 1
        # 上传线程每传完一个文件都会调进来，22 个文件就是 22 轮整表同步。合并成
        # 一次短延迟刷新，期间完成多个文件只渲染一遍。
        if self._chat_refresh_pending:
            return
        self._chat_refresh_pending = True
        try:
            self.root.after(_CHAT_REFRESH_COALESCE_MS, self._flush_chat_refresh)
        except Exception:
            self._chat_refresh_pending = False
            self._refresh_chat_ui()

    def _flush_chat_refresh(self):
        self._chat_refresh_pending = False
        self._refresh_chat_ui()

    def _record_chat_file_failure(self, name, size, batch, error, replace_id=0, src="",
                                  time=""):
        """失败记录进聊天历史，卡片常驻；重试成功时用 replace_chat_file 原地改写。"""
        file_info = {"name": name, "size": int(size or 0), "error": error}
        if batch:
            file_info["batch"] = batch
        if src:
            file_info["src"] = src
        if replace_id and app_state.replace_chat_file(replace_id, file_info):
            return
        app_state.send_outgoing_chat("", file_info, time=time)

    def _send_chat_files_thread(self, paths: list[str], cleanup: list[str] | None = None,
                                batch: str = "", pids: list[str] | None = None):
        save_dir = app_state.save_directory
        max_size = app_state.max_file_size_bytes
        batch = batch or _new_batch_id()
        pids = pids or []
        sent = 0
        failed = 0
        try:
            for idx, src in enumerate(paths):
                pid = pids[idx] if idx < len(pids) else ""
                p = self._chat_pending.get(pid) or {}
                replace_id = p.get("replace_id") or 0
                base = p.get("name") or _sanitize_filename(os.path.basename(src))
                try:
                    size = os.path.getsize(src)
                    if size > max_size:
                        logger.append(f"文件超过上限，已跳过: {base}", "WARN")
                        self._record_chat_file_failure(
                            base, size, batch, "超过上限", replace_id, src,
                            p.get("time") or "")
                        failed += 1
                        continue
                    # 源文件已在工作目录里就直接复用，不再复制副本：否则每发一次
                    # 就多出「名字_1」，且副本 mtime 更新，缓存清理会先删原件、留下副本。
                    name = _existing_source_name(save_dir, src, base)
                    if not name:
                        part_path = _make_part_path(save_dir)
                        try:
                            shutil.copyfile(src, part_path)
                            name, _ = _commit_part_file(save_dir, part_path, base)
                        except BaseException:
                            _discard_part_file(part_path)
                            raise
                    file_info = {"name": name, "size": size, "batch": batch}
                    if not (replace_id and app_state.replace_chat_file(replace_id, file_info)):
                        app_state.send_outgoing_chat("", file_info, time=p.get("time") or "")
                    sent += 1
                except Exception as e:
                    logger.append(f"发送文件失败 ({base}): {e}", "ERROR")
                    self._record_chat_file_failure(
                        base, 0, batch, _upload_error_text(e), replace_id, src,
                        p.get("time") or "")
                    failed += 1
                finally:
                    if pid:
                        try:
                            self.root.after(0, self._finish_chat_pending, pid)
                        except Exception:
                            self._chat_pending.pop(pid, None)
        finally:
            for p in cleanup or []:
                try:
                    if os.path.isdir(p):
                        shutil.rmtree(p, ignore_errors=True)
                    elif os.path.exists(p):
                        os.remove(p)
                except Exception:
                    pass
        if sent:
            logger.append(f"已发送 {sent} 个文件，等待设备下载", "SUCCESS")
        if failed:
            logger.append(f"发送失败 {failed} 个文件", "ERROR")
        self.root.after(0, self._on_chat_files_sent, sent, failed)

    def _enable_file_drop(self):
        """主窗口接受资源管理器拖入的文件，走和「发送文件」同一套批次流程。
        只用 ctypes 调系统 API，不引入 tkinterdnd2 这类额外依赖。"""
        if sys.platform == "win32":
            try:
                self._file_drop_hook = _FileDropHook(self.root, self._drop_queue)
            except Exception as e:
                self._file_drop_hook = None
                logger.append(f"启用文件拖放失败: {e}", "WARN")
        self.root.after(200, self._poll_file_drop)

    def _poll_file_drop(self):
        """轮询拖放队列：窗口过程只入队，真正的发送动作回到 Tk 主线程再执行。"""
        try:
            while True:
                paths = self._drop_queue.get_nowait()
                self._handle_dropped_files(paths)
        except queue.Empty:
            pass
        except Exception as e:
            logger.append(f"处理拖入文件失败: {e}", "ERROR")
        try:
            self.root.after(200, self._poll_file_drop)
        except Exception:
            pass

    def _handle_dropped_files(self, paths):
        files = [p for p in paths if os.path.isfile(p)]
        if not files:
            self._chat_set_hint("只支持拖入文件")
            return
        if self._current_page != "chat":
            self._show_page("chat")
        self._start_chat_file_send(files)
        self._chat_set_hint(f"正在发送 {len(files)} 个文件…")

    def _on_chat_paste(self, event=None):
        """Ctrl+V 先看剪贴板是不是截图或文件，是就按批次发送并返回 break 挡住文本粘贴；
        普通文本返回 None，继续走 Tk 自带的粘贴。"""
        files, image = _clipboard_payload()
        if not files and image is None:
            return None
        paths = list(files)
        cleanup = []
        if image is not None:
            try:
                path, tmpdir = self._dump_clipboard_image(image)
            except Exception as e:
                logger.append(f"保存剪贴板图片失败: {e}", "ERROR")
                self._chat_set_hint("粘贴失败，请稍后重试")
                return "break"
            paths.insert(0, path)
            cleanup.append(tmpdir)
        if not paths:
            return None
        self._start_chat_file_send(paths, cleanup)
        self._chat_set_hint(f"正在发送 {len(paths)} 个文件…")
        return "break"

    def _dump_clipboard_image(self, image):
        tmpdir = tempfile.mkdtemp(prefix="czt-paste-")
        name = "截图_" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".png"
        path = os.path.join(tmpdir, name)
        image.save(path, "PNG")
        return path, tmpdir

    def _on_chat_files_sent(self, sent: int, failed: int = 0):
        self._refresh_chat_ui()
        if sent and failed:
            self._chat_set_hint(f"已发送 {sent} 个，{failed} 个失败")
        elif sent:
            self._chat_set_hint(f"已发送 {sent} 个文件，等待设备下载")
        elif failed:
            self._chat_set_hint(f"{failed} 个文件发送失败")

    def _retry_chat_file(self, file_info, msg_id=0):
        """失败卡片重试：原文件还在就直接重发，否则让用户重新选一个。"""
        name = file_info.get("name") or ""
        src = file_info.get("src") or ""
        if not (src and os.path.isfile(src)):
            from tkinter import filedialog
            kw = {"title": f"重新选择「{name}」"}
            start_dir = app_state.config.last_send_dir or app_state.save_directory
            if os.path.isdir(start_dir):
                kw["initialdir"] = start_dir
            src = filedialog.askopenfilename(**kw)
            if not src:
                return
            app_state.config.last_send_dir = os.path.dirname(src)
        self._start_chat_file_send(
            [src], replace_ids=[msg_id] if msg_id else None, silent=bool(msg_id))
        self._chat_set_hint("正在重发…")

    def _chat_file_path(self, name: str):
        return _resolve_safe_path(app_state.save_directory, name)

    def _chat_file_click(self, name: str):
        """左键单击文件行：图片走应用内预览，危险扩展名先确认，其余交给系统打开。
        双击会连发两次 Button-1，按「同名 + 时间窗」抑制第二次，避免弹出两个窗口；
        时间窗取 800ms，比系统双击间隔宽，慢设备上的连击也能被吃掉。"""
        ext = Path(name).suffix.lower().lstrip(".")
        now = time.monotonic()
        last = self._chat_open_guard
        if last and last[0] == name and now - last[1] < _CHAT_OPEN_GUARD_MS / 1000:
            return
        self._chat_open_guard = (name, now)
        if ("." + ext) in _CHAT_THUMB_EXTS:
            self._open_chat_preview(name)
            return
        if ext in _CHAT_DANGEROUS_EXTS:
            if not messagebox.askyesno(
                    "打开可执行文件",
                    f"「{name}」可能是可执行文件，打开后会运行它。\n确定要打开吗？"):
                return
        self._open_chat_file(name)

    def _open_chat_file_folder(self, name: str):
        path = self._chat_file_path(name)
        if not path or not os.path.exists(path):
            self._chat_set_hint("文件已不存在，改为打开工作目录")
            self.open_directory()
            return
        try:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        except Exception as e:
            logger.append(f"打开所在文件夹失败: {e}", "ERROR")
            self._chat_set_hint("打开所在文件夹失败")

    def _open_chat_file(self, name: str):
        path = self._chat_file_path(name)
        if not path or not os.path.exists(path):
            self._chat_set_hint("文件已不存在")
            return
        try:
            os.startfile(path)
        except Exception as e:
            logger.append(f"打开文件失败: {e}", "ERROR")
            self._chat_set_hint("打开失败")

    def _save_chat_file_as(self, name: str):
        path = self._chat_file_path(name)
        if not path or not os.path.exists(path):
            self._chat_set_hint("文件已不存在")
            return
        from tkinter import filedialog
        target = filedialog.asksaveasfilename(title="另存为", initialfile=name)
        if not target:
            return
        try:
            shutil.copyfile(path, target)
            logger.append(f"已另存为: {target}", "SUCCESS")
            self._chat_set_hint("已另存为")
        except Exception as e:
            logger.append(f"另存为失败: {e}", "ERROR")
            messagebox.showerror("另存为失败", str(e))

    def _copy_chat_file(self, name: str):
        path = self._chat_file_path(name)
        if not path or not os.path.exists(path):
            self._chat_set_hint("文件已不存在")
            return
        if _copy_files_to_clipboard([path]):
            self._chat_set_hint("已复制文件，可粘贴到资源管理器或聊天窗口")
        else:
            logger.append(f"复制文件到剪贴板失败: {name}", "ERROR")
            self._chat_set_hint("复制失败，剪贴板可能被其他程序占用")

    def _delete_chat_message(self, msg_id: int):
        """删一条聊天记录（不动工作目录里的文件）。单条删除不弹确认框：右键菜单
        本身就是一次明确动作，逐条确认反而烦人；整批删除才确认一次。"""
        if not msg_id:
            return
        if not app_state.delete_chat_message(msg_id):
            self._chat_set_hint("这条消息已经不存在了")
            return
        self._chat_expanded_texts.discard(msg_id)
        self._chat_text_widget.pop(msg_id, None)
        self._refresh_chat_ui()
        logger.append(f"已删除一条聊天消息（id={msg_id}）", "WARN")
        self._chat_set_hint("已删除这条消息")

    def _delete_chat_batch(self, msgs):
        ids = [int(m.get("id") or 0) for m in msgs]
        ids = [i for i in ids if i > 0]
        if not ids:
            self._chat_set_hint("这批消息还在发送中，稍后再删")
            return
        if not messagebox.askyesno(
                "删除消息",
                f"确定要删除这 {len(ids)} 条消息吗？\n工作目录里的文件不会被删除。"):
            return
        removed = app_state.delete_chat_messages(ids)
        for i in ids:
            self._chat_expanded_texts.discard(i)
            self._chat_text_widget.pop(i, None)
        self._refresh_chat_ui()
        logger.append(f"已删除 {removed} 条聊天消息", "WARN")
        self._chat_set_hint(f"已删除 {removed} 条消息")

    def _delete_chat_file(self, name: str):
        path = self._chat_file_path(name)
        if not path or not os.path.exists(path):
            self._chat_set_hint("文件已不存在")
            return
        if not messagebox.askyesno("删除文件", f"确定要删除文件「{name}」吗？此操作不可撤销。"):
            return
        try:
            os.remove(path)
        except PermissionError:
            logger.append(f"删除文件失败（无权限）: {name}", "ERROR")
            self._chat_set_hint("删除失败：文件被占用或无权限")
            return
        except Exception as e:
            logger.append(f"删除文件失败: {e}", "ERROR")
            self._chat_set_hint("删除失败")
            return
        for key in [k for k in _thumbnail_cache if k[0] == path]:
            _thumbnail_cache.pop(key, None)
        for key in [k for k in self._chat_thumb_cache if k[0] == path]:
            self._chat_thumb_cache.pop(key, None)
        for key in [k for k in self._chat_thumb_waiters if k[0] == path]:
            self._chat_thumb_waiters.pop(key, None)
        for key in [k for k in self._chat_inline_cache if k[0] == path]:
            self._chat_inline_cache.pop(key, None)
        self._chat_inline_waiters.pop(name, None)
        logger.append(f"已删除文件: {name}", "WARN")
        app_state.mark_file_deleted(name)
        self._sync_chat_view()
        self._chat_set_hint("已删除文件")

    # ============================================================
    # 设置页
    # ============================================================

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

        # ---------- 卡片1：聊天身份 ----------
        identity_card = self._make_card(page, "聊天身份")
        id_row = _row(identity_card, first=True)
        self._host_avatar_preview = ctk.CTkLabel(
            id_row, text="", width=56, height=56, fg_color="transparent", cursor="hand2")
        self._host_avatar_preview.pack(side=tk.LEFT, padx=(0, 8))
        self._host_avatar_preview.bind("<Button-1>", lambda e: self._choose_host_avatar())
        self._bind_tooltip(self._host_avatar_preview, "点击更换头像（默认头像或自定义图片）")
        self.host_avatar_reset_btn = ctk.CTkButton(
            id_row, text="恢复默认", width=76, height=26, corner_radius=4, font=_entry_font,
            fg_color=self.BTN_SECONDARY_BG, hover_color=self.BTN_SECONDARY_HOVER,
            text_color=self.TEXT_PRIMARY, command=self._clear_host_avatar)
        self.host_avatar_reset_btn.pack(side=tk.RIGHT, padx=(8, 0))
        _label(id_row, "名字", width=44).pack(side=tk.LEFT)
        self.host_name_var = tk.StringVar(value=app_state.config.host_display_name)
        self.host_name_entry = ctk.CTkEntry(
            id_row, height=28, corner_radius=4,
            textvariable=self.host_name_var, font=_entry_font, placeholder_text="默认「我」")
        self.host_name_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
        self.host_name_entry.bind("<KeyRelease>", lambda e: self._debounce("host_name", self._on_host_name_changed))
        self.host_name_entry.bind("<FocusOut>", lambda e: self._flush_debounce("host_name", self._on_host_name_changed))
        self._refresh_host_avatar_preview()
        self._bind_tooltip(identity_card,
                           "聊天里主机发出的消息显示这个头像和名字；\n设备端显示各自 IP 作为名字、IP 上色的默认头像")

        # ---------- 卡片2：传输与网络 ----------
        net_card = self._make_card(page, "传输与网络")

        # 端口 + 刷新间隔同一行（两个数值项，合并省一行）
        net_row = _row(net_card, first=True)
        port_label = _label(net_row, "固定端口", width=64)
        port_label.pack(side=tk.LEFT)
        self._bind_tooltip(port_label, "启用后使用固定端口，否则自动分配空闲端口")
        self.port_enabled_var = tk.BooleanVar(value=app_state.config.fixed_port_enabled)
        ctk.CTkCheckBox(net_row, text="", variable=self.port_enabled_var,
                        command=self._on_port_changed, width=24,
                        checkbox_width=18, checkbox_height=18).pack(side=tk.LEFT)
        self.port_entry = ctk.CTkEntry(net_row, width=76, height=28, corner_radius=4, font=_entry_font)
        self.port_entry.pack(side=tk.LEFT, padx=(6, 8))
        self.port_entry.insert(0, str(app_state.config.fixed_port))
        self.port_entry.bind("<KeyRelease>", lambda e: self._debounce("port", self._on_port_changed))
        self.port_entry.bind("<FocusOut>", lambda e: self._flush_debounce("port", self._on_port_changed))
        self._toggle_port_input()

        poll_label = ctk.CTkLabel(net_row, text="刷新间隔", height=24, font=_label_font,
                                  text_color=self.TEXT_PRIMARY)
        poll_label.pack(side=tk.LEFT, padx=(0, 6))
        self._poll_interval_var = tk.StringVar(value=str(app_state.config.chat_poll_interval_sec))
        ctk.CTkOptionMenu(
            net_row, variable=self._poll_interval_var,
            values=[str(i) for i in (1, 2, 3, 5, 10, 30)],
            height=26, width=64, corner_radius=4, font=_entry_font,
            fg_color=self.BG_CARD, button_color=self.BG_CARD,
            button_hover_color=self.BG_NAV_HOVER, text_color=self.TEXT_PRIMARY,
            command=self._on_poll_interval_changed,
        ).pack(side=tk.LEFT)
        ctk.CTkLabel(net_row, text="秒", height=24, font=_label_font,
                     text_color=self.TEXT_PRIMARY).pack(side=tk.LEFT, padx=(4, 0))
        self._bind_tooltip(poll_label, "手机网页端多久拉取一次新纸条与文件列表，页面切到后台时不拉；\n调大更省电，改完需在手机上刷新页面才生效")

        # 热点凭据
        hs_row = _row(net_card)
        _label(hs_row, "热点名称", width=64).pack(side=tk.LEFT)
        self.hotspot_ssid_var = tk.StringVar(value=app_state.config.hotspot_ssid)
        self.hotspot_ssid_entry = ctk.CTkEntry(
            hs_row, width=130, height=28, corner_radius=4,
            textvariable=self.hotspot_ssid_var, font=_entry_font)
        self.hotspot_ssid_entry.pack(side=tk.LEFT, padx=(0, 8))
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

        self._bind_tooltip(hs_row, "热点名称不超过 32 个字符，密码 8-63 个字符；\n开启或关闭热点请在左侧栏底部的热点开关中操作")
        self._refresh_hotspot_input_state()

        # 隐藏网络开关与缓存上限同一行
        behavior_row = _row(net_card)
        self.hide_captive_var = tk.BooleanVar(value=app_state.config.hide_captive_network)
        self._hide_captive_cb = _check(behavior_row, "隐藏需认证的网络", self.hide_captive_var,
                                       self._on_hide_captive_toggle)
        self._hide_captive_cb.pack(side=tk.LEFT)
        self._bind_tooltip(self._hide_captive_cb,
                           "酒店/校园等需登录认证的网络，设备间通常无法互通；开启后自动检测并隐藏这类地址")

        # 缓存上限：0 表示不自动清理
        cache_label = _label(behavior_row, "缓存上限", width=64)
        cache_label.pack(side=tk.LEFT, padx=(8, 4))
        self.cache_limit_var = tk.StringVar(value=str(app_state.config.cache_limit_value))
        self.cache_limit_entry = ctk.CTkEntry(
            behavior_row, width=64, height=28, corner_radius=4,
            textvariable=self.cache_limit_var, font=_entry_font)
        self.cache_limit_entry.pack(side=tk.LEFT, padx=(0, 4))
        self.cache_limit_entry.bind("<KeyRelease>", lambda e: self._debounce("cache_limit", self._on_cache_limit_changed))
        self.cache_limit_entry.bind("<FocusOut>", lambda e: self._flush_debounce("cache_limit", self._on_cache_limit_focus_out))
        self.cache_unit_var = tk.StringVar(value=app_state.config.cache_limit_unit)
        ctk.CTkOptionMenu(
            behavior_row, variable=self.cache_unit_var, values=["MB", "GB"],
            height=26, width=64, corner_radius=4, font=_entry_font,
            fg_color=self.BG_CARD, button_color=self.BG_CARD,
            button_hover_color=self.BG_NAV_HOVER, text_color=self.TEXT_PRIMARY,
            command=self._on_cache_unit_changed,
        ).pack(side=tk.LEFT)
        self._bind_tooltip(cache_label,
                           "工作目录只当缓存用，聊天记录里的文件引用会随文件一起失效\n"
                           "目录总大小超过该上限后，从最旧的文件开始删除（上限 100GB）\n"
                           "该上限同时也是单文件上传上限，避免刚传完就被清理\n"
                           "填 0 表示不自动清理，文件只在手动删除时消失")

        # ---------- 卡片3：启动与窗口 ----------
        start_card = self._make_card(page, "启动与窗口")

        # 两个启动开关同一行
        boot_row = _row(start_card, first=True)
        self.auto_start_windows_var = tk.BooleanVar(value=is_auto_start_enabled())
        self._auto_start_windows_cb = _check(boot_row, "开机自启动", self.auto_start_windows_var,
                                             self._on_auto_start_windows_toggle)
        self._auto_start_windows_cb.pack(side=tk.LEFT, padx=(0, 8))
        self._bind_tooltip(self._auto_start_windows_cb, "登录 Windows 后自动运行本程序")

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
        ).pack(side=tk.LEFT, padx=(0, 8))
        ctk.CTkRadioButton(
            close_row, text="直接退出程序",
            variable=self.close_action_var, value=False,
            command=lambda: self._on_close_action_toggle(False),
            font=_label_font, radiobutton_width=18, radiobutton_height=18,
        ).pack(side=tk.LEFT)
        self._bind_tooltip(close_row, "点击窗口关闭按钮时的行为：最小化到托盘可让服务继续运行")

        # ---------- 卡片4：界面 ----------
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
            fg_color=self.BG_CARD, button_color=self.BG_CARD,
            button_hover_color=self.BG_NAV_HOVER, text_color=self.TEXT_PRIMARY,
        )
        font_menu.pack(side=tk.LEFT, padx=(0, 8))

        ctk.CTkLabel(font_row, text="字号", font=_label_font,
                     text_color=self.TEXT_PRIMARY).pack(side=tk.LEFT)
        self._font_size_var = tk.StringVar(value=str(app_state.config.ui_font_size))
        size_menu = ctk.CTkOptionMenu(
            font_row, variable=self._font_size_var,
            values=[str(i) for i in range(9, 25)], height=28, width=64, corner_radius=4,
            font=_entry_font,
            fg_color=self.BG_CARD, button_color=self.BG_CARD,
            button_hover_color=self.BG_NAV_HOVER, text_color=self.TEXT_PRIMARY,
        )
        size_menu.pack(side=tk.LEFT, padx=(6, 0))

        self._font_family_var.trace_add("write", lambda *a: self._on_font_changed())
        self._font_size_var.trace_add("write", lambda *a: self._on_font_changed())
        self._bind_tooltip(font_row, "修改字体或字号后需重启应用才能生效")

        # ---------- 卡片5：关于与更新 ----------
        about_card = self._make_card(page, "关于与更新")

        info_row = _row(about_card, first=True)
        ctk.CTkLabel(
            info_row, text=APP_FULL_NAME, anchor="w",
            font=ctk.CTkFont(family="Segoe UI", size=14),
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
        self.check_update_btn.pack(side=tk.LEFT, padx=(8, 0))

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
        self._auto_update_cb.pack(side=tk.LEFT, padx=(8, 0))
        self._bind_tooltip(self._auto_update_cb, "启动时自动检查是否有新版本可用")

        self.auto_download_var = tk.BooleanVar(value=app_state.config.auto_download_update)
        self._auto_download_cb = _check(link_row, "后台下载更新", self.auto_download_var,
                                        self._on_auto_download_toggle)
        self._auto_download_cb.pack(side=tk.LEFT, padx=(8, 0))
        self._bind_tooltip(self._auto_download_cb, "发现新版本后在后台自动下载，重启后自动生效")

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
        logger.append(f"刷新间隔已设为 {value} 秒，手机端刷新页面后生效", "INFO")

    def _close_chat_store(self):
        """退出前主动关连接：WAL 会在关闭时做一次 checkpoint，避免 chat.db-wal
        一直留到进程结束，重启后新进程也不必先回放日志。"""
        try:
            app_state.chat_store.close()
        except Exception:
            pass

    def _restart_app(self):
        try:
            if getattr(sys, "frozen", False):
                cmd = [sys.executable] + sys.argv[1:]
                subprocess.Popen(
                    cmd, close_fds=True, env=_clean_pyi_env(),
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
        self._close_chat_store()
        self.root.destroy()

    # ============================================================
    # 日志页与状态栏
    # ============================================================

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
            fg_color=self.BG_CARD, button_color=self.BG_CARD,
            button_hover_color=self.BG_NAV_HOVER, text_color=self.TEXT_PRIMARY,
        )
        filter_menu.pack(side=tk.LEFT, padx=(0, 4), pady=8)
        filter_var.trace_add("write", lambda *a: logger.set_filter_level(level_map.get(filter_var.get(), "ALL")))

        self._log_paused = False
        pause_btn = ctk.CTkButton(
            toolbar, text="暂停", width=80, height=32, corner_radius=4,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            fg_color=self.BTN_SECONDARY_BG, hover_color=self.BTN_SECONDARY_HOVER,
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
            fg_color=self.BTN_SECONDARY_BG, hover_color=self.BTN_SECONDARY_HOVER,
            text_color=self.TEXT_PRIMARY,
            command=self._export_log,
        )
        export_btn.pack(side=tk.LEFT, padx=4, pady=8)

        dir_btn = ctk.CTkButton(
            toolbar, text="目录", width=58, height=32, corner_radius=4,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            fg_color=self.BTN_SECONDARY_BG, hover_color=self.BTN_SECONDARY_HOVER,
            text_color=self.TEXT_PRIMARY,
            command=self._open_log_dir,
        )
        dir_btn.pack(side=tk.LEFT, padx=(4, 0), pady=8)
        self._bind_tooltip(dir_btn, "打开日志文件所在目录")

        clear_btn = ctk.CTkButton(
            toolbar, text="清空", width=70, height=32, corner_radius=4,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            fg_color=self.BTN_SECONDARY_BG, hover_color=self.BTN_SECONDARY_HOVER,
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

    def _open_log_dir(self):
        """只打开目录不打开文件：日志文件可能正在被本进程写入，
        用系统默认程序打开容易触发占用/只读提示。"""
        log_dir = logger.log_file_path.parent
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
            os.startfile(str(log_dir))
        except Exception as e:
            messagebox.showerror("打开失败", f"无法打开日志目录:\n{log_dir}\n{e}")
    
    def create_status_bar(self):
        status_frame = ctk.CTkFrame(self.root, height=28, corner_radius=0, fg_color=("#e5e5e5", "#1a1a1a"), border_width=1, border_color=("#d0d0d0", "#333333"))
        status_frame.pack(side=tk.BOTTOM, fill=tk.X)

        self.status_label = ctk.CTkLabel(status_frame, text="就绪", anchor="w", padx=14, font=ctk.CTkFont(family="Segoe UI", size=11), text_color=self.TEXT_SECONDARY)
        self.status_label.pack(side=tk.LEFT, fill=tk.X, expand=True)

        logger.status_label = self.status_label
    
    # ============================================================
    # 窗口与通用工具
    # ============================================================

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

    # ============================================================
    # 热点
    # ============================================================

    def _set_hotspot_status(self, text: str, color):
        if hasattr(self, "hotspot_status_label"):
            self.hotspot_status_label.configure(text=text, text_color=color)

    def _hotspot_alert(self, title: str, message: str):
        """窗口藏到托盘时不能弹对话框（用户看不见），只留日志，回到窗口后再看「日志」页。"""
        logger.append(f"{title}: {message}", "ERROR")
        if getattr(self, "_ui_visible", True):
            messagebox.showerror(title, message)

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
        self._refresh_hotspot_qr()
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

    def _hotspot_wifi_payload(self) -> str:
        """生成 WiFi 入网二维码内容（WIFI: 协议），手机扫码即可直接加入热点。"""
        def esc(s: str) -> str:
            return "".join("\\" + c if c in '\\;,:"' else c for c in s)

        ssid, pwd = self._hotspot_applied
        if not (getattr(self, "_hotspot_on", False) and ssid):
            ssid, pwd = app_state.config.hotspot_ssid, app_state.config.hotspot_password
        return f"WIFI:T:WPA;S:{esc(ssid)};P:{esc(pwd)};;"

    def _refresh_hotspot_qr(self):
        """热点卡片：未开启时只留开关行，开启后才展开二维码、扫码提示与名称密码。"""
        if not hasattr(self, "hotspot_qr_container"):
            return
        on = bool(getattr(self, "_hotspot_on", False))
        ssid, pwd = self._hotspot_applied if on else ("", "")
        if on and not ssid:
            ssid, pwd = app_state.config.hotspot_ssid, app_state.config.hotspot_password
        if hasattr(self, "hotspot_cred_label"):
            self.hotspot_cred_label.configure(
                text=f"热点名：{ssid}\n密码：{pwd}" if on else "未启动热点\n开启后显示名称与密码",
                text_color=self.TEXT_PRIMARY if on else self.TEXT_SECONDARY)
        if hasattr(self, "hotspot_hint_label"):
            self.hotspot_hint_label.configure(text="扫码连接热点" if on else "")
        if on:
            # pack_forget 后重新 pack 会排到卡片末尾，必须用 before 钉回原顺序
            self._hotspot_sep.pack(fill=tk.X, padx=8, before=self._hotspot_switch_row)
            self.hotspot_cred_label.pack(
                fill=tk.X, padx=4, pady=(2, 6), before=self._hotspot_sep)
            self.hotspot_hint_label.pack(
                fill=tk.X, pady=(4, 0), before=self.hotspot_cred_label)
            self.hotspot_qr_container.pack(
                fill=tk.X, pady=(8, 0), before=self.hotspot_hint_label)
        else:
            for w in (self.hotspot_qr_container, self.hotspot_hint_label,
                      self.hotspot_cred_label, self._hotspot_sep):
                w.pack_forget()
        for w in self.hotspot_qr_container.winfo_children():
            w.destroy()
        if not on:
            return
        box = ctk.CTkFrame(
            self.hotspot_qr_container, width=_HOTSPOT_QR_SIZE, height=_HOTSPOT_QR_SIZE,
            corner_radius=4, fg_color=("#ffffff", "#3a3a3a"))
        box.pack()
        box.pack_propagate(False)
        try:
            qr_size = _HOTSPOT_QR_SIZE - 8
            qr_img = get_qr_image(self._hotspot_wifi_payload()).resize((qr_size, qr_size))
            qr_ctk = ctk.CTkImage(light_image=qr_img, dark_image=qr_img,
                                  size=(qr_size, qr_size))
            lbl = ctk.CTkLabel(box, image=qr_ctk, text="")
            lbl.image = qr_ctk
            lbl.place(relx=0.5, rely=0.5, anchor="center")
            self._bind_tooltip(lbl, "手机扫码可直接加入该热点，无需手动输入密码")
        except Exception as e:
            logger.append(f"生成热点二维码失败: {e}", "ERROR")

    def _on_hotspot_credentials_changed(self):
        ssid = self.hotspot_ssid_var.get().strip()
        pwd = self.hotspot_pwd_var.get()
        if ssid and 1 <= len(ssid) <= 32:
            app_state.config.hotspot_ssid = ssid
        if pwd and 8 <= len(pwd) <= 63:
            app_state.config.hotspot_password = pwd
        self._refresh_hotspot_qr()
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
        self._hotspot_applied = (ssid, pwd)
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
            self._hotspot_on = False
            self._set_hotspot_status("未开启", self.TEXT_SECONDARY)
            self._tray.update_menu()
            self._refresh_hotspot_qr()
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
        self._hotspot_on = False
        self._set_hotspot_status("未开启", self.TEXT_SECONDARY)
        if hasattr(self, "_tray"):
            self._tray.update_menu()
        self._refresh_hotspot_qr()
        logger.append("热点已关闭", "INFO")

    def _on_hotspot_stopped(self):
        self._hotspot_busy = False
        self._on_hotspot_stopped_ui()
        self._refresh_url_display()

    def _on_hotspot_started(self, ip: str):
        self._hotspot_busy = False
        self._hotspot_on = True
        self._set_hotspot_status("已开启", "#27ae60")
        self._tray.update_menu()
        self._refresh_hotspot_qr()
        logger.append(f"热点已开启：{app_state.config.hotspot_ssid}（{ip}）", "SUCCESS")
        self._refresh_url_display(ip)

    def _on_hotspot_start_failed(self, err: str):
        self._hotspot_busy = False
        self._hotspot_on = False
        logger.append(f"开启热点失败：{err}", "ERROR")
        self.hotspot_enabled_var.set(False)
        app_state.config.hotspot_enabled = False
        self._tray.update_menu()
        self._set_hotspot_status("开启失败", "#e74c3c")
        self._refresh_hotspot_qr()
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

    # ============================================================
    # 服务启停
    # ============================================================

    def start_server(self):
        if self.server_running:
            return

        preferred = None
        if self.port_enabled_var.get():
            try:
                port = int(self.port_entry.get())
                if 1 <= port <= 65535:
                    preferred = port
                else:
                    logger.append(f"端口 {port} 超出范围，改为自动分配", "WARN")
            except ValueError:
                logger.append("端口填写无效，改为自动分配", "WARN")

        actual_port, sock, err = open_listen_socket(preferred)
        if sock is None:
            logger.append(f"端口分配失败: {err}，30 秒后重试", "ERROR")
            self.root.after(30000, self.start_server)
            return

        if preferred is not None and actual_port != preferred:
            logger.append(
                f"端口 {preferred} 已被占用，已顺延到 {actual_port}", "WARN"
            )

        self._do_start_server(actual_port, sock=sock)

    def restart_server(self):
        if not self.server_running:
            self.start_server()
            return
        self._restart_pending = True
        self.stop_server()

    def _do_start_server(self, port, hotspot_ip: str = "", sock=None):
        local_ips = self._build_display_ips(hotspot_ip)
        self.urls = [f"http://{ip}:{port}" for ip in local_ips]
        self.url = self.urls[0] if self.urls else ""
        self.current_port = port
        self._access_page = 0

        if self.port_enabled_var.get():
            self.port_entry.configure(state="normal")
            self.port_entry.delete(0, tk.END)
            self.port_entry.insert(0, str(port))
            self.port_entry.configure(state="disabled")

        logger.append(f"正在启动服务: {'  '.join(self.urls) if self.urls else '暂无可用地址'}", "INFO")

        self._server = None
        app_state.server = None
        app_state.on_shutdown_request = lambda: self.root.after(0, self._force_quit_from_tray)
        app_state.on_chat_received = lambda entry: self.root.after(0, self._on_chat_received, entry)
        app_state.on_device_profile_changed = lambda: self.root.after(0, self._force_rebuild_chat)
        self.server_thread = threading.Thread(target=self._run_server, args=(port, sock), daemon=True)
        self.server_thread.start()

        self.server_running = True

        if self.urls:
            self._render_url_qr()
        else:
            self._show_qr_placeholder()
            logger.append("服务已启动，但当前没有可用的局域网地址", "WARN")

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
        self._show_qr_placeholder()
        self._tray.update_menu()
        self._tray.update_tooltip()
        self.root.after(10000, self.start_server)

    def stop_server(self):
        if not self.server_running:
            return

        logger.append("正在停止服务...", "WARN")
        self.server_running = False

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
        self._show_qr_placeholder()
        self._hide_net_warning()
        self._captive_hidden_ips.clear()
        self._captive_probe_ts = 0.0
        logger.append("服务已停止", "INFO")
        self._tray.update_menu()
        self._tray.update_tooltip()
        if getattr(self, "_restart_pending", False):
            self._restart_pending = False
            self.root.after(200, self.start_server)
    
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

    # ============================================================
    # 访问地址卡片与二维码
    # ============================================================

    def _refresh_url_display(self, hotspot_ip: str = ""):
        """服务运行中依据当前配置刷新地址与二维码（不重启服务）。"""
        if not getattr(self, "server_running", False) or not getattr(self, "current_port", None):
            return
        local_ips = self._build_display_ips(hotspot_ip)
        self.urls = [f"http://{ip}:{self.current_port}" for ip in local_ips]
        self.url = self.urls[0] if self.urls else ""
        if not self.urls:
            # 区分空列表的原因：全部地址被认证网络过滤隐藏，还是真的无可用地址
            if app_state.config.hide_captive_network and getattr(self, "_captive_hidden_ips", set()):
                self._show_qr_captive_placeholder()
            else:
                self._show_qr_placeholder()
        else:
            self._render_url_qr()
        self._tray.update_menu()
        self._tray.update_tooltip()
        self._check_captive_async()

    def _render_access_card(self, entries):
        """侧栏地址卡片：一页一个地址，二维码在上、地址在下，多个地址用 ‹ › 翻页。"""
        self._access_entries = list(entries or [])
        self._access_page = 0
        self._refresh_access_card()

    def _refresh_access_card(self):
        entries = getattr(self, "_access_entries", [])
        total = len(entries)
        page = max(0, min(self._access_page, total - 1)) if total else 0
        self._access_page = page
        for w in self._access_card.winfo_children():
            w.destroy()

        entry = entries[page] if total else {}
        placeholder = entry.get("placeholder") or ("暂无\n可用地址" if not total else "")
        warn = bool(entry.get("warn"))
        if warn:
            box_color = ("#fff8e1", "#33291a")
        elif placeholder:
            box_color = ("#f0f0f0", "#3a3a3a")
        else:
            box_color = ("#ffffff", "#3a3a3a")

        text = entry.get("text") or ""
        self._online_text = "同一网络下扫码连接"
        self._online_label = ctk.CTkLabel(
            self._access_card, text=self._online_text, anchor="center", height=14,
            font=ctk.CTkFont(family="Segoe UI", size=10),
            text_color=self.TEXT_SECONDARY,
        )
        self._online_label.pack(fill=tk.X, padx=8, pady=(2, 0))
        self._bind_tooltip(self._online_label, "最近 2 分钟内打开过网页端的设备数")

        has_addr_row = bool(text) or total > 1
        qr_row = ctk.CTkFrame(self._access_card, fg_color="transparent")
        qr_row.pack(fill=tk.X, padx=8, pady=(0, 0 if has_addr_row else 6))
        box = ctk.CTkFrame(qr_row, width=_ACCESS_QR_SIZE, height=_ACCESS_QR_SIZE,
                           corner_radius=4, fg_color=box_color)
        box.pack()
        box.pack_propagate(False)
        if placeholder:
            ctk.CTkLabel(
                box, text=placeholder, justify="center",
                text_color=("#8a6d00", "#f0c36d") if warn else self.TEXT_SECONDARY,
                font=ctk.CTkFont(family="Segoe UI", size=9 if warn else 10)).place(
                relx=0.5, rely=0.5, anchor="center")
        else:
            try:
                qr_size = _ACCESS_QR_SIZE - 8
                qr_img = get_qr_image(entry["url"]).resize((qr_size, qr_size))
                qr_ctk = ctk.CTkImage(light_image=qr_img, dark_image=qr_img,
                                      size=(qr_size, qr_size))
                lbl = ctk.CTkLabel(box, image=qr_ctk, text="")
                lbl.image = qr_ctk
                lbl.place(relx=0.5, rely=0.5, anchor="center")
                self._bind_tooltip(lbl, "手机扫码即可打开网页端")
            except Exception as e:
                logger.append(f"生成二维码失败: {e}", "ERROR")

        if not has_addr_row:
            return
        addr_row = ctk.CTkFrame(self._access_card, fg_color="transparent")
        addr_row.pack(fill=tk.X, padx=8, pady=(0, 4))
        nav_w = 0
        if total > 1:
            nav_w = 48
            next_btn = ctk.CTkButton(
                addr_row, text="›", width=24, height=22, corner_radius=4,
                font=ctk.CTkFont(family="Segoe UI", size=15),
                fg_color="transparent", hover_color=self.BG_NAV_HOVER,
                text_color=self.ACCENT_COLOR,
                command=lambda: self._cycle_access_page(1))
            next_btn.pack(side=tk.RIGHT)
            prev_btn = ctk.CTkButton(
                addr_row, text="‹", width=24, height=22, corner_radius=4,
                font=ctk.CTkFont(family="Segoe UI", size=15),
                fg_color="transparent", hover_color=self.BG_NAV_HOVER,
                text_color=self.ACCENT_COLOR,
                command=lambda: self._cycle_access_page(-1))
            prev_btn.pack(side=tk.LEFT)
            prev_btn.configure(state="normal" if page > 0 else "disabled")
            next_btn.configure(state="normal" if page < total - 1 else "disabled")
        if text:
            wrap_w = 148 - nav_w
            text = self._fit_addr_text(text, wrap_w)
            lines = self._count_text_lines(text, wrap_w)
            lbl = ctk.CTkLabel(
                addr_row, text=text, anchor="center", cursor="hand2",
                height=18 if lines <= 1 else (32 if lines == 2 else 46),
                wraplength=wrap_w, justify="center",
                font=self._addr_font,
                text_color=self.TEXT_PRIMARY)
            lbl.pack(side=tk.LEFT, fill=tk.X, expand=True)
            lbl.bind("<Button-1>", lambda e, u=entry["url"]: self.copy_url(u))
            net_label = entry.get("label") or ""
            tip = "点击复制访问地址到剪贴板"
            if net_label:
                tip = f"{tip}\n当前网络：{net_label}"
            self._bind_tooltip(lbl, tip)

    def _cycle_access_page(self, step: int):
        total = len(getattr(self, "_access_entries", []))
        if total <= 1:
            return
        self._access_page = max(0, min(total - 1, self._access_page + step))
        self._refresh_access_card()

    def _update_online_label(self):
        """只改标题文字，不重建卡片——重建会销毁二维码图片，每 3 秒做一次会很浪费。"""
        lbl = getattr(self, "_online_label", None)
        if lbl is None:
            return
        try:
            n = app_state.online_device_count()
        except Exception:
            return
        text = "同一网络下扫码连接" + (f" · 在线 {n} 台" if n else "")
        if text == getattr(self, "_online_text", None):
            return
        self._online_text = text
        try:
            lbl.configure(text=text)
        except Exception:
            pass

    def _show_qr_placeholder(self):
        self._render_access_card([{"placeholder": "暂无\n可用地址"}])

    def _show_qr_captive_placeholder(self):
        """服务运行中，但所有展示地址都因认证网络 / 设备隔离被隐藏时的说明占位符。"""
        self._render_access_card([{"placeholder": "网络需认证\n设备间不通\n请开热点", "warn": True}])

    def _render_url_qr(self):
        """一个地址一张二维码，地址下方标注当前网络（热点 / 无线 / 有线）；多个地址用按钮翻页。"""
        urls = self.urls or []
        if not urls:
            self._show_qr_placeholder()
            return
        self._render_access_card(self._build_access_entries(urls))

    def _build_access_entries(self, urls=None) -> list[dict]:
        """把访问地址转成卡片条目，附带当前网络提示。"""
        urls = (self.urls or []) if urls is None else urls
        hotspot_ip = getattr(self, "_display_hotspot_ip", "")
        infos = getattr(self, "_net_adapter_info", {}) or {}
        entries: list[dict] = []
        for url in urls:
            addr = url.split("//")[-1]
            ip = addr.split(":")[0]
            label = _net_label_from_adapter(ip, infos.get(ip), hotspot_ip)
            text = f"{addr}\n（{label}）" if label else addr
            entries.append({"url": url, "text": text, "label": label})
        return entries

    def _sync_access_labels(self):
        """网络信息更新后只刷新地址卡片文字，保留当前翻页位置。"""
        if not getattr(self, "server_running", False) or not (self.urls or []):
            return
        entries = self._build_access_entries()
        old = [e.get("text") for e in getattr(self, "_access_entries", [])]
        if [e.get("text") for e in entries] != old:
            self._access_entries = entries
            self._refresh_access_card()

    def _text_width(self, s: str) -> int:
        """估算文字像素宽度，优先用实际字体测量，取不到时按中英文字宽近似。"""
        try:
            return int(self._addr_font.measure(s))
        except Exception:
            return sum(11 if ord(ch) > 0x2E7F else 6 for ch in s)

    def _fit_addr_text(self, text: str, max_px: int) -> str:
        """首行地址保持原样，后面的网络提示行按像素宽度截断，避免折行撑破固定行高。"""
        parts = text.split("\n")
        if len(parts) <= 1 or max_px <= 0:
            return text
        limit = max_px - 4
        out = [parts[0]]
        for line in parts[1:]:
            if self._text_width(line) <= limit:
                out.append(line)
                continue
            bracketed = line.startswith("（") and line.endswith("）")
            body = line[1:-1] if bracketed else line
            while body and self._text_width(("（" if bracketed else "") + body + "…" +
                                           ("）" if bracketed else "")) > limit:
                body = body[:-1]
            if not body:
                out.append("")
            elif bracketed:
                out.append(f"（{body}…）")
            else:
                out.append(f"{body}…")
        return "\n".join(out)

    def _count_text_lines(self, text: str, max_px: int) -> int:
        """估算标签实际占用行数（含自动折行），用于确定地址行高度。"""
        if max_px <= 0:
            return 1
        total = 0
        for line in text.split("\n"):
            total += max(1, -(-self._text_width(line) // max_px))
        return max(1, total)

    # ============================================================
    # 网络检测与修复
    # ============================================================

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
            result = check_lan_access(ips, sys.executable)
        except Exception:
            result = {"checked": False, "firewall_public": False, "public": []}
        self.root.after(0, lambda: self._on_net_access_result(result))

    def _on_net_access_result(self, result: dict):
        self._net_check_busy = False
        adapters = result.get("adapters") or []
        infos = {str(a.get("ip")): a for a in adapters
                 if isinstance(a, dict) and a.get("ip")}
        if infos and infos != getattr(self, "_net_adapter_info", {}):
            self._net_adapter_info = infos
            self._sync_access_labels()
        if not result.get("checked"):
            self._hide_net_warning()
            return
        public = result.get("public") or []
        public_indexes = sorted({int(a["index"]) for a in public if a.get("index")})
        # 只对公用网络改类别；其余场景「修复」只补防火墙规则，不需要网卡索引
        self._net_fix_indexes = public_indexes
        aliases = "、".join(sorted({str(a.get("alias") or a.get("ip")) for a in public}))
        # 缺放行规则时无论网络类别都会拦手机，这是陌生用户最常见的「连不上」原因
        if result.get("firewall_enabled") and not result.get("rule_exists"):
            if public:
                logger.append(f"网络「{aliases}」为公用网络且本程序未获防火墙放行，"
                              "手机可能连不上", "WARN")
                self._show_net_warning(f"「{aliases}」是公用网络且未放行，点「修复」")
            else:
                logger.append("本程序未获防火墙入站放行，手机可能连不上", "WARN")
                self._show_net_warning("防火墙未放行本程序，点「修复」")
            return
        if public and result.get("firewall_public"):
            logger.append(f"网络「{aliases}」为公用网络，防火墙可能拦截手机访问", "WARN")
            self._show_net_warning(f"「{aliases}」是公用网络，防火墙可能拦截手机访问，点「修复」放行")
            return
        self._hide_net_warning()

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

    def _on_cache_unit_changed(self, _value=None):
        app_state.config.cache_limit_unit = self.cache_unit_var.get()

    def _on_cache_limit_changed(self):
        try:
            value = int(self.cache_limit_var.get())
        except ValueError:
            return
        if 0 <= value <= CACHE_LIMIT_VALUE_MAX:
            app_state.config.cache_limit_value = value

    def _on_cache_limit_focus_out(self):
        self._on_cache_limit_changed()
        try:
            value = int(self.cache_limit_var.get())
        except ValueError:
            value = -1
        if not (0 <= value <= CACHE_LIMIT_VALUE_MAX):
            self.cache_limit_var.set(str(app_state.config.cache_limit_value))

    def _on_chat_received(self, entry: dict):
        was_at_bottom = self._chat_is_at_bottom()
        self._refresh_chat_ui()
        if self._current_page != "chat":
            self._unread_chat += 1
            self._set_nav_badge("chat", self._unread_chat)
        elif not was_at_bottom:
            # 正在聊天页但往上翻了：不强制滚动，用浮标提示，点击才跳。
            self._chat_pin_count += 1
            self._chat_update_pin()

    def _show_net_warning(self, text: str):
        self._net_warn_label.configure(text=text)
        try:
            packed = bool(self._net_warn_card.pack_info())
        except Exception:
            packed = False
        if not packed:
            self._net_warn_card.pack(fill=tk.X, pady=(0, 6), before=self._hotspot_card)
        self._schedule_net_recheck()

    def _hide_net_warning(self):
        try:
            self._net_warn_card.pack_forget()
        except Exception:
            pass
        self._net_recheck_count = 0

    def _schedule_net_recheck(self):
        """首次运行在 Windows 弹窗里点「允许」后规则才生成，稍后重查让提示自动消失。
        每次提示最多重查 3 次，避免真的没放行时无限轮询 PowerShell。"""
        if getattr(self, "_net_recheck_pending", False):
            return
        if getattr(self, "_net_recheck_count", 0) >= 3:
            return
        self._net_recheck_pending = True
        self.root.after(20000, self._do_net_recheck)

    def _do_net_recheck(self):
        self._net_recheck_pending = False
        self._net_recheck_count = getattr(self, "_net_recheck_count", 0) + 1
        if not getattr(self, "server_running", False):
            return
        self._net_check_ts = 0.0
        self._check_net_access_async()

    def _fix_net_access(self):
        indexes = list(getattr(self, "_net_fix_indexes", []))
        if getattr(self, "_net_fix_busy", False):
            return
        self._net_fix_busy = True
        self._net_fix_btn.configure(state="disabled", text="修复中")
        threading.Thread(target=self._fix_net_access_thread, args=(indexes,), daemon=True).start()

    def _fix_net_access_thread(self, indexes):
        try:
            ok, detail = fix_lan_access(indexes)
        except Exception as e:
            ok, detail = False, f"修复时出错：{e}"
        self.root.after(0, lambda: self._on_net_fix_done(ok, detail))

    def _on_net_fix_done(self, ok: bool, detail: str):
        self._net_fix_busy = False
        self._net_fix_btn.configure(state="normal", text="修复")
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

    def _on_auto_download_toggle(self):
        app_state.config.auto_download_update = self.auto_download_var.get()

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

    # ============================================================
    # 托盘与窗口关闭
    # ============================================================

    def _maybe_start_tray(self):
        self._tray.start()

    def _start_hidden_to_tray(self):
        """启动时将主窗口隐藏到系统托盘（仅在托盘可用时）"""
        if self._tray._running:
            self._hide_to_tray()
        else:
            self._reveal_main_window()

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
        self._cache_stop.set()
        self._signal_server_stop()
        self._tray.stop()
        self._close_chat_store()
        try:
            self.root.destroy()
        except Exception:
            pass

    # ============================================================
    # 更新检查
    # ============================================================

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

    def _show_update_hint(self, version_str: str):
        """自动检查发现新版本时不弹系统通知，把「上次检查」标签直接改成可点击的入口。"""
        label = getattr(self, "update_last_check_label", None)
        if label is None:
            return
        label.configure(text=f"新版本 {version_str}", text_color=self.ACCENT_COLOR, cursor="hand2")
        label.bind("<Button-1>", lambda e: self._check_update_async())
    
    def _start_update_check(self):
        if app_state.config.auto_update_enabled and self._should_check_update():
            threading.Thread(target=self._check_update_thread, daemon=True).start()
    
    def _cache_clean_loop(self):
        """启动后先清一次，之后每 10 分钟检查一次；清理逻辑本身是幂等的。"""
        while not self._cache_stop.is_set():
            try:
                app_state.clean_cache()
            except Exception as e:
                logger.append(f"缓存清理异常: {e}", "WARN")
            self._cache_stop.wait(600)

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
        self._refresh_hotspot_qr()
        self._refresh_url_display()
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
                    logger.append(f"发现新版本 {remote_ver_str}，可在设置页检查更新", "SUCCESS")
                    self.root.after(0, lambda: self._show_update_hint(remote_ver_str))
                    self.root.after(0, lambda: self._maybe_silent_update(exe_asset, asset_type, remote_ver_str, data))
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
            self._do_update(exe_asset, asset_type, data)
        else:
            self._maybe_silent_update(exe_asset, asset_type, remote_ver_str, data)
    
    def _do_update(self, exe_asset, asset_type="exe", data=None):
        try:
            download_url = exe_asset.get("browser_download_url", "")
            file_name = exe_asset.get("name", f"{APP_ID}.exe")
            if not download_url:
                messagebox.showerror("下载失败", "获取下载链接失败")
                return
            version_token = _update_version_token(exe_asset, data)
            remote_version = _parse_version(version_token or file_name)
            remote_label = _format_version(remote_version) if remote_version else file_name
            expected_sha256 = (exe_asset.get("sha256") or "").strip().lower()
            try:
                expected_size = int(exe_asset.get("size") or 0)
            except (TypeError, ValueError):
                expected_size = 0
            self._download_and_replace(download_url, file_name, remote_label, asset_type,
                                       expected_sha256, expected_size, version_token)
        except Exception as e:
            messagebox.showerror("更新失败", f"更新过程中出错:\n{e}")
    
    # ============================================================
    # 更新下载与替换
    # ============================================================

    def _update_target_dir(self):
        """返回 (当前 exe 路径, 新包落盘目录, 是否可直接替换程序文件)。"""
        current_exe = self._get_current_executable_path()
        exe_dir = os.path.dirname(os.path.abspath(current_exe)) if current_exe else None
        can_auto_replace = bool(exe_dir) and self._dir_writable(exe_dir)
        target_dir = exe_dir if can_auto_replace else tempfile.mkdtemp(prefix="czt_update_")
        if can_auto_replace:
            pending = _load_pending_update()
            _cleanup_stale_update_files(target_dir, keep=pending.get("exe") if pending else None)
        return current_exe, target_dir, can_auto_replace

    def _download_update_package(self, download_url, file_name, asset_type, expected_sha256,
                                 expected_size, target_dir, progress_bar=None, status_label=None,
                                 progress_cb=None, status_cb=None, cancel_event=None):
        """下载 → 校验 → 解压，返回最终可执行文件路径；被取消或失败返回 None。
        手动与静默两条更新路径共用这一份校验逻辑，校验标准不能在两边走偏。"""
        if asset_type == "zip":
            download_path = os.path.join(target_dir, "__update_new__.zip")
        else:
            download_path = os.path.join(target_dir, "__update_new__" + os.path.basename(file_name or "update.exe"))

        def _stage(text):
            if status_cb is not None:
                self.root.after(0, lambda: status_cb(text))
            elif status_label is not None:
                self.root.after(0, lambda: status_label.configure(text=text))

        self._download_file_with_progress(
            download_url, download_path, progress_bar, status_label, cancel_event, progress_cb
        )
        if cancel_event is not None and cancel_event.is_set():
            _discard_temp_file(Path(download_path))
            return None

        if asset_type == "exe":
            with open(download_path, "rb") as f:
                if f.read(2) != b"MZ":
                    _discard_temp_file(Path(download_path))
                    raise IOError("下载的文件不是有效的 Windows 程序，可能下载链接已失效")

        if expected_size > 0:
            actual_size = os.path.getsize(download_path)
            if actual_size != expected_size:
                _discard_temp_file(Path(download_path))
                raise IOError(
                    "文件大小与清单不一致，下载可能不完整或清单已过期\n"
                    f"期望: {expected_size} 字节\n实际: {actual_size} 字节"
                )

        if expected_sha256:
            _stage("正在校验文件...")
            actual_sha256 = _sha256_of_file(download_path)
            if actual_sha256 != expected_sha256:
                _discard_temp_file(Path(download_path))
                raise IOError(
                    "文件校验失败，下载内容可能被篡改或未完整下载\n"
                    f"期望: {expected_sha256}\n实际: {actual_sha256}"
                )

        if asset_type == "zip":
            _stage("正在解压...")
            extracted = self._extract_exe_from_zip(download_path, target_dir)
            _discard_temp_file(Path(download_path))
            if extracted is None:
                raise IOError("压缩包中未找到可执行文件")
            return extracted
        return download_path

    def _download_and_replace(self, download_url, file_name, remote_label, asset_type="exe", expected_sha256="", expected_size=0, version_token=""):
        current_exe, target_dir, can_auto_replace = self._update_target_dir()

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
                final_exe_path = self._download_update_package(
                    download_url, file_name, asset_type, expected_sha256, expected_size,
                    target_dir, progress_bar, status_label, cancel_event=download_cancelled,
                )
                self.root.after(0, lambda: download_window.destroy())
                if final_exe_path is None:
                    return
                if current_exe and can_auto_replace:
                    self.root.after(0, lambda: self._schedule_replace(
                        current_exe, final_exe_path, version_token or file_name, expected_sha256, expected_size))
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

    def _maybe_silent_update(self, exe_asset, asset_type, remote_ver_str, data=None):
        """发现新版本时按设置决定是否后台静默下载。只在打包运行、程序目录可写、
        且没有同版本的待应用包时启动，避免重复下载几十 MB。
        只认「后台下载」开关：自动检查关掉后手动检查拒绝下载，也应该走静默路径。"""
        if not app_state.config.auto_download_update:
            return
        if not getattr(sys, "frozen", False):
            return
        if getattr(self, "_silent_update_busy", False):
            return
        token = _update_version_token(exe_asset, data)
        if not token:
            logger.append("无法从安装包文件名识别版本号，跳过后台下载", "WARN")
            return
        pending = _load_pending_update()
        if pending and _parse_version(pending.get("version")) == _parse_version(token):
            self.root.after(0, lambda: self._set_status_text("新版本已下载，重启后生效"))
            return
        current_exe, _, can_auto_replace = self._update_target_dir()
        if not (current_exe and can_auto_replace):
            return
        if not (exe_asset.get("browser_download_url") or ""):
            return
        self._silent_update_busy = True
        threading.Thread(
            target=self._silent_update_worker,
            args=(exe_asset, asset_type, remote_ver_str, data),
            daemon=True,
        ).start()

    def _silent_progress_cb(self, remote_label):
        state = {"pct": -1, "logged": -10}

        def cb(pct, downloaded, total):
            if pct == state["pct"]:
                return
            state["pct"] = pct
            text = f"正在后台下载更新 {remote_label} {pct}%"
            self.root.after(0, lambda t=text: self._set_status_text(t))
            if pct >= state["logged"] + 10:
                state["logged"] = pct
                logger.append(f"后台下载更新 {remote_label}: {pct}%", "INFO", ui=False)

        return cb

    def _silent_update_worker(self, exe_asset, asset_type, remote_ver_str, data=None):
        try:
            expected_sha256 = (exe_asset.get("sha256") or "").strip().lower()
            try:
                expected_size = int(exe_asset.get("size") or 0)
            except (TypeError, ValueError):
                expected_size = 0
            _, target_dir, _ = self._update_target_dir()
            final_exe_path = self._download_update_package(
                exe_asset.get("browser_download_url", ""),
                exe_asset.get("name", ""),
                asset_type,
                expected_sha256,
                expected_size,
                target_dir,
                progress_cb=self._silent_progress_cb(remote_ver_str),
                status_cb=self._set_status_text,
            )
        except Exception as e:
            self._silent_update_busy = False
            logger.append(f"后台下载更新失败: {e}", "WARN")
            return
        self._silent_update_busy = False
        if final_exe_path is None:
            return
        _clear_pending_update()
        if not _save_pending_update(final_exe_path, _update_version_token(exe_asset, data),
                                    expected_sha256, expected_size):
            logger.append("保存待应用更新标记失败，本次不自动更新", "WARN")
            return
        logger.append(f"新版本 {remote_ver_str} 已下载完成，重启后生效", "SUCCESS")
        self.root.after(0, lambda: self._on_silent_update_ready(final_exe_path, remote_ver_str))

    def _on_silent_update_ready(self, exe_path, remote_ver_str):
        """静默下载完成的收尾：窗口可见就询问重启，最小化在托盘则只发气泡不抢焦点。"""
        label = getattr(self, "update_last_check_label", None)
        if label is not None:
            try:
                label.configure(text=f"新版本 {remote_ver_str} 已下载",
                                text_color=self.ACCENT_COLOR, cursor="hand2")
                label.bind("<Button-1>", lambda e: self._apply_pending_now())
            except Exception:
                pass
        self._set_status_text(f"新版本 {remote_ver_str} 已下载，重启后生效")
        self._tray.update_menu()
        current_exe = self._get_current_executable_path()
        if not current_exe:
            return
        if getattr(self, "_ui_visible", True):
            if messagebox.askyesno(
                "更新已就绪",
                f"新版本 {remote_ver_str} 已下载完成。\n\n"
                "是否立即重启并更新？\n\n"
                "选择「否」会在下次启动时自动更新。"
            ):
                self._run_replace_script(current_exe, exe_path)
            return
        try:
            if self._tray.icon:
                self._tray.icon.notify(f"新版本 {remote_ver_str} 已下载，重启后自动生效", APP_NAME)
        except Exception:
            pass

    def _on_tray_apply_update(self, icon=None, item=None):
        self.root.after(0, self._apply_pending_now)

    def _apply_pending_now(self):
        pending = _load_pending_update()
        if not pending:
            self._tray.update_menu()
            return
        current_exe = self._get_current_executable_path()
        if not current_exe:
            return
        if messagebox.askyesno(
            "更新已就绪",
            f"新版本 {_pending_version_label(pending)} 已下载完成，是否立即重启并更新？"
        ):
            self._run_replace_script(current_exe, pending.get("exe"))

    def _set_status_text(self, text):
        label = getattr(self, "status_label", None)
        if label is None:
            return
        try:
            label.configure(text=text[:60])
        except Exception:
            pass
    
    def _download_file_with_progress(self, url, dest_path, progress_bar=None, status_label=None,
                                     cancel_event=None, progress_cb=None):
        downloaded = 0
        mode = "wb"
        total_size = 0
        resp = None

        def _emit(pct, done, total):
            """进度统一出口：手动路径画进度条，静默路径只给回调，互不依赖控件是否存在。"""
            if progress_bar is not None:
                self.root.after(0, lambda: progress_bar.set(pct / 100.0))
            if status_label is not None:
                self.root.after(0, lambda: status_label.configure(
                    text=f"下载中... {self._format_size(done)}/{self._format_size(total)} ({pct}%)"
                ))
            if progress_cb is not None:
                progress_cb(pct, done, total)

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
                    _emit(100, total_size, total_size)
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

            if total_size > 0 and downloaded > 0:
                _emit(int(downloaded * 100 / total_size), downloaded, total_size)

            chunk_size = 65536
            last_progress = -1
            with open(dest_path, mode) as f:
                for chunk in resp.iter_content(chunk_size=chunk_size):
                    if cancel_event is not None and cancel_event.is_set():
                        return
                    if chunk:
                        f.write(chunk)
                        downloaded += len(chunk)
                        if total_size > 0:
                            pct = int(downloaded * 100 / total_size)
                            if pct != last_progress:
                                last_progress = pct
                                _emit(pct, downloaded, total_size)

            if total_size > 0 and downloaded < total_size:
                raise IOError(f"下载不完整（{self._format_size(downloaded)}/{self._format_size(total_size)}）")

            _emit(100, downloaded or total_size, total_size or downloaded)
        finally:
            if resp is not None:
                resp.close()

    def _schedule_replace(self, current_exe, new_exe, version_token="", sha256="", size=0):
        result = messagebox.askyesno(
            "更新准备就绪",
            f"新版本已下载完成！\n\n"
            f"当前程序位置:\n{current_exe}\n\n"
            f"是否立即更新并重启程序？\n\n"
            f"(程序将自动关闭、替换并重新启动)"
        )
        if not result:
            _clear_pending_update()
            if _save_pending_update(new_exe, version_token, sha256, size):
                logger.append("新版本已下载，下次启动时自动更新", "INFO")
                self._set_status_text("新版本已下载，重启后生效")
                self._tray.update_menu()
            else:
                logger.append("保存待应用更新标记失败，新版本需手动替换", "WARN")
            return
        self._run_replace_script(current_exe, new_exe)

    def _run_replace_script(self, current_exe, new_exe):
        bat_path = None
        try:
            bat_path = _create_replace_script(current_exe, new_exe, str(_pending_update_path()))
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.Popen(
                f'"{bat_path}"',
                shell=True,
                cwd=os.path.dirname(bat_path),
                env=_clean_pyi_env(),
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
    def _force_exit():
        try:
            os._exit(0)
        except Exception:
            pass

    def on_close(self):
        if app_state.config.minimize_to_tray_on_close and self._tray and self._tray._running:
            self._hide_to_tray()
            return

        self._net_watch_stop = True
        self._cache_stop.set()
        self._signal_server_stop()
        self._tray.stop()
        self._close_chat_store()
        self.root.destroy()


app = _make_presence_middleware(
    _make_security_headers_middleware(_make_upload_middleware(app)))


# ============================================================
# 待应用更新（静默下载后，下次启动替换）
# ============================================================

_PENDING_UPDATE_FILE = "update_pending.json"
_PENDING_UPDATE_MAX_AGE = 7 * 24 * 3600


def _pending_update_path() -> Path:
    return _config_dir() / _PENDING_UPDATE_FILE


def _update_version_token(asset_or_name, release_data=None):
    """取一个能被 _parse_version 解析的版本字符串（通常是资源文件名）。
    不能存 _format_version 的结果：日期版本格式化后带 '-'，_parse_version 认不出来，
    标记文件写进去，下次启动就会被当成无效标记连新包一起丢掉。
    安装包固定名 chuanzhitiao.exe 本身不含版本，必须回退到发布 tag / 标题，
    否则 token 为空会让整条静默更新路径被跳过。"""
    text = asset_or_name.get("name", "") if isinstance(asset_or_name, dict) else str(asset_or_name or "")
    if _parse_version(text) is not None:
        return text
    if isinstance(release_data, dict):
        for key in ("tag_name", "name"):
            value = str(release_data.get(key) or "")
            if value and _parse_version(value) is not None:
                return value
    return ""


def _pending_version_label(pending):
    raw = str((pending or {}).get("version") or "")
    ver = _parse_version(raw)
    return _format_version(ver) if ver else (raw or "新版本")


def _clear_pending_update(remove_exe=True):
    """删掉标记；默认连同新包一起删。只删 __update_new__ 前缀的文件，
    防止被篡改的标记把删除指向别处的用户文件。"""
    path = _pending_update_path()
    target = None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            target = str(data.get("exe") or "")
    except Exception:
        target = None
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass
    if remove_exe and target and os.path.basename(target).startswith("__update_new__"):
        try:
            os.remove(target)
        except OSError:
            pass


def _load_pending_update():
    """读取待应用更新标记。过期、损坏、版本不比当前新、新包已丢失时清掉标记并返回 None，
    否则每次启动都会对着一个无法应用的文件反复重试。"""
    path = _pending_update_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return None
    except Exception:
        _clear_pending_update(remove_exe=False)
        return None
    if not isinstance(data, dict):
        _clear_pending_update(remove_exe=False)
        return None
    exe = str(data.get("exe") or "").strip()
    version = _parse_version(data.get("version"))
    try:
        created_at = float(data.get("created_at") or 0)
    except (TypeError, ValueError):
        created_at = 0.0
    expired = created_at and (time.time() - created_at > _PENDING_UPDATE_MAX_AGE)
    if (not exe or version is None or not os.path.isfile(exe) or expired
            or not _is_version_newer(version, _get_current_version())):
        _clear_pending_update()
        return None
    return data


def _save_pending_update(exe_path: str, version: str, sha256: str = "", size: int = 0) -> bool:
    """version 必须是能被 _parse_version 解析的原始字符串；解析不了就不写标记，
    否则下次启动 _load_pending_update 会判它无效并顺手把刚下载的新包删掉。"""
    if not exe_path or _parse_version(version) is None:
        return False
    return _atomic_write_json(_pending_update_path(), {
        "exe": os.path.abspath(exe_path),
        "version": version,
        "sha256": (sha256 or "").lower(),
        "size": int(size or 0),
        "created_at": time.time(),
    }, indent=2)


def _sha256_of_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _cleanup_stale_update_files(dir_path, keep=None):
    """清理上一次更新中断后遗留的临时文件。keep 是待应用的新包，不能被误删。"""
    keep_path = os.path.abspath(keep) if keep else None
    try:
        for name in os.listdir(dir_path):
            if not (name.startswith("__update_new__") or name.startswith("__update_old__")):
                continue
            full = os.path.abspath(os.path.join(dir_path, name))
            if keep_path and full == keep_path:
                continue
            try:
                os.remove(full)
            except OSError:
                pass
    except Exception:
        pass


def _clean_pyi_env():
    env = {}
    for key, value in os.environ.items():
        upper = key.upper()
        if upper.startswith("_PYI_") or upper == "_MEIPASS2":
            continue
        env[key] = value
    return env


def _create_replace_script(current_exe, new_exe, pending_path=""):
    """等本进程退出后替换 exe 并启动新版本。
    ren/move 各重试 3 次（杀软扫描会短暂锁文件），彻底失败时回滚并启动旧版本，
    否则用户看到的是「双击没反应」。
    失败分支必须删掉 pending 标记：旧版本重启后还会再读一次标记，
    留着它就会「替换失败 → 重启 → 再替换 → 再失败」无限循环。"""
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
        f'set "PENDING={pending_path}"',
        'cd /d "%DIR%" || exit /b 1',
        ':wait_pid',
        'tasklist /fi "pid eq %PID%" 2>nul | find "%PID%" >nul',
        'if not errorlevel 1 (',
        '    ping -n 2 127.0.0.1 >nul',
        '    goto wait_pid',
        ')',
        'ping -n 2 127.0.0.1 >nul',
        'if exist "%TEMPOLD%" del /f /q "%TEMPOLD%" >nul 2>&1',
        'set "RETRY=0"',
        ':try_rename',
        'ren "%OLD%" "%TEMPOLD%"',
        'if not errorlevel 1 goto try_move',
        'set /a RETRY+=1',
        'if %RETRY% geq 3 goto failed',
        'ping -n 2 127.0.0.1 >nul',
        'goto try_rename',
        ':try_move',
        'set "RETRY=0"',
        ':try_move_loop',
        'move /y "%NEW%" "%OLD%" >nul',
        'if not errorlevel 1 goto succeeded',
        'set /a RETRY+=1',
        'if %RETRY% geq 3 goto rollback',
        'ping -n 2 127.0.0.1 >nul',
        'goto try_move_loop',
        ':rollback',
        'ren "%TEMPOLD%" "%OLD%" >nul 2>&1',
        'goto failed',
        ':succeeded',
        'del /f /q "%TEMPOLD%" >nul 2>&1',
        'if not "%PENDING%"=="" del /f /q "%PENDING%" >nul 2>&1',
        'start "" "%OLD%"',
        'del /f /q "%~f0" >nul 2>&1',
        'exit /b 0',
        ':failed',
        'if not "%PENDING%"=="" del /f /q "%PENDING%" >nul 2>&1',
        'start "" "%OLD%"',
        'del /f /q "%~f0" >nul 2>&1',
        'exit /b 1',
    ]
    with open(bat_path, "w", encoding="utf-8") as f:
        f.write("\r\n".join(script_lines))
    return bat_path


def _apply_pending_update() -> bool:
    """启动时应用已下载的新版本，返回 True 表示已启动替换脚本、调用方应立即退出进程。
    只在打包运行且程序目录可写时生效；任何一步不满足都退回正常启动，不打扰用户。"""
    if not getattr(sys, "frozen", False):
        return False
    pending = _load_pending_update()
    current_exe = os.path.abspath(sys.executable)
    exe_dir = os.path.dirname(current_exe)
    _cleanup_stale_update_files(exe_dir, keep=pending.get("exe") if pending else None)
    if not pending:
        return False
    new_exe = os.path.abspath(str(pending.get("exe") or ""))
    if not _probe_writable(Path(exe_dir)):
        logger.append("程序目录不可写，已下载的新版本无法自动替换", "WARN")
        return False
    expected_sha256 = str(pending.get("sha256") or "").lower()
    if expected_sha256:
        try:
            if _sha256_of_file(new_exe) != expected_sha256:
                logger.append("待应用的更新包校验失败，已丢弃", "WARN")
                _clear_pending_update()
                return False
        except OSError as e:
            logger.append(f"待应用的更新包读取失败，已丢弃: {e}", "WARN")
            _clear_pending_update()
            return False
    try:
        bat_path = _create_replace_script(current_exe, new_exe, str(_pending_update_path()))
        subprocess.Popen(
            f'"{bat_path}"',
            shell=True,
            cwd=os.path.dirname(bat_path),
            env=_clean_pyi_env(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception as e:
        logger.append(f"启动更新脚本失败，按旧版本继续运行: {e}", "WARN")
        return False
    logger.append(f"正在应用新版本 {_pending_version_label(pending)} ...", "INFO")
    return True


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
    parser = argparse.ArgumentParser(description='传纸条 · 局域网快传')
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

    if _apply_pending_update():
        os._exit(0)

    if args.port:
        app_state.config.fixed_port_enabled = True
        app_state.config.fixed_port = args.port

    ui = ServerUI()
    ui.root.mainloop()


if __name__ == "__main__":
    main()