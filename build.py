"""构建脚本：自动将版本号更新为当天日期，并打包输出 chuanzhitiao<yyyyMMdd>.exe。

用法：双击 build.bat，或在项目根目录执行 `python build.py`。
"""
import re
import sys
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCRIPT = ROOT / "chuanzhitiao.py"
ICON = ROOT / "app_icon.ico"
OUTPUT_DIR = ROOT / "output"
BUILD_DIR = ROOT / "build"

_VERSION_RE = re.compile(r'(APP_VERSION\s*=\s*")(\d{8})(")')


def update_version(date_str: str) -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    new_text, n = _VERSION_RE.subn(rf"\g<1>{date_str}\g<3>", text, count=1)
    if n == 0:
        print(f"[!] 未在 {SCRIPT.name} 中找到 APP_VERSION = \"yyyymmdd\" 形式的行，跳过版本号更新")
        return
    SCRIPT.write_text(new_text, encoding="utf-8")
    print(f"[OK] 已将 APP_VERSION 更新为 {date_str}")


def build(date_str: str) -> int:
    name = f"chuanzhitiao{date_str}"
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--icon", str(ICON),
        "--add-data", f"{ICON};.",
        "--name", name,
        "--distpath", str(OUTPUT_DIR),
        "--workpath", str(BUILD_DIR),
        "--specpath", str(ROOT),
        str(SCRIPT),
    ]
    print("[*] 执行:", " ".join(f'"{c}"' if " " in c else c for c in cmd))
    print()
    return subprocess.run(cmd).returncode


def cleanup() -> None:
    if BUILD_DIR.exists():
        shutil.rmtree(BUILD_DIR, ignore_errors=True)
    for spec in ROOT.glob("*.spec"):
        try:
            spec.unlink()
        except OSError:
            pass


def main() -> int:
    if not SCRIPT.exists():
        print(f"[X] 找不到源文件: {SCRIPT}")
        return 1
    if not ICON.exists():
        print(f"[X] 找不到图标文件: {ICON}")
        return 1

    date_str = datetime.now().strftime("%Y%m%d")
    print(f"=== 构建 {date_str} ===")

    update_version(date_str)
    rc = build(date_str)

    if rc == 0:
        cleanup()
        exe = OUTPUT_DIR / f"chuanzhitiao{date_str}.exe"
        print()
        if exe.exists():
            print(f"[OK] 构建完成: {exe}")
        else:
            print(f"[!] 构建命令返回成功，但未找到输出文件: {exe}")
    else:
        print()
        print(f"[X] 构建失败，返回码 {rc}")
    return rc


if __name__ == "__main__":
    sys.exit(main())