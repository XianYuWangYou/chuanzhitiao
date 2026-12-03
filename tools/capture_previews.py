r"""自动截取主窗口各页面，覆盖写入 pic/picN.PNG 预览图。

release.py 在发布前会自动调用；也可单独运行：
    .\.venv\Scripts\python.exe tools\capture_previews.py

截图在临时配置目录下进行，不会读取或改动仓库里的 config.json / chat.db。
"""

from __future__ import annotations

import ctypes
import http.server
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from ctypes import wintypes
from pathlib import Path

from PIL import Image, ImageDraw, ImageGrab

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

TMP_DIR = Path(tempfile.mkdtemp(prefix="czt_preview_"))
os.environ["CZT_CONFIG_DIR"] = str(TMP_DIR)

import chuanzhitiao as app

PIC_DIR = REPO_ROOT / "pic"
_WEB_VIEW = (430, 900)
_WEB_SHOTS = (
    ("pic4.PNG", "聊天页", ""),
    ("pic5.PNG", "文件列表页", "#files"),
)
_BROWSER_CANDIDATES = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
)
_PREVIEW_NAME_RE = re.compile(r"^pic\d+\.(png|jpe?g)$", re.IGNORECASE)
_PW_RENDERFULLCONTENT = 0x00000002


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


def _patch_app() -> None:
    """把截图场景不需要的副作用全部关掉：托盘、联网检查、更新检查、网卡监听。"""
    real_set_mode = app.ctk.set_appearance_mode
    app.ctk.set_appearance_mode = lambda mode: real_set_mode("light")

    app.TrayIcon.start = lambda self: None
    app.ServerUI._start_update_check = lambda self: None
    app.ServerUI._check_net_access_async = lambda self: None
    app.ServerUI._check_captive_async = lambda self: None
    app.ServerUI._start_network_watch = lambda self: None
    app.messagebox.showerror = lambda *a, **k: None


def _pump(root, seconds: float) -> None:
    """不进入 mainloop，手动驱动 Tk 事件循环，让 after 回调与重绘都跑起来。"""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            root.update()
        except Exception:
            return
        time.sleep(0.01)


def _top_hwnd(root) -> int:
    user32 = ctypes.windll.user32
    hwnd = root.winfo_id()
    parent = user32.GetParent(hwnd)
    return parent or hwnd


def _window_rect(hwnd: int) -> wintypes.RECT:
    rect = wintypes.RECT()
    ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return rect


def _visible_frame(hwnd: int, rect: wintypes.RECT) -> wintypes.RECT:
    """DWM 可见边框：Windows 10/11 的 GetWindowRect 会带上左右透明的缩放边框。"""
    frame = wintypes.RECT()
    try:
        ctypes.windll.dwmapi.DwmGetWindowAttribute(
            hwnd, 9, ctypes.byref(frame), ctypes.sizeof(frame)
        )
    except Exception:
        return rect
    if frame.right <= frame.left or frame.bottom <= frame.top:
        return rect
    return frame


def _capture_window(hwnd: int) -> Image.Image:
    """用 PrintWindow 抓整窗（含标题栏），不受遮挡影响，也不需要窗口在最前。"""
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    rect = _window_rect(hwnd)
    width = rect.right - rect.left
    height = rect.bottom - rect.top
    if width <= 0 or height <= 0:
        raise RuntimeError(f"窗口尺寸异常: {width}x{height}")

    hwnd_dc = user32.GetWindowDC(hwnd)
    mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
    bitmap = gdi32.CreateCompatibleBitmap(hwnd_dc, width, height)
    old_obj = gdi32.SelectObject(mem_dc, bitmap)
    try:
        if not user32.PrintWindow(hwnd, mem_dc, _PW_RENDERFULLCONTENT):
            user32.PrintWindow(hwnd, mem_dc, 0)

        header = _BITMAPINFOHEADER()
        header.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        header.biWidth = width
        header.biHeight = -height
        header.biPlanes = 1
        header.biBitCount = 32
        header.biCompression = 0
        buffer = ctypes.create_string_buffer(width * height * 4)
        gdi32.GetDIBits(mem_dc, bitmap, 0, height, buffer, ctypes.byref(header), 0)
        image = Image.frombuffer("RGB", (width, height), bytes(buffer), "raw", "BGRX", 0, 1)
    finally:
        gdi32.SelectObject(mem_dc, old_obj)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, hwnd_dc)

    frame = _visible_frame(hwnd, rect)
    left = max(frame.left - rect.left, 0)
    top = max(frame.top - rect.top, 0)
    right = max(rect.right - frame.right, 0)
    bottom = max(rect.bottom - frame.bottom, 0)
    if left or top or right or bottom:
        image = image.crop((left, top, width - right, height - bottom))
    return image


def _looks_blank(img: Image.Image) -> bool:
    gray = img.convert("L").resize((24, 24))
    low, high = gray.getextrema()
    return high - low < 8


def _capture_page(root, hwnd: int, target: Path) -> tuple[int, int]:
    image = _capture_window(hwnd)
    if _looks_blank(image):
        root.lift()
        _pump(root, 0.4)
        rect = _visible_frame(hwnd, _window_rect(hwnd))
        image = ImageGrab.grab(
            bbox=(rect.left, rect.top, rect.right, rect.bottom), all_screens=True
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    image.save(target, "PNG", optimize=True)
    return image.size


def _find_browser() -> str:
    """优先用环境变量指定的浏览器，其次找本机 Edge/Chrome，都没有则返回空串。"""
    override = os.environ.get("CZT_PREVIEW_BROWSER", "").strip()
    if override and Path(override).is_file():
        return override
    for candidate in _BROWSER_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    for name in ("msedge", "chrome"):
        found = shutil.which(name)
        if found:
            return found
    return ""


def _serve_wrapper(html: str) -> tuple[http.server.ThreadingHTTPServer, int]:
    """把外壳页挂到 127.0.0.1 上，让 iframe 与被截图页面同站。

    外壳页放在 file:// 上时，iframe 指向 http://127.0.0.1 就属于跨站，Chromium 会把它放进
    独立渲染进程，--virtual-time-budget 推不动它：截图时内页 JS 还没跑完，聊天记录和文件
    列表全是空的、#files 也不会生效。同站 iframe 共用一个进程，虚拟时间才会一起推进。
    """
    body = html.encode("utf-8")

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def _capture_web_page(url: str, target: Path, viewport: tuple[int, int]) -> tuple[int, int]:
    """用无头浏览器截网页端；virtual-time-budget 让页面把消息和缩略图都拉完再拍。

    Windows 上新无头窗口有最小宽度（约 500px）：--window-size 小于它时页面按最小宽度排版、
    截图却按请求尺寸裁，右侧头像和昵称会被切掉。所以套一层固定宽度的 iframe——iframe 的
    视口就是请求尺寸，媒体查询跟着它走，截图后再按 iframe 尺寸裁回来。
    """
    browser = _find_browser()
    if not browser:
        raise RuntimeError("未找到 Edge/Chrome")
    target.parent.mkdir(parents=True, exist_ok=True)
    width, height = viewport
    stage = TMP_DIR / ("web_" + target.stem + ".png")
    html = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<style>html,body{margin:0;padding:0;background:#fff;overflow:hidden}</style>"
        "</head><body>"
        f"<iframe src='{url}' style='border:0;display:block;"
        f"width:{width}px;height:{height}px'></iframe>"
        "</body></html>"
    )
    server, wrapper_port = _serve_wrapper(html)
    profile = TMP_DIR / ("browser_" + target.stem)
    args = [
        browser,
        "--headless=new",
        "--disable-gpu",
        "--hide-scrollbars",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--disable-sync",
        f"--user-data-dir={profile}",
        f"--window-size={width + 60},{height + 60}",
        "--virtual-time-budget=5000",
        f"--screenshot={stage}",
        f"http://127.0.0.1:{wrapper_port}/",
    ]
    try:
        subprocess.run(
            args, timeout=90, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
    finally:
        server.shutdown()
        server.server_close()
    if not stage.is_file():
        raise RuntimeError("浏览器没有生成截图文件")
    with Image.open(stage) as img:
        if _looks_blank(img):
            raise RuntimeError("截图内容为空")
        shot = img.convert("RGB").crop((0, 0, width, height))
    if _looks_blank(shot):
        raise RuntimeError("截图内容为空")
    shot.save(target, "PNG", optimize=True)
    return shot.size


def _capture_web(stage: Path) -> list[tuple[str, tuple[int, int]]]:
    """网页端截图：单独起一个 uvicorn，按标签页逐个拍，不经过 Tk 窗口。

    桌面截图要在 Tk 主循环里跑，而无头浏览器从 Tk 回调里拉起来会让整个进程被系统
    直接杀掉（退出码 0xCFFFFFFF），所以网页端挪到建窗之前单独完成。
    """
    import uvicorn

    shots: list[tuple[str, tuple[int, int]]] = []
    port, sock, err = app.open_listen_socket(None)
    if sock is None:
        print(f"[!] 无法分配端口，跳过网页端截图: {err}")
        return shots
    config = uvicorn.Config(
        app.app, host="127.0.0.1", port=port, log_level="warning", log_config=None
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [sock]}, name="preview-uvicorn", daemon=True
    )
    thread.start()
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if server.started:
                break
            if not thread.is_alive():
                raise RuntimeError("uvicorn 启动失败")
            time.sleep(0.05)
        else:
            raise RuntimeError("uvicorn 启动超时")
        for name, label, anchor in _WEB_SHOTS:
            url = f"http://127.0.0.1:{port}/{anchor}"
            try:
                size = _capture_web_page(url, stage / name, _WEB_VIEW)
            except Exception as e:
                print(f"[!] 网页端{label}截图失败，跳过: {e}")
                continue
            shots.append((name, size))
            print(f"[OK] pic/{name} 网页端{label} {size[0]}x{size[1]}")
    except Exception as e:
        print(f"[!] 网页端截图失败，跳过: {e}")
        return shots
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        app.close_listen_socket(sock)
    return shots


def _remove_stale_previews(keep: set[str]) -> list[str]:
    removed: list[str] = []
    if not PIC_DIR.exists():
        return removed
    for path in sorted(PIC_DIR.iterdir()):
        if path.is_file() and _PREVIEW_NAME_RE.match(path.name) and path.name not in keep:
            path.unlink()
            removed.append(path.name)
    return removed


class _CaptureJob:
    """在主线程 mainloop 里按顺序切页并截图。

    必须用 mainloop 而不是 update()：uvicorn 线程里的 logger.append 会走 root.after，
    主线程不在 mainloop 时 Tk 会抛 "main thread is not in main loop"，服务根本起不来。
    四张图先写到暂存目录，全部成功后才覆盖 pic/，失败时旧图原样保留。
    """

    def __init__(self, ui, stage: Path):
        self.ui = ui
        self.stage = stage
        self.hwnd = 0
        self.failed = False
        self.sizes: dict[str, tuple[int, int]] = {}

    def start(self) -> None:
        self._later(900, self._step_chat)
        self.ui.root.after(60000, self._on_timeout)

    def _later(self, ms: int, fn) -> None:
        def run() -> None:
            try:
                fn()
            except Exception as e:
                self.failed = True
                print(f"[X] 截图失败: {e}")
                self.ui.root.quit()

        self.ui.root.after(ms, run)

    def _on_timeout(self) -> None:
        if self.sizes:
            return
        self.failed = True
        print("[X] 截图超时，旧预览图保持不变")
        self.ui.root.quit()

    def _step_chat(self) -> None:
        self.hwnd = _top_hwnd(self.ui.root)
        if not self.ui.server_running:
            print("[!] 服务未能启动，侧栏二维码将显示占位提示")
        self.ui._show_page("chat")
        self._later(600, self._shot_chat)

    def _shot_chat(self) -> None:
        self._save("pic1.PNG", "纸条页")
        self.ui._show_page("settings")
        self._later(400, self._shot_settings)

    def _shot_settings(self) -> None:
        self._save("pic2.PNG", "设置页")
        self.ui._show_page("log")
        self._later(400, self._shot_log_final)

    def _shot_log_final(self) -> None:
        self._save("pic3.PNG", "日志页")
        PIC_DIR.mkdir(parents=True, exist_ok=True)
        for name in self.sizes:
            shutil.move(str(self.stage / name), str(PIC_DIR / name))
        keep = set(self.sizes)
        for name, _label, _anchor in _WEB_SHOTS:
            if name not in keep and (PIC_DIR / name).is_file():
                keep.add(name)
        removed = _remove_stale_previews(keep)
        if removed:
            print(f"[OK] 已清理旧预览图: {', '.join(removed)}")
        self.ui.root.quit()

    def _save(self, name: str, label: str) -> None:
        size = _capture_page(self.ui.root, self.hwnd, self.stage / name)
        self.sizes[name] = size
        print(f"[OK] pic/{name} {label} {size[0]}x{size[1]}")


def _seed_web_device() -> None:
    """网页端顶栏的昵称与头像读自 devices.json；不种一份预览图里就只有裸 IP + 默认图案。"""
    ip = "127.0.0.1"
    app.app_state.devices.set_name(ip, "小王的手机")
    art = Image.new("RGB", (256, 256), (58, 156, 172))
    draw = ImageDraw.Draw(art)
    draw.ellipse((52, 58, 100, 106), fill=(255, 255, 255))
    draw.ellipse((156, 58, 204, 106), fill=(255, 255, 255))
    draw.arc((60, 100, 196, 206), 25, 155, fill=(255, 255, 255), width=14)
    buf = io.BytesIO()
    art.save(buf, "PNG")
    app.app_state.devices.set_avatar(ip, buf.getvalue())


def main() -> int:
    tmp_dir = TMP_DIR
    ui = None
    try:
        _patch_app()

        config = app.ConfigManager(str(tmp_dir / "config.json"))
        work_dir = tmp_dir / "work"
        work_dir.mkdir(parents=True, exist_ok=True)
        config.save_directory = str(work_dir)
        app.app_state.config = config
        _seed_web_device()

        batch = "preview-batch"
        demo_files = []
        for name, color in (("旅行照片.jpg", (64, 128, 200)),
                            ("夜景.png", (24, 24, 64)),
                            ("海边.jpg", (32, 160, 170))):
            img = Image.new("RGB", (96, 72), color)
            ImageDraw.Draw(img).rectangle([8, 8, 88, 64], outline=(255, 255, 255), width=2)
            img.save(work_dir / name)
            demo_files.append({"name": name, "size": (work_dir / name).stat().st_size,
                               "batch": batch})

        base = time.time()
        demo = [
            ("in", "在吗？刚才拍的照片发我一份", None, -180),
            ("out", "", demo_files[0], -120),
            ("out", "", demo_files[1], -119),
            ("out", "", demo_files[2], -118),
            ("in", "收到了，谢谢！", None, -60),
        ]
        app.app_state.chat_messages = [
            {
                "id": i + 1,
                "direction": direction,
                "text": text,
                "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(base + offset)),
                **({"file": file_info} if file_info else {}),
            }
            for i, (direction, text, file_info, offset) in enumerate(demo)
        ]
        app.app_state._next_chat_id = len(app.app_state.chat_messages) + 1

        stage = tmp_dir / "shots"
        stage.mkdir()
        web_shots = _capture_web(stage)

        ui = app.ServerUI()
        ui.root.geometry("760x680")
        job = _CaptureJob(ui, stage)
        for name, size in web_shots:
            job.sizes[name] = size
        job.start()
        ui.root.mainloop()
        return 1 if job.failed else 0
    except Exception as e:
        print(f"[X] 截图失败: {e}")
        return 1
    finally:
        if ui is not None:
            try:
                ui.root.destroy()
            except Exception:
                pass
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())