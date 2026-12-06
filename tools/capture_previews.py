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
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from ctypes import wintypes
from pathlib import Path
from xml.sax.saxutils import escape

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageGrab

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

TMP_DIR = Path(tempfile.mkdtemp(prefix="czt_preview_"))
os.environ["CZT_CONFIG_DIR"] = str(TMP_DIR)

import chuanzhitiao as app

PIC_DIR = REPO_ROOT / "pic"
_WEB_VIEW = (430, 900)
_WEB_SHOTS = (
    ("pic5.PNG", "聊天页·单文件卡片", "", "single", False),
    ("pic6.PNG", "聊天页·多文件卡片", "", "batch", True),
    ("pic7.PNG", "文件列表页", "#files", None, False),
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


def _capture_web_page(url: str, target: Path, viewport: tuple[int, int],
                      expand_batch: bool = False) -> tuple[int, int]:
    """用无头浏览器截网页端；virtual-time-budget 让页面把消息和缩略图都拉完再拍。

    Windows 上新无头窗口有最小宽度（约 500px）：--window-size 小于它时页面按最小宽度排版、
    截图却按请求尺寸裁，右侧头像和昵称会被切掉。所以套一层固定宽度的 iframe——iframe 的
    视口就是请求尺寸，媒体查询跟着它走，截图后再按 iframe 尺寸裁回来。

    多文件卡片超过 3 个文件时默认折叠，只留一行标题；要拍到展开后的文件行，得先点标题。
    外壳页与内页端口不同属于跨站，外壳页读不到 iframe 的 DOM，所以额外放开
    --disable-web-security，由外壳页轮询到标题节点后触发 click。
    """
    browser = _find_browser()
    if not browser:
        raise RuntimeError("未找到 Edge/Chrome")
    target.parent.mkdir(parents=True, exist_ok=True)
    width, height = viewport
    stage = TMP_DIR / ("web_" + target.stem + ".png")
    click_script = ""
    if expand_batch:
        click_script = (
            "<script>(function(){var n=0;var t=setInterval(function(){"
            "if(++n>100){clearInterval(t);return;}"
            "var f=document.querySelector('iframe');var d=null;"
            "try{d=f&&f.contentWindow&&f.contentWindow.document;}catch(e){return;}"
            "var h=d&&d.querySelector('.chat-batch-head');"
            "if(!h){return;}clearInterval(t);h.click();},40);})();</script>"
        )
    html = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<style>html,body{margin:0;padding:0;background:#fff;overflow:hidden}</style>"
        "</head><body>"
        f"<iframe src='{url}' style='border:0;display:block;"
        f"width:{width}px;height:{height}px'></iframe>"
        f"{click_script}"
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
    ]
    if expand_batch:
        args.append("--disable-web-security")
    args.append(f"--screenshot={stage}")
    args.append(f"http://127.0.0.1:{wrapper_port}/")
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


_DEMO_MESSAGES: dict[str, list[dict]] = {}


def _apply_scene(scene: str, ui=None) -> None:
    """桌面端与网页端共用三套演示消息：换场景就是把 chat_messages 整段替换掉。

    桌面端还有运行时态：展开过的批次、上一次渲染的 key。换场景要一并复位，
    否则多文件卡片会沿用上一轮留下的折叠状态，或者新内容压根不重绘。
    """
    messages = _DEMO_MESSAGES.get(scene)
    if not messages:
        raise RuntimeError(f"预览场景 {scene} 未准备好")
    app.app_state.chat_messages = list(messages)
    app.app_state._next_chat_id = len(messages) + 1
    if ui is None:
        return
    ui._expanded_batches.clear()
    if scene == "batch":
        # 4 个文件超过自动展开阈值，默认只露 3 行；预览要拍到完整的 4 行
        for m in messages:
            batch = (m.get("file") or {}).get("batch")
            if batch:
                ui._expanded_batches.add(batch)
                break
    ui._chat_last_key = None
    ui._refresh_chat_ui()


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
        for name, label, anchor, scene, expand in _WEB_SHOTS:
            if scene:
                try:
                    _apply_scene(scene)
                except Exception as e:
                    print(f"[!] 网页端{label}场景准备失败，跳过: {e}")
                    continue
            url = f"http://127.0.0.1:{port}/{anchor}"
            try:
                size = _capture_web_page(url, stage / name, _WEB_VIEW, expand)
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
    所有图先写到暂存目录，全部成功后才覆盖 pic/，失败时旧图原样保留。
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
        _apply_scene("desk_single", self.ui)
        self._later(1200, self._shot_chat_single)

    def _shot_chat_single(self) -> None:
        self._save("pic1.PNG", "纸条页·单文件卡片")
        _apply_scene("batch", self.ui)
        self._later(900, self._shot_chat_batch)

    def _shot_chat_batch(self) -> None:
        self._save("pic2.PNG", "纸条页·多文件卡片")
        self.ui._show_page("settings")
        self._later(400, self._shot_settings)

    def _shot_settings(self) -> None:
        self._save("pic3.PNG", "设置页")
        self.ui._show_page("log")
        self._later(400, self._shot_log_final)

    def _shot_log_final(self) -> None:
        self._save("pic4.PNG", "日志页")
        PIC_DIR.mkdir(parents=True, exist_ok=True)
        for name in self.sizes:
            shutil.move(str(self.stage / name), str(PIC_DIR / name))
        keep = set(self.sizes)
        for name, _label, _anchor, _scene, _expand in _WEB_SHOTS:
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


_PHOTO_SIZE = (800, 600)


def _mix(c1, c2, t: float):
    return tuple(int(c1[i] + (c2[i] - c1[i]) * t) for i in range(3))


def _gradient(size: tuple[int, int], stops: list[tuple[float, tuple[int, int, int]]]):
    """按 [(位置 0~1, 颜色), ...] 逐行填色，避免纯色块的塑料感。"""
    w, h = size
    img = Image.new("RGB", size)
    draw = ImageDraw.Draw(img)
    for y in range(h):
        t = y / max(h - 1, 1)
        color = stops[-1][1]
        for i in range(len(stops) - 1):
            p0, c0 = stops[i]
            p1, c1 = stops[i + 1]
            if t <= p1 or i == len(stops) - 2:
                k = 0.0 if p1 <= p0 else min(1.0, max(0.0, (t - p0) / (p1 - p0)))
                color = _mix(c0, c1, k)
                break
        draw.line([(0, y), (w, y)], fill=color)
    return img


def _glow(img: Image.Image, center: tuple[int, int], radius: int,
          color: tuple[int, int, int], blur: int = 26, strength: int = 190) -> None:
    mask = Image.new("L", img.size, 0)
    ImageDraw.Draw(mask).ellipse(
        [center[0] - radius, center[1] - radius,
         center[0] + radius, center[1] + radius], fill=strength)
    mask = mask.filter(ImageFilter.GaussianBlur(blur))
    img.paste(Image.new("RGB", img.size, color), (0, 0), mask)


def _photo_sea(path: Path) -> None:
    """海边日落：天空渐变 + 太阳辉光 + 海面倒影，缩略图尺寸下像一张真照片。"""
    w, h = _PHOTO_SIZE
    horizon = int(h * 0.56)
    img = Image.new("RGB", (w, h))
    sky = _gradient((w, horizon), [(0.0, (26, 34, 80)), (0.5, (188, 92, 104)),
                                   (0.84, (244, 146, 78)), (1.0, (255, 202, 132))])
    _glow(sky, (int(w * 0.66), horizon - 30), 52, (255, 238, 186), blur=28)
    img.paste(sky, (0, 0))
    sea = _gradient((w, h - horizon), [(0.0, (248, 176, 122)), (0.14, (156, 106, 96)),
                                       (0.55, (46, 58, 82)), (1.0, (16, 24, 44))])
    img.paste(sea, (0, horizon))
    draw = ImageDraw.Draw(img)
    rnd = random.Random(7)
    for i in range(30):
        y = horizon + 4 + i * 3
        half = int(36 - i * 1.15)
        if half < 2:
            break
        x = int(w * 0.66) + rnd.randint(-12, 12)
        draw.line([(x - half, y), (x + half, y)], fill=(255, 208, 154), width=2)
    img.save(path, "JPEG", quality=86, optimize=True)


def _photo_mountain(path: Path) -> None:
    """山间清晨：三层山脊按远近压深，天空加一层薄雾。"""
    w, h = _PHOTO_SIZE
    img = _gradient((w, h), [(0.0, (62, 96, 146)), (0.42, (146, 182, 220)),
                             (0.78, (228, 228, 212)), (1.0, (250, 240, 210))])
    _glow(img, (int(w * 0.28), int(h * 0.3)), 44, (255, 250, 218), blur=24)
    draw = ImageDraw.Draw(img)
    layers = (
        (0.52, (112, 138, 164)),
        (0.64, (84, 108, 136)),
        (0.78, (52, 72, 96)),
    )
    peaks = (
        [(0, int(h * 0.62)), (int(w * 0.2), int(h * 0.36)), (int(w * 0.42), int(h * 0.6)),
         (int(w * 0.62), int(h * 0.32)), (int(w * 0.84), int(h * 0.58)), (w, int(h * 0.44))],
        [(0, int(h * 0.72)), (int(w * 0.16), int(h * 0.52)), (int(w * 0.38), int(h * 0.7)),
         (int(w * 0.58), int(h * 0.5)), (int(w * 0.8), int(h * 0.68)), (w, int(h * 0.56))],
        [(0, int(h * 0.84)), (int(w * 0.24), int(h * 0.66)), (int(w * 0.5), int(h * 0.82)),
         (int(w * 0.72), int(h * 0.62)), (w, int(h * 0.78))],
    )
    for (base, color), pts in zip(layers, peaks):
        draw.polygon(pts + [(w, h), (0, h)], fill=color)
    img.save(path, "PNG", optimize=True)


def _photo_city(path: Path) -> None:
    """城市夜景：楼宇剪影 + 零星窗灯 + 虚化光斑。"""
    w, h = _PHOTO_SIZE
    img = _gradient((w, h), [(0.0, (10, 12, 34)), (0.55, (28, 26, 62)), (1.0, (56, 34, 72))])
    rnd = random.Random(11)
    draw = ImageDraw.Draw(img)
    x = -20
    while x < w:
        bw = rnd.randint(44, 96)
        bh = rnd.randint(int(h * 0.28), int(h * 0.62))
        top = h - bh
        draw.rectangle([x, top, x + bw, h], fill=(13, 15, 30))
        for wy in range(top + 10, h - 8, 22):
            for wx in range(x + 8, x + bw - 10, 18):
                if rnd.random() < 0.55:
                    draw.rectangle([wx, wy, wx + 6, wy + 8],
                                   fill=(255, rnd.randint(198, 236), rnd.randint(130, 178)))
        x += bw + rnd.randint(2, 12)
    for _ in range(16):
        cx, cy = rnd.randint(0, w), rnd.randint(0, int(h * 0.7))
        r = rnd.randint(10, 34)
        color = rnd.choice([(255, 176, 96), (140, 190, 255), (255, 214, 150), (190, 140, 255)])
        _glow(img, (cx, cy), r, color, blur=18, strength=rnd.randint(60, 110))
    img.save(path, "JPEG", quality=86, optimize=True)


def _font(size: int, bold: bool = False):
    """文档页要像真文档：优先用系统里的微软雅黑，取不到就退回位图字体。"""
    root = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    names = ("msyhbd.ttc", "msyh.ttc") if bold else ("msyh.ttc", "msyhbd.ttc")
    for name in names:
        try:
            return ImageFont.truetype(str(root / name), size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size)
    except TypeError:
        return ImageFont.load_default()


def _doc_page(title: str, subtitle: str, lines: list[str],
              accent: tuple[int, int, int]) -> Image.Image:
    """一页白底文档：标题、正文与表格线，缩略图里一眼能认出是 PDF。"""
    size = (880, 1244)
    w, h = size
    img = Image.new("RGB", size, (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, w, 16], fill=accent)
    draw.text((72, 96), title, font=_font(48, bold=True), fill=(28, 34, 46))
    draw.text((72, 168), subtitle, font=_font(24), fill=(122, 130, 142))
    draw.line([72, 214, w - 72, 214], fill=(224, 229, 236), width=2)
    y = 252
    for line in lines:
        draw.text((72, y), line, font=_font(25), fill=(58, 66, 78))
        y += 54
    y += 26
    for row in range(6):
        top = y + row * 58
        if row == 0:
            draw.rectangle([72, top, w - 72, top + 58], fill=(240, 244, 250))
        draw.rectangle([72, top, w - 72, top + 58], outline=(214, 220, 228), width=1)
        for cx in (300, 560):
            draw.line([cx, top, cx, top + 58], fill=(214, 220, 228), width=1)
        if row:
            for cx in (84, 312, 572):
                draw.rectangle([cx, top + 24, cx + 150, top + 34], fill=(206, 212, 220))
    return img


def _write_pdf(path: Path) -> None:
    pages = [
        _doc_page("露营行程安排", "2026 年 5 月 · 青龙峡营地", [
            "第一天  14:00 集合出发，16:30 到达营地扎营",
            "第二天  08:30 环湖徒步，全程约 9 公里",
            "第三天  10:00 收营返程，途中农家午餐",
        ], (43, 87, 154)),
        _doc_page("装备与费用清单", "共 8 人 · 预算 2400 元", [
            "公用装备：天幕、炊具、照明与急救包",
            "个人装备：睡袋、防潮垫、头灯、雨衣",
            "费用按人头均摊，多退少补",
        ], (43, 87, 154)),
    ]
    pages[0].save(path, "PDF", resolution=110.0, save_all=True,
                  append_images=pages[1:], quality=88)


def _write_docx(path: Path) -> None:
    """最小可用 docx：预览只取图标与文件名，不要求 Word 打开完全合规。"""
    body = "".join(
        f"<w:p><w:r><w:t>{escape(line)}</w:t></w:r></w:p>"
        for line in ("帐篷 × 2", "折叠椅 × 4", "卡式炉 × 1", "保温箱 × 1", "垃圾袋 × 2")
    )
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:body><w:p><w:r><w:rPr><w:b/><w:sz w:val="36"/></w:rPr>'
        "<w:t>露营装备清单</w:t></w:r></w:p>"
        f"{body}</w:body></w:document>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        "</Relationships>"
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/document.xml", document)


def _write_xlsx(path: Path) -> None:
    """最小可用的 xlsx：一张预算表 + 内联字符串，Excel/WPS 都能直接打开。"""
    head = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    rows = (
        ("项目", "预算", "实际"),
        ("场地费", 200, 180),
        ("食材饮料", 320, 356),
        ("往返交通", 150, 148),
        ("装备租赁", 0, 268),
        ("合计", 670, 952),
    )

    def cell(ref: str, value) -> str:
        if isinstance(value, int):
            return f'<c r="{ref}"><v>{value}</v></c>'
        return f'<c r="{ref}" t="inlineStr"><is><t>{escape(str(value))}</t></is></c>'

    sheet_rows = "".join(
        f'<row r="{i}">' + "".join(
            cell(f"{col}{i}", value) for col, value in zip("ABC", row)
        ) + "</row>"
        for i, row in enumerate(rows, start=1)
    )
    sheet = (
        f'{head}<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{sheet_rows}</sheetData></worksheet>"
    )
    content_types = (
        f'{head}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        "</Types>"
    )
    rels = (
        f'{head}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    workbook = (
        f'{head}<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="费用预算" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    workbook_rels = (
        f'{head}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        "</Relationships>"
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("xl/workbook.xml", workbook)
        zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        zf.writestr("xl/worksheets/sheet1.xml", sheet)


def _write_pptx(path: Path) -> None:
    """最小可用的 pptx：封面 + 行程两页，PowerPoint 能打开，预览图里占一个 PPT 类型。"""
    head = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    ns_p = (
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
    )
    tree_head = (
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
        '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
    )

    def box(shape_id: int, name: str, x: int, y: int, cx: int, cy: int,
            lines: list[str], size: int, bold: bool = False) -> str:
        paras = "".join(
            f'<a:p><a:r><a:rPr lang="zh-CN" sz="{size}" b="{1 if bold else 0}" dirty="0"/>'
            f"<a:t>{escape(line)}</a:t></a:r></a:p>"
            for line in lines
        )
        return (
            f'<p:sp><p:nvSpPr><p:cNvPr id="{shape_id}" name="{name}"/>'
            '<p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>'
            f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
            f'<p:txBody><a:bodyPr wrap="square"/><a:lstStyle/>{paras}</p:txBody></p:sp>'
        )

    def slide(title: str, lines: list[str]) -> str:
        shapes = box(2, "标题", 838200, 762000, 7239000, 1143000, [title], 4000, True)
        shapes += box(3, "正文", 838200, 2286000, 7239000, 3048000, lines, 2000)
        return (
            f'{head}<p:sld {ns_p}><p:cSld><p:spTree>{tree_head}{shapes}</p:spTree></p:cSld>'
            "<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>"
        )

    slides = (
        slide("露营路线规划", ["出发：周六 08:00 东门集合", "营地：松林湖西岸", "返程：周日 16:00"]),
        slide("行程安排", ["上午：扎营 + 湖边徒步", "下午：烧烤并拍摄日落", "晚上：篝火与星空"]),
    )
    layout = (
        f'{head}<p:sldLayout {ns_p} type="blank" preserve="1">'
        '<p:cSld name="空白"><p:spTree>' + tree_head + "</p:spTree></p:cSld>"
        "<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>"
    )
    master = (
        f'{head}<p:sldMaster {ns_p}><p:cSld><p:spTree>' + tree_head + "</p:spTree></p:cSld>"
        '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2"'
        ' accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6"'
        ' hlink="hlink" folHlink="folHlink"/>'
        '<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst>'
        "</p:sldMaster>"
    )
    theme = (
        f'{head}<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="Office">'
        '<a:themeElements><a:clrScheme name="Office">'
        '<a:dk1><a:srgbClr val="000000"/></a:dk1><a:lt1><a:srgbClr val="FFFFFF"/></a:lt1>'
        '<a:dk2><a:srgbClr val="44546A"/></a:dk2><a:lt2><a:srgbClr val="E7E6E6"/></a:lt2>'
        '<a:accent1><a:srgbClr val="4472C4"/></a:accent1><a:accent2><a:srgbClr val="ED7D31"/></a:accent2>'
        '<a:accent3><a:srgbClr val="A5A5A5"/></a:accent3><a:accent4><a:srgbClr val="FFC000"/></a:accent4>'
        '<a:accent5><a:srgbClr val="5B9BD5"/></a:accent5><a:accent6><a:srgbClr val="70AD47"/></a:accent6>'
        '<a:hlink><a:srgbClr val="0563C1"/></a:hlink><a:folHlink><a:srgbClr val="954F72"/></a:folHlink>'
        '</a:clrScheme><a:fontScheme name="Office">'
        '<a:majorFont><a:latin typeface="Calibri Light"/><a:ea typeface=""/><a:cs typeface=""/></a:majorFont>'
        '<a:minorFont><a:latin typeface="Calibri"/><a:ea typeface=""/><a:cs typeface=""/></a:minorFont>'
        '</a:fontScheme><a:fmtScheme name="Office"><a:fillStyleLst>'
        '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
        '<a:solidFill><a:schemeClr val="phClr"><a:tint val="50000"/></a:schemeClr></a:solidFill>'
        '<a:solidFill><a:schemeClr val="phClr"><a:shade val="50000"/></a:schemeClr></a:solidFill>'
        '</a:fillStyleLst><a:lnStyleLst>'
        '<a:ln w="6350" cap="flat" cmpd="sng" algn="ctr"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:prstDash val="solid"/></a:ln>'
        '<a:ln w="12700" cap="flat" cmpd="sng" algn="ctr"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:prstDash val="solid"/></a:ln>'
        '<a:ln w="19050" cap="flat" cmpd="sng" algn="ctr"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:prstDash val="solid"/></a:ln>'
        '</a:lnStyleLst><a:effectStyleLst>'
        '<a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle>'
        '<a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst><a:bgFillStyleLst>'
        '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
        '<a:solidFill><a:schemeClr val="phClr"><a:tint val="95000"/></a:schemeClr></a:solidFill>'
        '<a:solidFill><a:schemeClr val="phClr"><a:shade val="90000"/></a:schemeClr></a:solidFill>'
        "</a:bgFillStyleLst></a:fmtScheme></a:themeElements></a:theme>"
    )
    presentation = (
        f'{head}<p:presentation {ns_p}>'
        '<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
        '<p:sldIdLst>'
        + "".join(f'<p:sldId id="{256 + i}" r:id="rId{2 + i}"/>' for i in range(len(slides)))
        + "</p:sldIdLst>"
        '<p:sldSz cx="9144000" cy="6858000"/><p:notesSz cx="6858000" cy="9144000"/>'
        "</p:presentation>"
    )
    content_types = (
        f'{head}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
        '<Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/>'
        '<Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>'
        '<Override PartName="/ppt/slides/slide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
        '<Override PartName="/ppt/slides/slide2.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
        '<Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>'
        "</Types>"
    )
    root_rels = (
        f'{head}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>'
        "</Relationships>"
    )
    pres_rels = (
        f'{head}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="slideMasters/slideMaster1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide1.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide2.xml"/>'
        "</Relationships>"
    )
    master_rels = (
        f'{head}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="../theme/theme1.xml"/>'
        "</Relationships>"
    )
    layout_rels = (
        f'{head}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="../slideMasters/slideMaster1.xml"/>'
        "</Relationships>"
    )
    slide_rels = (
        f'{head}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
        "</Relationships>"
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("ppt/presentation.xml", presentation)
        zf.writestr("ppt/_rels/presentation.xml.rels", pres_rels)
        zf.writestr("ppt/slideMasters/slideMaster1.xml", master)
        zf.writestr("ppt/slideMasters/_rels/slideMaster1.xml.rels", master_rels)
        zf.writestr("ppt/slideLayouts/slideLayout1.xml", layout)
        zf.writestr("ppt/slideLayouts/_rels/slideLayout1.xml.rels", layout_rels)
        zf.writestr("ppt/theme/theme1.xml", theme)
        for i, xml in enumerate(slides, start=1):
            zf.writestr(f"ppt/slides/slide{i}.xml", xml)
            zf.writestr(f"ppt/slides/_rels/slide{i}.xml.rels", slide_rels)


def _write_zip(path: Path, photos: list[Path]) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as zf:
        for photo in photos:
            zf.write(photo, f"露营照片/{photo.name}")


def _seed_demo_files(work_dir: Path) -> dict[str, dict]:
    """预览图里放真实照片 + 常见文档类型：缩略图、类型色块、文件列表都比纯色块耐看。"""
    photos = [work_dir / "海边日落.jpg", work_dir / "山间清晨.png", work_dir / "城市夜景.jpg"]
    _photo_sea(photos[0])
    _photo_mountain(photos[1])
    _photo_city(photos[2])

    pdf = work_dir / "露营行程安排.pdf"
    docx = work_dir / "露营装备清单.docx"
    xlsx = work_dir / "露营费用预算.xlsx"
    pptx = work_dir / "露营路线图.pptx"
    bundle = work_dir / "露营资料包.zip"
    _write_pdf(pdf)
    _write_docx(docx)
    _write_xlsx(xlsx)
    _write_pptx(pptx)
    _write_zip(bundle, photos)

    def info(path: Path) -> dict:
        return {"name": path.name, "size": path.stat().st_size, "batch": ""}

    return {
        "sea": info(photos[0]),
        "mountain": info(photos[1]),
        "city": info(photos[2]),
        "pdf": info(pdf),
        "docx": info(docx),
        "xlsx": info(xlsx),
        "pptx": info(pptx),
        "zip": info(bundle),
    }


def _messages(entries: list[tuple], base: float) -> list[dict]:
    return [
        {
            "id": i + 1,
            "direction": direction,
            "sender": "127.0.0.1" if direction == "in" else "",
            "text": text,
            "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(base + offset)),
            **({"file": file_info} if file_info else {}),
        }
        for i, (direction, text, file_info, offset) in enumerate(entries)
    ]


def _build_demo_messages(files: dict[str, dict], base: float) -> dict[str, list[dict]]:
    """三套演示消息：网页端单文件卡片页、桌面端单文件卡片页、两端共用的多文件卡片页。

    两端分组规则一致：180 秒内同发送方、同 batch 的连续文件会并成一张多文件卡片。
    所以单文件卡片页靠时间差拆开（每张间隔 200 秒，又不跨 300 秒的时间分隔条），
    多文件卡片页反过来把四个文件塞进同一个 batch。

    单文件页两端条数不同是聊天区高度决定的：网页端是 430x900 的手机视口，六张卡片
    刚好填满；桌面端 760x680 的聊天区只有 566px，内联大图（240x180）一张就占 238px，
    六张卡片会撑到 703px 把顶部卡片切掉。桌面端因此只放三张卡片 + 一张内联照片，
    照片也正好保留「图片内联展示」这个卖点。
    """
    def pick(key: str, batch: str) -> dict:
        return {**files[key], "batch": batch}

    single = [
        ("out", "", pick("pdf", "single-pdf"), -1000),
        ("out", "", pick("docx", "single-docx"), -800),
        ("out", "", pick("xlsx", "single-xlsx"), -600),
        ("out", "", pick("sea", "single-sea"), -400),
        ("out", "", pick("zip", "single-zip"), -200),
        ("out", "", pick("pptx", "single-pptx"), 0),
    ]
    desk_single = [
        ("out", "", pick("pdf", "single-pdf"), -800),
        ("out", "", pick("docx", "single-docx"), -600),
        ("out", "", pick("xlsx", "single-xlsx"), -400),
        ("out", "", pick("sea", "single-sea"), -200),
    ]
    batch = [
        ("in", "露营要用的资料整理好了，一起发你", None, -70),
        ("out", "", pick("pdf", "batch-all"), -62),
        ("out", "", pick("docx", "batch-all"), -60),
        ("out", "", pick("sea", "batch-all"), -58),
        ("out", "", pick("pptx", "batch-all"), -56),
        ("out", "收到，晚上碰头", None, -40),
    ]
    return {
        "single": _messages(single, base),
        "desk_single": _messages(desk_single, base),
        "batch": _messages(batch, base),
    }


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

        demo_files = _seed_demo_files(work_dir)
        _DEMO_MESSAGES.update(_build_demo_messages(demo_files, time.time()))

        stage = tmp_dir / "shots"
        stage.mkdir()
        web_shots = _capture_web(stage)

        _apply_scene("desk_single")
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