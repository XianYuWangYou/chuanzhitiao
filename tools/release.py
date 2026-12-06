# ===== 本文件由同步脚本生成，请勿手改 =====
# 通用逻辑: 同级共享仓库的 release/core.py（目录名不限，与项目仓库同级）
# 项目配置: tools/release.toml
# 更新方式: 在共享仓库的 release 目录执行  python sync.py
# =====
r"""发布脚本（通用核心）：一键打包并发布新版本到 Gitee，并镜像到 GitHub。

> 通用核心。项目差异全部在 tools/release.toml，本文件不含任何项目名。
> 本文件由同级共享仓库的 release/sync.py 同步到各项目的 tools/release.py，请勿手改项目里的副本。

流程：自动判定版本号 → 构建 → 上传安装包到新的 Gitee Release → 删除旧 Release（节省仓库空间）
→ 生成 update.json 清单 → 自动截图更新 pic/ 并同步 README 预览图 → 提交并推送清单到仓库
→ 在 GitHub 建同名 Release 并上传同一个安装包（失败只警告，不影响 Gitee 发布）。

GitHub 只是备用下载渠道：客户端更新清单（update.json）始终指向 Gitee。Gitee 的仓库镜像
只同步 commit 与 tag，Release 附件（exe）不在 Git 里，所以必须由本脚本单独调 GitHub API 上传。
镜像同步有延迟且不可控，因此分支与版本 tag 由脚本用 token 直推 GitHub，再建 Release；
直推失败才退回等镜像，避免整个 GitHub 段被延迟拖死。

版本号由脚本自动决定，无需手动指定：读取 version.txt 的当前版本，再根据上次发布以来的
提交记录判定递增类型。major 只认不兼容变更与架构里程碑，minor 只认标注 [minor] 或明确的
新模块，其余（含 feat: 与「新增」）一律 patch——配套增强和 UI 微调也常写成 feat:，
按 feat 就升 minor 会把次版本号烧光，让版本号失去区分能力。
判定为 patch 但存在疑似新功能的提交时，确认环节会提示一句，输入 m 即改按 minor 发布。

用法（在项目根目录执行）：
  python tools\release.py                    # 全自动：判定版本 + 打包 + 发布（最常用）
  python tools\release.py --pack-only        # 只打包，不上传（产物在 output 目录）
  python tools\release.py --bump minor       # 强制按指定类型递增（覆盖自动判定）
  python tools\release.py --version 1.2.0    # 指定版本号（仅用于特殊场景）
  python tools\release.py --no-build         # 不打包，直接发布 output 目录中已有的 exe
  python tools\release.py --dry-run          # 只打印发布计划
  python tools\release.py --notes "修复若干问题" --skip-git
  python tools\release.py --keep 1           # 发布后只保留最新 N 个 Release（默认 1）
  python tools\release.py --keep-exe         # 发布后保留本地安装包（默认删除）
  python tools\release.py --yes              # 跳过版本号确认（自动化场景）
  python tools\release.py --no-github        # 只发 Gitee，不同步 GitHub 镜像
  python tools\release.py --github-only      # 只补发 GitHub（按 update.json，不打包不改 Git）

Gitee Token 获取顺序：--token 参数 → 环境变量 GITEE_TOKEN → 项目根目录 .gitee_token → 交互输入。
Token 在 Gitee「设置 → 私人令牌」生成，勾选 projects 权限即可。
GitHub Token 获取顺序：--github-token 参数 → 环境变量 GITHUB_TOKEN → 项目根目录 .github_token，
缺失时只跳过 GitHub 同步，不阻断发布。配置里没有 [github] 段时同样跳过。
"""
import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import requests

ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = ROOT / "tools" / "release.toml"


def _load_config() -> dict:
    try:
        import tomllib
    except ImportError:
        raise SystemExit(
            "[X] 需要 Python 3.11+ 才能读取 release.toml\n"
            "    请用仓库内的 .venv 运行: .\\.venv\\Scripts\\python.exe tools\\release.py"
        )
    if not CONFIG_FILE.exists():
        raise SystemExit(
            f"[X] 找不到项目配置: {CONFIG_FILE}\n"
            "    请在该项目 tools/ 下创建 release.toml（模板见共享仓库 release/release.toml.example）"
        )
    try:
        with open(CONFIG_FILE, "rb") as f:
            return tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise SystemExit(f"[X] release.toml 格式有误: {e}")


CFG = _load_config()

APP_NAME = str(CFG["app"]["name"])
SCRIPT = ROOT / str(CFG["app"]["script"])
EXE_NAME = str(CFG["app"]["exe_name"])
VERSION_FILE = ROOT / str(CFG["app"].get("version_file", "version.txt"))
MANIFEST_FILE = ROOT / str(CFG["app"].get("manifest_file", "update.json"))
README_FILE = ROOT / str(CFG["app"].get("readme_file", "README.md"))
PIC_DIR = ROOT / str(CFG["app"].get("pic_dir", "pic"))
DEFAULT_VERSION = str(CFG["app"].get("default_version", "1.0.0"))
_icon_rel = str(CFG["app"].get("icon") or "")
ICON = ROOT / _icon_rel if _icon_rel else None

OUTPUT_DIR = ROOT / "output"
BUILD_DIR = ROOT / "build"
TOKEN_FILE = ROOT / ".gitee_token"
GITHUB_TOKEN_FILE = ROOT / ".github_token"

GITEE_OWNER = str(CFG["gitee"]["owner"])
GITEE_REPO = str(CFG["gitee"]["repo"])
GITEE_BRANCH = str(CFG.get("branch", "main"))
API_BASE = f"https://gitee.com/api/v5/repos/{GITEE_OWNER}/{GITEE_REPO}"
RELEASE_PAGE = f"https://gitee.com/{GITEE_OWNER}/{GITEE_REPO}/releases"

GH = CFG.get("github") or {}
GITHUB_OWNER = str(GH.get("owner") or "")
GITHUB_REPO = str(GH.get("repo") or "")
GITHUB_ENABLED = bool(GITHUB_OWNER and GITHUB_REPO)
GH_API_BASE = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}"
GH_UPLOAD_BASE = f"https://uploads.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}"
GH_REMOTE_URL = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}.git"
GH_RELEASE_PAGE = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases"
GITHUB_SYNC_WAIT_SECONDS = 180

PKG = CFG.get("package") or {}
MIN_EXE_MB = int(PKG.get("min_exe_mb", 8))
MAX_EXE_MB = int(PKG.get("max_exe_mb", 120))
ADD_DATA = [str(x) for x in (PKG.get("add_data") or [])]
REQUIRE_NONEMPTY = [str(x) for x in (PKG.get("require_nonempty") or [])]

PREVIEW_LABELS = {str(k).lower(): str(v) for k, v in (CFG.get("preview_labels") or {}).items()}

_BREAKING_RE = re.compile(
    r"breaking[\s-]?change|不兼容|破坏性|里程碑|\[major\]|^[a-z]+(?:\([^)]*\))?!",
    re.IGNORECASE | re.MULTILINE,
)
_MINOR_RE = re.compile(
    r"\[minor\]|新模块|独立模块|新增模块",
    re.IGNORECASE,
)
_FEATURE_HINT_RE = re.compile(
    r"^feat(?:\([^)]*\))?\s*:|^feature\b|新功能|新增",
    re.IGNORECASE | re.MULTILINE,
)
_RELEASE_COMMIT_RE = re.compile(r"^发布\s*v?\d", re.IGNORECASE)


def read_version() -> str:
    if not VERSION_FILE.exists():
        VERSION_FILE.write_text(DEFAULT_VERSION + "\n", encoding="utf-8")
        return DEFAULT_VERSION
    for line in VERSION_FILE.read_text(encoding="utf-8").splitlines():
        value = line.strip()
        if value:
            return value
    return DEFAULT_VERSION


def write_version(version: str) -> None:
    VERSION_FILE.write_text(version + "\n", encoding="utf-8")


def normalize_version(version: str) -> str:
    value = version.strip().lstrip("vV")
    if not re.match(r"^\d+(\.\d+){1,3}$", value):
        raise ValueError(f"版本号格式不合法: {version}（示例: 1.0.0）")
    return value


def bump_version(version: str, part: str) -> str:
    numbers = [int(x) for x in version.split(".")]
    while len(numbers) < 3:
        numbers.append(0)
    index = {"major": 0, "minor": 1, "patch": 2}[part]
    numbers[index] += 1
    for i in range(index + 1, 3):
        numbers[i] = 0
    return ".".join(str(n) for n in numbers)


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


SIZE_DRIFT_WARN_RATIO = 0.25


def validate_package(exe: Path) -> list:
    """校验安装包是否完整：体积落在合理区间、必需资源存在、与上一版体积无异常跳变。
    返回问题列表，空列表表示通过（体积跳变只提示，不算失败）。"""
    problems = []
    for rel in REQUIRE_NONEMPTY:
        path = ROOT / rel
        if not path.exists():
            problems.append(f"缺少必需资源: {path}")
        elif path.is_dir() and not any(path.iterdir()):
            problems.append(f"资源目录为空: {path}")

    size = exe.stat().st_size
    mb = size / 1024 / 1024
    if mb < MIN_EXE_MB:
        problems.append(
            f"安装包仅 {mb:.1f} MB，低于 {MIN_EXE_MB} MB 下限，疑似缺少 --add-data 资源"
        )
    elif mb > MAX_EXE_MB:
        problems.append(
            f"安装包达 {mb:.1f} MB，超出 {MAX_EXE_MB} MB 上限，疑似误打包了构建缓存"
        )

    prev_size = 0
    if MANIFEST_FILE.exists():
        try:
            prev = json.loads(MANIFEST_FILE.read_text(encoding="utf-8"))
            prev_size = int(prev.get("size") or 0)
        except (OSError, ValueError, TypeError):
            prev_size = 0
    if prev_size > 0:
        drift = (size - prev_size) / prev_size
        if abs(drift) > SIZE_DRIFT_WARN_RATIO:
            word = "增大" if drift > 0 else "缩小"
            print(
                f"[!] 安装包体积较上一版{word} {abs(drift) * 100:.0f}%"
                f"（{prev_size / 1024 / 1024:.1f} MB → {mb:.1f} MB），请确认资源是否完整"
            )
    return problems


def exe_path_of() -> Path:
    """安装包固定名，不带版本号。带版本号会让升级后文件名长期与实际版本不符，
    版本信息只在 tag 与 update.json 里。"""
    return OUTPUT_DIR / EXE_NAME


_PREVIEW_LINE_RE = re.compile(r"^!\[[^\]]*\]\(pic/[^)]*\)$", re.IGNORECASE | re.MULTILINE)
_PREVIEW_START = "<!-- preview:start -->"
_PREVIEW_END = "<!-- preview:end -->"
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}


def _natural_key(name: str):
    """按文件名里的数字自然排序，让 pic2 排在 pic10 前面。"""
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", name)]


def collect_preview_images() -> list:
    if not PIC_DIR.exists():
        return []
    images = [p for p in PIC_DIR.iterdir() if p.is_file() and p.suffix.lower() in _IMAGE_SUFFIXES]
    images.sort(key=lambda p: _natural_key(p.name))
    return [p.name for p in images]


def _preview_line(name: str) -> str:
    label = PREVIEW_LABELS.get(name.lower(), "预览")
    return f"![{label}](pic/{name})"


def sync_readme_previews() -> tuple:
    """把 README 的预览图列表同步为 pic/ 目录里的实际图片，返回 (是否有改动, 说明)。"""
    if not README_FILE.exists():
        return False, f"未找到 {README_FILE.name}，跳过预览图同步"
    names = collect_preview_images()
    if not names:
        return False, f"{PIC_DIR.name}/ 中没有图片，跳过预览图同步"

    block = "\n".join(_preview_line(name) for name in names)
    text = README_FILE.read_text(encoding="utf-8")

    if _PREVIEW_START in text and _PREVIEW_END in text:
        head, rest = text.split(_PREVIEW_START, 1)
        _, tail = rest.split(_PREVIEW_END, 1)
        new_text = f"{head}{_PREVIEW_START}\n{block}\n{_PREVIEW_END}{tail}"
    else:
        matches = list(_PREVIEW_LINE_RE.finditer(text))
        if not matches:
            return False, f"{README_FILE.name} 中没有预览图行，跳过同步"
        new_text = text[:matches[0].start()] + block + text[matches[-1].end():]

    if new_text == text:
        return False, f"预览图已是最新（{len(names)} 张）"
    README_FILE.write_text(new_text, encoding="utf-8")
    return True, f"已同步 {README_FILE.name} 预览图（{len(names)} 张）"


def capture_previews() -> int:
    """调用 tools/capture_previews.py 自动截图，覆盖 pic/ 下的预览图，返回进程返回码。
    项目没有该脚本时返回非 0，调用方只警告、沿用现有图片，不阻断发布。"""
    script = ROOT / "tools" / "capture_previews.py"
    if not script.exists():
        print(f"[!] 未找到截图脚本 {script.name}，跳过自动截图")
        return 1
    print("[*] 自动截取预览图...")
    return subprocess.run([sys.executable, str(script)], cwd=str(ROOT)).returncode


def cleanup_build_artifacts() -> None:
    if BUILD_DIR.exists():
        shutil.rmtree(BUILD_DIR, ignore_errors=True)
    for spec in ROOT.glob("*.spec"):
        try:
            spec.unlink()
        except OSError:
            pass


def acquire_build_lock(timeout: int = 600) -> bool:
    """同一台机器并行跑两次发布时 PyInstaller 共用 build/：先完成的那个清理掉整个目录，
    后启动的那个在 Analysis 阶段就 FileNotFoundError（报 base_library.zip 缺失），
    看起来像打包坏了。用独占创建锁文件串行化，让第二个进程老实等着。"""
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    lock = BUILD_DIR / ".lock"
    deadline = time.time() + timeout
    waited = False
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            return True
        except FileExistsError:
            if not waited:
                print("[*] 检测到另一个发布进程正在打包，等待锁 ...")
                waited = True
            if time.time() >= deadline:
                print(f"[!] 等待打包锁超时：{lock}（确认无其他发布进程后可手动删除该文件）")
                return False
            time.sleep(2)


def release_build_lock() -> None:
    try:
        (BUILD_DIR / ".lock").unlink()
    except OSError:
        pass


def prune_output_dir(keep: Path | None = None) -> None:
    """清理 output 目录里的历史安装包，keep 指定的文件保留。
    安装包上传到 Release 后本地已无保留价值，留着只会白占磁盘。"""
    if not OUTPUT_DIR.exists():
        return
    removed = 0
    for f in sorted(OUTPUT_DIR.glob("*.exe")):
        if keep is not None and f.resolve() == keep.resolve():
            continue
        try:
            f.unlink()
            removed += 1
        except OSError as e:
            print(f"[!] 删除 {f.name} 失败：{e}")
    if removed:
        print(f"[OK] 已清理 {removed} 个本地安装包")
    try:
        if not any(OUTPUT_DIR.iterdir()):
            OUTPUT_DIR.rmdir()
    except OSError:
        pass


def _add_data_args() -> list:
    """把配置里的 add_data 展开成 PyInstaller 参数：文件落到打包根，目录整体落成同名子目录。"""
    args = []
    for rel in ADD_DATA:
        path = ROOT / rel
        if not path.exists():
            print(f"[!] add_data 源不存在，已跳过: {path}")
            continue
        dest = "." if path.is_file() else path.name
        args += ["--add-data", f"{path};{dest}"]
    return args


def build_exe() -> int:
    """用 PyInstaller 打包出 output/<exe_name>，返回进程返回码。"""
    if not SCRIPT.exists():
        print(f"[X] 找不到源文件: {SCRIPT}")
        return 1
    if ICON is not None and not ICON.exists():
        print(f"[X] 找不到图标文件: {ICON}")
        return 1

    name = EXE_NAME[:-4] if EXE_NAME.lower().endswith(".exe") else EXE_NAME
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
    ]
    if ICON is not None:
        cmd += ["--icon", str(ICON)]
    cmd += _add_data_args()
    cmd += [
        "--name", name,
        "--distpath", str(OUTPUT_DIR),
        "--workpath", str(BUILD_DIR),
        "--specpath", str(ROOT),
        str(SCRIPT),
    ]
    print("[*] 执行:", " ".join(f'"{c}"' if " " in c else c for c in cmd))
    if not acquire_build_lock():
        return 1
    try:
        rc = subprocess.run(cmd).returncode
        if rc == 0:
            # 清理必须在锁内完成：先放锁再删 build/，下一个进程可能刚建好目录就被删。
            cleanup_build_artifacts()
    finally:
        release_build_lock()
    return rc


def load_token(cli_token: str) -> str:
    token = (cli_token or "").strip()
    if not token:
        token = (os.environ.get("GITEE_TOKEN") or "").strip()
    if not token and TOKEN_FILE.exists():
        token = TOKEN_FILE.read_text(encoding="utf-8").strip()
    if not token:
        print("未检测到 Gitee Token。请在 Gitee「设置 → 私人令牌」生成，勾选 projects 权限。")
        try:
            token = input("请输入 Gitee Token: ").strip()
        except (EOFError, KeyboardInterrupt):
            raise SystemExit("[X] 已取消")
        if not token:
            raise SystemExit("[X] 未提供 Token")
        try:
            answer = input(f"是否保存到 {TOKEN_FILE.name} 以便下次使用？[y/N] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if answer == "y":
            TOKEN_FILE.write_text(token + "\n", encoding="utf-8")
            print(f"[OK] Token 已保存到 {TOKEN_FILE}")
    return token


def api_request(method: str, path: str, token: str, timeout=60, **kwargs):
    params = kwargs.pop("params", {})
    params["access_token"] = token
    return requests.request(method, f"{API_BASE}{path}", params=params, timeout=timeout, **kwargs)


def ensure_ok(resp, action: str) -> None:
    if resp.status_code in (200, 201, 204):
        return
    detail = ""
    try:
        data = resp.json()
        detail = data.get("message") or json.dumps(data, ensure_ascii=False)[:300]
    except Exception:
        detail = (resp.text or "").strip()[:300]
    hint = ""
    if resp.status_code in (401, 403):
        hint = "\n提示：请确认 Token 有效，且已勾选 projects 权限。"
    raise RuntimeError(f"{action} 失败（HTTP {resp.status_code}）：{detail}{hint}")


def verify_token(token: str) -> str:
    resp = api_request("GET", "/releases", token, params={"per_page": 1})
    ensure_ok(resp, "校验 Token")
    try:
        info = requests.get("https://gitee.com/api/v5/user", params={"access_token": token}, timeout=20)
        if info.status_code == 200:
            return info.json().get("name") or info.json().get("login") or ""
    except Exception:
        pass
    return ""


def list_releases(token: str) -> list:
    releases = []
    page = 1
    while page <= 10:
        resp = api_request(
            "GET", "/releases", token,
            params={"per_page": 100, "page": page, "direction": "desc"},
        )
        ensure_ok(resp, "获取发布列表")
        data = resp.json()
        if not isinstance(data, list) or not data:
            break
        releases.extend(data)
        if len(data) < 100:
            break
        page += 1
    return releases


def _drop_local_tag(tag: str) -> None:
    run_git(["tag", "-d", tag])


def delete_gitee_tag(token: str, tag: str) -> bool:
    """删远端 tag：先走 API，接口不可靠时退回删远端 ref。
    只调 API 时 Gitee 偶发 404 而 tag 实际仍在，旧 tag 就这样一路累积。"""
    try:
        resp = api_request("DELETE", f"/tags/{tag}", token)
        if resp.status_code in (200, 201, 204):
            _drop_local_tag(tag)
            return True
    except Exception:
        pass
    result = run_git(["push", "origin", "--delete", tag])
    combined = (result.stdout + result.stderr).lower()
    if result.returncode == 0 or "remote ref does not exist" in combined or "不存在" in combined:
        _drop_local_tag(tag)
        return True
    print(f"[!] 删除 tag {tag} 失败：{(result.stderr or result.stdout).strip()}，可手动执行: git push origin --delete {tag}")
    return False


def delete_release(token: str, release: dict) -> None:
    rel_id = release.get("id")
    tag = release.get("tag_name") or ""
    resp = api_request("DELETE", f"/releases/{rel_id}", token)
    if resp.status_code not in (200, 201, 204, 404):
        ensure_ok(resp, f"删除发布 {tag}")
    if tag:
        delete_gitee_tag(token, tag)


def prune_gitee_tags(token: str, keep_tags: set) -> None:
    """删除保留集合之外的 v* tag。Release 附件删了、tag 还留着的话，
    tag 会随每次发版无限累积，也让本地 fetch 越来越慢。"""
    try:
        resp = api_request("GET", "/tags", token, params={"per_page": 100})
        if resp.status_code != 200:
            return
        items = resp.json()
    except Exception:
        return
    if not isinstance(items, list):
        return
    for item in items:
        name = (item or {}).get("name") or ""
        if not name or name in keep_tags or not re.match(r"v\d", name):
            continue
        print(f"[*] 清理多余 tag {name}")
        delete_gitee_tag(token, name)


def create_release(token: str, version: str, notes: str) -> dict:
    tag = f"v{version}"
    payload = {
        "tag_name": tag,
        "name": f"v{version}",
        "body": notes,
        "target_commitish": GITEE_BRANCH,
        "prerelease": False,
    }
    resp = api_request("POST", "/releases", token, json=payload)
    ensure_ok(resp, "创建发布")
    data = resp.json()
    if not isinstance(data, dict) or not data.get("id"):
        raise RuntimeError(f"创建发布返回数据异常：{data}")
    return data


def _curl_upload(url: str, token: str, exe: Path) -> bool:
    """Gitee 大文件 multipart 偶发 SSLEOFError（服务端提前断连），退回 curl 重传一次。"""
    curl = shutil.which("curl")
    if not curl:
        print("[!] 未找到 curl，无法自动重传，请手动上传安装包")
        return False
    cmd = [
        curl, "-sS", "-X", "POST", f"{url}?access_token={token}",
        "-F", f"file=@{exe};type=application/octet-stream",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    except Exception as e:
        print(f"[!] curl 重传异常：{e}")
        return False
    if proc.returncode == 0:
        print("[OK] curl 重传完成")
        return True
    print(f"[!] curl 重传失败（返回码 {proc.returncode}）：{(proc.stderr or proc.stdout).strip()[:300]}")
    return False


def upload_asset(token: str, release_id, exe: Path) -> dict:
    print(f"[*] 正在上传 {exe.name}（{exe.stat().st_size / 1024 / 1024:.1f} MB）...")
    path = f"/releases/{release_id}/attach_files"
    try:
        with open(exe, "rb") as f:
            resp = api_request(
                "POST", path, token,
                timeout=(30, 900),
                files={"file": (exe.name, f, "application/octet-stream")},
            )
    except requests.exceptions.RequestException as e:
        print(f"[!] 上传中断（{e}）")
        if not _curl_upload(f"{API_BASE}{path}", token, exe):
            raise RuntimeError(f"上传安装包失败：{e}")
        return {}
    try:
        ensure_ok(resp, "上传安装包")
    except RuntimeError as e:
        raise RuntimeError(f"{e}\n提示：若提示仓库容量不足，请先删除旧 Release 或调小 --keep。")
    return resp.json() if resp.text else {}


def verify_download(url: str, expected_size: int) -> bool:
    try:
        resp = requests.get(url, stream=True, timeout=60, allow_redirects=True)
        if resp.status_code != 200:
            resp.close()
            return False
        size = int(resp.headers.get("content-length", 0) or 0)
        resp.close()
        return size == expected_size
    except Exception:
        return False


def load_github_token(cli_token: str) -> str:
    token = (cli_token or "").strip()
    if not token:
        token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    if not token and GITHUB_TOKEN_FILE.exists():
        token = GITHUB_TOKEN_FILE.read_text(encoding="utf-8").strip()
    return token


def gitee_branch_sha(token: str) -> str:
    """取 Gitee 目标分支当前指向的提交。Gitee Release 的 tag 就打在这个提交上，
    GitHub 的 Release tag 必须落在同一个提交，否则镜像推同名 tag 时会因指向不同被拒。"""
    try:
        resp = api_request("GET", f"/branches/{GITEE_BRANCH}", token, timeout=20)
        if resp.status_code == 200:
            sha = ((resp.json() or {}).get("commit") or {}).get("sha") or ""
            if sha:
                return sha
    except Exception:
        pass
    local = run_git(["rev-parse", "HEAD"])
    return local.stdout.strip() if local.returncode == 0 else ""


def github_request(method: str, path: str, token: str, timeout=60, **kwargs):
    headers = kwargs.pop("headers", {})
    headers.setdefault("Authorization", f"Bearer {token}")
    headers.setdefault("Accept", "application/vnd.github+json")
    headers.setdefault("User-Agent", f"{GITHUB_REPO}-release")
    return requests.request(method, f"{GH_API_BASE}{path}", headers=headers, timeout=timeout, **kwargs)


def github_ensure_ok(resp, action: str) -> None:
    if resp.status_code in (200, 201, 204):
        return
    detail = ""
    try:
        detail = (resp.json() or {}).get("message") or ""
    except Exception:
        detail = (resp.text or "").strip()[:300]
    raise RuntimeError(f"{action} 失败（HTTP {resp.status_code}）：{detail}")


def wait_github_commit(token: str, sha: str, timeout: int) -> bool:
    """Gitee 镜像有延迟，GitHub 上还没有该提交时建 Release 会直接 422。"""
    if not sha:
        return True
    deadline = time.time() + timeout
    while True:
        try:
            resp = github_request("GET", f"/commits/{sha}", token, timeout=20)
            if resp.status_code == 200:
                return True
        except Exception:
            pass
        if time.time() >= deadline:
            return False
        time.sleep(5)


def list_github_releases(token: str) -> list:
    releases = []
    page = 1
    while page <= 10:
        resp = github_request("GET", "/releases", token, params={"per_page": 100, "page": page})
        github_ensure_ok(resp, "获取 GitHub 发布列表")
        data = resp.json()
        if not isinstance(data, list) or not data:
            break
        releases.extend(data)
        if len(data) < 100:
            break
        page += 1
    return releases


def delete_github_release(token: str, release: dict) -> None:
    rel_id = release.get("id")
    tag = release.get("tag_name") or ""
    resp = github_request("DELETE", f"/releases/{rel_id}", token)
    if resp.status_code not in (200, 204, 404):
        github_ensure_ok(resp, f"删除 GitHub 发布 {tag}")
    if tag:
        # 先删 Release 再删 tag ref，顺序反过来会留下指向空 Release 的 tag。
        try:
            resp = github_request("DELETE", f"/git/refs/tags/{tag}", token)
            if resp.status_code not in (200, 204, 404, 422):
                print(f"[!] 删除 GitHub tag {tag} 失败（HTTP {resp.status_code}）")
        except Exception as e:
            print(f"[!] 删除 GitHub tag {tag} 失败：{e}")


def retry_network(action: str, fn, attempts: int = 3, delay: int = 5):
    """网络抖动（连接重置、超时）重试几次，避免一次失败就要人工 --github-only 补救。
    只包住幂等或可安全重入的调用，不做通用兜底。"""
    last_error = None
    for index in range(1, attempts + 1):
        try:
            return fn()
        except (requests.exceptions.RequestException, RuntimeError) as e:
            last_error = e
            if index < attempts:
                print(f"[!] {action}失败（第 {index}/{attempts} 次）：{e}，{delay}s 后重试")
                time.sleep(delay)
    raise last_error


def push_refs_to_github(token: str, version: str, tag_sha: str) -> bool:
    """直接把分支与版本 tag 推到 GitHub，不等 Gitee 的异步镜像。
    镜像延迟不可控（实测曾超过 180 秒的等待上限），等不到就只能跳过，发布链路因此断掉。"""
    if not token:
        return False
    branch = run_git(["rev-parse", "--abbrev-ref", "HEAD"]).stdout.strip()
    if not branch or branch == "HEAD":
        branch = GITEE_BRANCH
    tag = f"v{version}"
    tag_ref = f"refs/tags/{tag}"
    refs = [f"HEAD:refs/heads/{branch}"]
    local_tag = run_git(["rev-parse", tag_ref])
    if local_tag.returncode == 0 and local_tag.stdout.strip():
        # 优先推本地 tag ref：Gitee 上是 annotated tag，只有推同一个对象两边 ref 才完全一致。
        refs.append(f"{tag_ref}:{tag_ref}")
    elif tag_sha:
        # 本地没有该 tag 时用提交号直推，--github-only 场景下可保持本地仓库只读。
        refs.append(f"{tag_sha}:{tag_ref}")

    def do_push():
        auth = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        return run_git([
            "-c", f"http.extraheader=Authorization: Basic {auth}",
            "push", GH_REMOTE_URL, *refs,
        ])

    result = do_push()
    if result.returncode != 0 and "already exists" in (result.stderr or "").lower():
        # 远端 tag 已存在：指向同一提交就视为成功；否则删掉 ref 再推一次。
        remote = run_git(["ls-remote", GH_REMOTE_URL, tag_ref])
        remote_sha = remote.stdout.split()[0] if remote.returncode == 0 and remote.stdout.strip() else ""
        if remote_sha and remote_sha in (tag_sha, local_tag.stdout.strip()):
            print(f"[OK] GitHub 已有 {tag}（指向同一提交），无需重推")
            return True
        resp = github_request("DELETE", f"/git/refs/tags/{tag}", token)
        if resp.status_code in (200, 204, 404):
            result = do_push()
    if result.returncode != 0:
        print(f"[!] 推送 GitHub 失败：{(result.stderr or result.stdout).strip()}")
        return False
    print(f"[OK] 已推送 {branch} 与 {tag} 到 GitHub")
    return True


def create_github_release(token: str, version: str, notes: str) -> dict:
    """tag 由 push_refs_to_github 先行推上去，这里不再传 target_commitish：
    tag 已存在时再给该参数，GitHub 会返回 HTTP 500。"""
    tag = f"v{version}"
    payload = {
        "tag_name": tag,
        "name": tag,
        "body": notes,
        "draft": False,
        "prerelease": False,
    }
    resp = github_request("POST", "/releases", token, json=payload)
    if resp.status_code == 422:
        # 重试或补发时该 tag 上可能已有 Release，复用而不是让整条链路断掉。
        for rel in list_github_releases(token):
            if rel.get("tag_name") == tag:
                return rel
    github_ensure_ok(resp, "创建 GitHub 发布")
    data = resp.json()
    if not isinstance(data, dict) or not data.get("id"):
        raise RuntimeError(f"创建 GitHub 发布返回数据异常：{data}")
    return data


def _curl_upload_github(url: str, token: str, exe: Path) -> bool:
    """与 Gitee 同样的 SSLEOFError 在 GitHub 上传时也会出现，退回 curl 重传一次。"""
    curl = shutil.which("curl")
    if not curl:
        print("[!] 未找到 curl，无法自动重传，请手动上传安装包")
        return False
    cmd = [
        curl, "-sS", "-X", "POST", url,
        "-H", f"Authorization: Bearer {token}",
        "-H", "Accept: application/vnd.github+json",
        "-H", f"User-Agent: {GITHUB_REPO}-release",
        "-H", "Content-Type: application/octet-stream",
        "--data-binary", f"@{exe}",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    except Exception as e:
        print(f"[!] curl 重传异常：{e}")
        return False
    if proc.returncode == 0:
        print("[OK] curl 重传完成")
        return True
    print(f"[!] curl 重传失败（返回码 {proc.returncode}）：{(proc.stderr or proc.stdout).strip()[:300]}")
    return False


def upload_github_asset(token: str, release_id, exe: Path) -> dict:
    print(f"[*] 正在上传 {exe.name} 到 GitHub（{exe.stat().st_size / 1024 / 1024:.1f} MB）...")
    url = f"{GH_UPLOAD_BASE}/releases/{release_id}/assets?name={quote(exe.name)}"
    try:
        with open(exe, "rb") as f:
            resp = requests.post(
                f"{GH_UPLOAD_BASE}/releases/{release_id}/assets",
                params={"name": exe.name},
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                    "User-Agent": f"{GITHUB_REPO}-release",
                    "Content-Type": "application/octet-stream",
                },
                data=f,
                timeout=(30, 900),
            )
    except requests.exceptions.RequestException as e:
        print(f"[!] 上传中断（{e}）")
        if not _curl_upload_github(url, token, exe):
            raise RuntimeError(f"上传 GitHub 安装包失败：{e}")
        return {}
    github_ensure_ok(resp, "上传 GitHub 安装包")
    return resp.json() if resp.text else {}


def prune_github_releases(token: str, keep: int) -> None:
    releases = list_github_releases(token)
    releases.sort(key=lambda r: (r.get("created_at") or ""), reverse=True)
    kept = 0
    for rel in releases:
        kept += 1
        if kept <= keep:
            continue
        print(f"[*] 清理 GitHub 旧发布 {rel.get('tag_name')}（id={rel.get('id')}）")
        try:
            delete_github_release(token, rel)
        except Exception as e:
            print(f"[!] GitHub 清理失败：{e}")


def github_publish(token: str, version: str, notes: str, exe: Path, target_sha: str,
                   keep: int, prune: bool = True) -> bool:
    """把安装包同步到 GitHub 镜像仓库。GitHub 只是备用下载渠道，
    任何失败都只警告、不阻断 Gitee 发布。"""
    if not GITHUB_ENABLED:
        print("[!] release.toml 未配置 [github]，跳过 GitHub 同步")
        return False
    if not token:
        print(f"[!] 未检测到 GitHub Token，跳过 GitHub 同步（{GITHUB_TOKEN_FILE.name} 或环境变量 GITHUB_TOKEN）")
        return False
    tag = f"v{version}"
    try:
        # 先删同 tag 旧发布（连带删掉 tag ref），否则直推 tag 会因远端已存在被拒。
        for rel in list_github_releases(token):
            if rel.get("tag_name") == tag:
                print(f"[*] 删除 GitHub 同 Tag 的旧发布（id={rel.get('id')}）")
                delete_github_release(token, rel)

        if not push_refs_to_github(token, version, target_sha):
            # 直推失败多半是历史分叉或网络问题，退回等 Gitee 镜像，别让整条链路断掉。
            print("[*] 改用等待 Gitee 镜像同步 ...")
            if not wait_github_commit(token, target_sha, GITHUB_SYNC_WAIT_SECONDS):
                print(f"[!] GitHub 尚未镜像到提交 {target_sha[:8]}，跳过 GitHub Release")
                print("    镜像同步后执行: python tools\\release.py --github-only")
                return False

        release = retry_network("创建 GitHub 发布",
                                lambda: create_github_release(token, version, notes))
        retry_network("上传 GitHub 安装包",
                      lambda: upload_github_asset(token, release.get("id"), exe))

        url = f"{GH_RELEASE_PAGE}/download/{tag}/{exe.name}"
        verified = False
        for _ in range(3):
            if verify_download(url, exe.stat().st_size):
                verified = True
                break
            time.sleep(5)
        if verified:
            print("[OK] GitHub 下载地址校验通过")
        else:
            print("[!] GitHub 下载地址校验未通过（CDN 可能尚未生效），请稍后手动确认")

        if prune:
            prune_github_releases(token, keep)
        return True
    except (RuntimeError, requests.exceptions.RequestException) as e:
        print(f"[!] GitHub 同步失败：{e}")
        print("    可稍后执行: python tools\\release.py --github-only")
        return False


def sync_local_tags() -> None:
    """远端旧 Release 与其 tag 已按 --keep 清理，本地 tag 用 --prune-tags 对齐，避免本地累积。"""
    result = run_git(["fetch", "--tags", "--prune", "--prune-tags", "origin"])
    if result.returncode != 0:
        print(f"[!] 同步远端 tag 失败：{result.stderr.strip()}")


def gitee_tag_sha(tag: str) -> str:
    """从 Gitee 公开标签列表里取 tag 指向的提交，补发 GitHub Release 时用来对齐 tag。"""
    try:
        resp = requests.get(f"{API_BASE}/tags", params={"per_page": 100}, timeout=20)
        if resp.status_code == 200:
            for item in resp.json() or []:
                if item.get("name") == tag:
                    return (item.get("commit") or {}).get("sha") or ""
    except Exception:
        pass
    return ""


def download_file(url: str, dest: Path) -> bool:
    try:
        with requests.get(url, stream=True, timeout=(30, 600)) as resp:
            if resp.status_code != 200:
                print(f"[X] 下载失败（HTTP {resp.status_code}）：{url}")
                return False
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(dest.suffix + ".part")
            with open(tmp, "wb") as f:
                for chunk in resp.iter_content(1024 * 256):
                    if chunk:
                        f.write(chunk)
            os.replace(tmp, dest)
        return True
    except Exception as e:
        print(f"[X] 下载失败：{e}")
        return False


def run_github_only(args) -> int:
    """只把 update.json 描述的版本补发到 GitHub：补历史版本、或 GitHub 同步失败后重试。
    不碰 Gitee、不碰 Git，也不清理 GitHub 上的其他 Release。"""
    if not GITHUB_ENABLED:
        print("[X] release.toml 未配置 [github]，--github-only 无意义")
        return 1
    if not MANIFEST_FILE.exists():
        print(f"[X] 找不到 {MANIFEST_FILE.name}")
        return 1
    try:
        manifest = json.loads(MANIFEST_FILE.read_text(encoding="utf-8"))
        version = normalize_version(str(manifest.get("version") or ""))
    except (OSError, ValueError) as e:
        print(f"[X] 读取清单失败：{e}")
        return 1

    exe = OUTPUT_DIR / (manifest.get("file") or EXE_NAME)
    if not exe.exists():
        print(f"[*] 本地无安装包，从 Gitee 下载：{manifest.get('url')}")
        if not download_file(str(manifest.get("url") or ""), exe):
            return 1

    expected = (manifest.get("sha256") or "").strip().lower()
    if expected and sha256_of(exe).lower() != expected:
        print("[X] 安装包 SHA256 与清单不一致，已中止（删掉该文件后重试）")
        return 1
    print(f"[OK] 安装包校验通过: {exe.name}（{exe.stat().st_size / 1024 / 1024:.1f} MB）")

    token = load_github_token(args.github_token)
    notes = (args.notes or "").strip() or (manifest.get("notes") or "")
    tag = f"v{version}"
    target = gitee_tag_sha(tag)
    if not github_publish(token, version, notes, exe, target, args.keep, prune=False):
        return 1
    print(f"[OK] GitHub Release 已就绪: {GH_RELEASE_PAGE}/tag/{tag}")
    return 0


def write_manifest(version: str, exe: Path, download_url: str, notes: str) -> dict:
    manifest = {
        "version": version,
        "tag": f"v{version}",
        "title": f"v{version}",
        "file": exe.name,
        "url": download_url,
        "size": exe.stat().st_size,
        "sha256": sha256_of(exe),
        "notes": notes,
        "published_at": datetime.now().strftime("%Y-%m-%d"),
        "release_url": f"{RELEASE_PAGE}/tag/v{version}",
    }
    MANIFEST_FILE.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def run_git(args: list) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )


def commits_since_last_release() -> list:
    """返回上次发布以来的提交，每项为 (标题, 正文)。
    以 version.txt 最后一次被修改的提交为分界，不依赖 tag 是否已同步到本地仓库。"""
    base = run_git(["log", "-n", "1", "--format=%H", "--", VERSION_FILE.name])
    if base.returncode != 0 or not base.stdout.strip():
        return []
    base_sha = base.stdout.strip()
    log = run_git(["log", f"{base_sha}..HEAD", "--format=%s%x1f%b%x1e"])
    if log.returncode != 0:
        return []
    commits = []
    for entry in log.stdout.split("\x1e"):
        if not entry.strip():
            continue
        parts = entry.split("\x1f")
        subject = parts[0].strip()
        body = parts[1].strip() if len(parts) > 1 else ""
        if subject:
            commits.append((subject, body))
    return commits


def meaningful_commits() -> list:
    """过滤掉发布脚本自身生成的提交（如「发布 v1.0.1」），只保留真实改动。"""
    return [c for c in commits_since_last_release() if not _RELEASE_COMMIT_RE.match(c[0])]


def ambiguous_feature_subject() -> str:
    """找出第一个疑似新功能、却没有标注 [minor] 的提交标题，没有则返回空串。
    用于发布前提示作者「这条可能是新模块」，避免从「minor 太激进」滑到「minor 永不触发」。"""
    for subject, _ in meaningful_commits():
        if _FEATURE_HINT_RE.search(subject):
            return subject
    return ""


def detect_bump() -> tuple:
    """根据上次发布以来的提交自动判定递增类型，返回 (类型, 判定依据)。
    规则：不兼容变更 / 架构里程碑 → major；标注 [minor] 或明确是新模块 → minor；
    其余（含 feat:、新增、修复、重构）→ patch。"""
    commits = meaningful_commits()
    if not commits:
        return "patch", "未发现上次发布后的新提交，默认递增补丁号"
    for subject, body in commits:
        if _BREAKING_RE.search(subject) or _BREAKING_RE.search(body):
            return "major", f"检测到不兼容变更「{subject}」"
    for subject, body in commits:
        if _MINOR_RE.search(subject) or _MINOR_RE.search(body):
            return "minor", f"检测到新模块「{subject}」"
    hint = ambiguous_feature_subject()
    if hint:
        return "patch", f"共 {len(commits)} 个提交，未标注新模块，按 patch 处理（含「{hint}」）"
    return "patch", f"共 {len(commits)} 个修复或增强类提交"


def default_notes() -> str:
    commits = meaningful_commits()
    if commits:
        return "\n".join(f"- {subject}" for subject, _ in commits[:20])
    result = run_git(["log", "-n", "8", "--pretty=format:- %s"])
    if result.returncode != 0 or not result.stdout.strip():
        return "新版本发布"
    lines = [
        line for line in result.stdout.splitlines()
        if line.strip() and not _RELEASE_COMMIT_RE.match(line.lstrip("- "))
    ]
    return "\n".join(lines) if lines else "新版本发布"


def git_publish(version: str, skip_git: bool) -> bool:
    if skip_git:
        print("[!] 已跳过 Git 提交，请自行提交并推送 version.txt 与 update.json")
        return False

    remote = run_git(["remote", "get-url", "origin"])
    if remote.returncode == 0 and GITEE_REPO not in remote.stdout:
        print(f"[!] 远程仓库地址为 {remote.stdout.strip()}，与目标仓库 {GITEE_REPO} 不一致")
        print(f"    建议执行: git remote set-url origin https://gitee.com/{GITEE_OWNER}/{GITEE_REPO}.git")

    branch = run_git(["rev-parse", "--abbrev-ref", "HEAD"]).stdout.strip() or GITEE_BRANCH
    if branch != GITEE_BRANCH:
        print(f"[!] 当前分支为 {branch}，清单将推送到该分支（客户端读取的是 {GITEE_BRANCH} 分支）")

    add_paths = [str(VERSION_FILE.name), str(MANIFEST_FILE.name)]
    if README_FILE.exists():
        add_paths.append(README_FILE.name)
    if PIC_DIR.exists():
        add_paths.append(PIC_DIR.name)
    add = run_git(["add", *add_paths])
    if add.returncode != 0:
        print(f"[X] git add 失败：{add.stderr.strip()}")
        return False

    commit = run_git(["commit", "-m", f"发布 v{version}"])
    if commit.returncode != 0:
        combined = (commit.stdout + commit.stderr).lower()
        if "nothing to commit" in combined or "无文件要提交" in combined:
            print("[*] version.txt / update.json 无变化，跳过提交")
        else:
            print(f"[X] git commit 失败：{commit.stderr.strip() or commit.stdout.strip()}")
            return False

    push = run_git(["push", "origin", branch])
    if push.returncode != 0:
        print(f"[X] git push 失败：{push.stderr.strip() or push.stdout.strip()}")
        print(f"    请手动执行: git push origin {branch}")
        return False

    print(f"[OK] 已推送 version.txt、update.json 与 README 预览图到 {branch} 分支")
    return True


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=f"发布 {APP_NAME} 新版本到 Gitee（版本号自动递增）")
    parser.add_argument("--bump", choices=["major", "minor", "patch"], help="强制指定递增类型（默认自动判定）")
    parser.add_argument("--version", help="强制指定版本号（如 1.2.0，仅特殊场景使用）")
    parser.add_argument("--no-build", action="store_true", help="跳过打包，直接发布 output 目录中已有的 exe")
    parser.add_argument("--pack-only", action="store_true", help="只打包到 output 目录，不上传不发布")
    parser.add_argument("--notes", help="发布说明（默认取上次发布以来的提交记录）")
    parser.add_argument("--notes-file", help="从文件读取发布说明")
    parser.add_argument("--token", help="Gitee 私人令牌")
    parser.add_argument("--github-token", help="GitHub 私人令牌（默认读 .github_token / GITHUB_TOKEN）")
    parser.add_argument("--no-github", "--skip-github", dest="no_github", action="store_true",
                        help="只发 Gitee，不同步 GitHub 镜像")
    parser.add_argument("--github-only", action="store_true",
                        help="按 update.json 把当前版本补发到 GitHub（补历史版本或同步失败后重试）")
    parser.add_argument("--keep", type=int, default=1, help="发布后保留最新的 Release 与 tag 数量（默认 1）")
    parser.add_argument("--keep-exe", action="store_true", help="发布成功后保留本地安装包（默认删除，避免 output 目录堆积）")
    parser.add_argument("--skip-git", action="store_true", help="不自动提交推送 version.txt / update.json")
    parser.add_argument("--dry-run", action="store_true", help="只打印发布计划，不实际发布")
    parser.add_argument("--yes", action="store_true", help="跳过发布前的版本号确认")
    return parser.parse_args()


def resolve_version(args) -> tuple:
    """决定本次发布的版本号，返回 (版本号, 说明文本, 可选备选版本)。
    备选版本只在「自动判定为 patch、但有疑似新功能提交」时给出，供确认环节改按 minor。"""
    current = read_version()

    if args.no_build:
        return current, f"跳过打包，沿用 version.txt 中的版本 {current}", None

    if args.version:
        try:
            version = normalize_version(args.version)
        except ValueError as e:
            raise SystemExit(f"[X] {e}")
        return version, f"手动指定版本 {version}", None

    try:
        base = normalize_version(current)
    except ValueError as e:
        raise SystemExit(
            f"[X] version.txt 中的版本无法自动递增：{e}\n"
            f"    请先把 version.txt 改为语义化版本（如 1.0.0）"
        )

    if args.bump:
        part, reason = args.bump, "手动指定递增类型"
    else:
        part, reason = detect_bump()
    version = bump_version(base, part)

    alt = None
    if part == "patch" and not args.bump:
        hint = ambiguous_feature_subject()
        if hint:
            alt = (bump_version(base, "minor"), hint)
    return version, f"版本递增 {base} → {version}（{part}：{reason}）", alt


def confirm_version(version: str, alt: tuple | None = None) -> tuple:
    """发布前确认版本号，直接回车即确认当前版本。返回 (是否继续, 最终版本号)。
    有备选 minor 时输入 m 改按 minor，回车仍是 patch。"""
    if alt:
        minor_version, hint = alt
        print(f"[?] 「{hint}」疑似新功能，但提交信息里没有 [minor] 或「新模块」，本次按 patch 处理")
        prompt = f"[?] 确认 v{version}？回车=patch，输入 m 改为 v{minor_version} [Enter/m] "
    else:
        prompt = f"[?] 即将使用版本 v{version}，确认继续？[Y/n] "
    try:
        answer = input(prompt).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return False, version
    if alt and answer in ("m", "minor"):
        return True, alt[0]
    return answer in ("", "y", "yes", "是", "确认"), version


def main() -> int:
    args = parse_args()
    if args.keep < 1:
        print("[X] --keep 至少为 1")
        return 1
    if args.pack_only and args.no_build:
        print("[X] --pack-only 与 --no-build 不能同时使用")
        return 1
    if args.github_only:
        return run_github_only(args)

    version, version_reason, alt = resolve_version(args)
    exe = exe_path_of()

    print(f"[*] {version_reason}")

    if not args.dry_run and not args.yes:
        proceed, chosen = confirm_version(version, alt)
        if not proceed:
            print("[X] 已取消发布")
            print("    如需换版本号：--bump major|minor|patch 调整递增类型，或 --version 指定具体版本")
            return 1
        if chosen != version:
            version = chosen
            exe = exe_path_of()
            print(f"[*] 改按 minor 递增，版本号 v{version}")

    if args.dry_run:
        print()
        print("=== 发布计划 ===")
        print(f"  版本:   {version}")
        print(f"  安装包: {exe.name}（{'已存在' if exe.exists() else '待构建'}）")
        print(f"  Tag:    v{version}")
        print(f"  保留:   最新 {args.keep} 个 Release 与 tag")
        if GITHUB_ENABLED:
            print(f"  GitHub: {'跳过（--no-github）' if args.no_github else '同步同名 Release 与安装包'}")
        else:
            print("  GitHub: 未配置（release.toml 无 [github] 段）")
        if alt:
            print(f"  提示:   「{alt[1]}」疑似新功能，如需按 minor 发布请用 --bump minor")
        print("[*] --dry-run 模式，不执行任何网络与 Git 操作")
        return 0

    if not args.no_build:
        old_version = read_version()
        if version != old_version:
            write_version(version)
        rc = build_exe()
        if rc != 0:
            if version != old_version:
                write_version(old_version)
                print(f"[!] 打包失败，版本号已回滚为 {old_version}")
            print(f"[X] 打包失败，返回码 {rc}")
            return rc
        if not exe.exists():
            print(f"[X] 打包命令返回成功，但未找到输出文件: {exe}")
            return 1
        print(f"[OK] 打包完成: {exe}（{exe.stat().st_size / 1024 / 1024:.1f} MB）")

    if not exe.exists():
        print(f"[X] 找不到安装包: {exe}")
        print(f"    请去掉 --no-build 让脚本自动打包，或先执行: python tools\\release.py --pack-only")
        return 1

    problems = validate_package(exe)
    if problems:
        for item in problems:
            print(f"[X] {item}")
        print("[X] 安装包校验未通过，已中止发布")
        return 1
    print(f"[OK] 安装包校验通过（{exe.stat().st_size / 1024 / 1024:.1f} MB）")

    if args.pack_only:
        print(f"[OK] SHA256: {sha256_of(exe)}")
        print("[*] --pack-only 模式，不上传不发布")
        return 0

    if capture_previews() != 0:
        print("[!] 预览图截图失败，沿用 pic/ 中现有图片")

    preview_changed, preview_msg = sync_readme_previews()
    print(f"[{'OK' if preview_changed else '*'}] {preview_msg}")

    if args.notes_file:
        notes = Path(args.notes_file).read_text(encoding="utf-8").strip()
    else:
        notes = (args.notes or "").strip() or default_notes()

    size = exe.stat().st_size
    digest = sha256_of(exe)
    tag = f"v{version}"
    download_url = f"{RELEASE_PAGE}/download/{tag}/{exe.name}"

    print()
    print(f"=== 准备发布 v{version} ===")
    print(f"  安装包: {exe.name}")
    print(f"  大小:   {size / 1024 / 1024:.1f} MB")
    print(f"  SHA256: {digest}")
    print(f"  Tag:    {tag}")
    print(f"  下载:   {download_url}")
    print(f"  保留:   最新 {args.keep} 个 Release 与 tag")
    if GITHUB_ENABLED:
        print(f"  GitHub: {'跳过（--no-github）' if args.no_github else GH_RELEASE_PAGE}")
    print()

    token = load_token(args.token)
    gh_token = "" if (args.no_github or not GITHUB_ENABLED) else load_github_token(args.github_token)
    verified = False

    try:
        user = verify_token(token)
        if user:
            print(f"[OK] Token 校验通过（{user}）")

        # tag 会打在分支当前提交上，先记下这个 SHA 供 GitHub 复用，保证两边 tag 指向一致。
        release_sha = gitee_branch_sha(token)

        existing = [r for r in list_releases(token) if r.get("tag_name") == tag]
        for rel in existing:
            print(f"[*] 删除同 Tag 的旧发布（id={rel.get('id')}）")
            delete_release(token, rel)

        print(f"[*] 创建发布 {tag} ...")
        release = create_release(token, version, notes)
        release_id = release.get("id")

        upload_asset(token, release_id, exe)
        verified = verify_download(download_url, size)
        if verified:
            print("[OK] 下载地址校验通过")
        else:
            print("[!] 下载地址校验未通过（可能需等待 Gitee 缓存生效），请稍后手动确认")

        releases = list_releases(token)
    except (RuntimeError, requests.exceptions.RequestException) as e:
        print(f"[X] {e}")
        return 1

    releases.sort(key=lambda r: (r.get("created_at") or ""), reverse=True)
    keep_tags = {tag}
    kept = 0
    for rel in releases:
        kept += 1
        if kept <= args.keep:
            keep_tags.add(rel.get("tag_name") or "")
            continue
        print(f"[*] 清理旧发布 {rel.get('tag_name')}（id={rel.get('id')}）")
        try:
            delete_release(token, rel)
        except Exception as e:
            print(f"[!] 清理失败：{e}")
    prune_gitee_tags(token, keep_tags)

    manifest = write_manifest(version, exe, download_url, notes)
    print(f"[OK] 已生成 {MANIFEST_FILE.name}（版本 {manifest['version']}）")

    pushed = git_publish(version, args.skip_git)
    if pushed:
        sync_local_tags()

    github_ok = False
    if not args.no_github and GITHUB_ENABLED:
        github_ok = github_publish(gh_token, version, notes, exe, release_sha, args.keep)

    print()
    print(f"[OK] 发布完成: v{version}")
    print(f"  发布页: {manifest['release_url']}")
    if github_ok:
        print(f"  GitHub: {GH_RELEASE_PAGE}/tag/{tag}")
    elif not args.no_github and GITHUB_ENABLED:
        print("  GitHub: 未同步（可稍后用 --github-only 重试）")
    if not pushed:
        print(f"  待办: 提交并推送 {VERSION_FILE.name} 与 {MANIFEST_FILE.name}，客户端才能读到新清单")
    print("  客户端将在下次检查更新时（或手动点击检查）发现新版本")

    if args.keep_exe or not verified:
        if not verified:
            print(f"[!] 下载校验未通过，保留本地安装包以便重试: {exe}")
        prune_output_dir(keep=exe)
    elif not args.no_github and GITHUB_ENABLED and not github_ok:
        print(f"[!] GitHub 同步未完成，保留本地安装包以便重试: {exe}")
        prune_output_dir(keep=exe)
    else:
        prune_output_dir()
    return 0


if __name__ == "__main__":
    sys.exit(main())