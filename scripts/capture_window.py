"""不抢前台地把指定窗口截下来（Windows PrintWindow）。

为什么要这个
------------
EasyEDA 的 `dmt_EditorControl.getCurrentRenderedAreaImage()` 在窗口**不在前台**
时会返回**缓存旧帧**（实测两次调用字节完全相同，即使中间新增了图元），所以它
不能用来验证"我刚画进去的东西长什么样"。
而用户明确要求**不要抢前台焦点**，因此也不能用 SetForegroundWindow + 屏幕截图。

`PrintWindow(hwnd, hdc, PW_RENDERFULLCONTENT)` 让目标窗口把内容画进我们给的
DC，不改变 Z 序、不激活窗口，对 Electron/Chromium 这类 GPU 合成的自绘窗口
基本可用。

用法
----
    python scripts/capture_window.py --pid 32384 --out tmp/eda_view/window.png
    python scripts/capture_window.py --title "嘉立创EDA" --out tmp/eda_view/window.png
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
from pathlib import Path

PW_RENDERFULLCONTENT = 0x00000002

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


def find_window(pid: int | None, title: str | None) -> tuple[int, str, int, int]:
    """返回 (hwnd, title, w, h)；取面积最大的可见顶层窗口。"""
    EnumWindowsProc = ctypes.WINFUNCTYPE(
        ctypes.c_bool, wintypes.HWND, wintypes.LPARAM
    )
    best: list = [0, "", 0, 0]

    def _cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length == 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        name = buf.value
        if title and title not in name:
            return True
        if pid:
            wnd_pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wnd_pid))
            if wnd_pid.value != pid:
                return True
        rc = RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rc)):
            return True
        w, h = rc.right - rc.left, rc.bottom - rc.top
        if w * h > best[2] * best[3]:
            best[:] = [hwnd, name, w, h]
        return True

    user32.EnumWindows(EnumWindowsProc(_cb), 0)
    if not best[0]:
        raise SystemExit("没找到匹配的窗口")
    return best[0], best[1], best[2], best[3]


def capture(hwnd: int, w: int, h: int, out: Path) -> Path:
    hwnd_dc = user32.GetWindowDC(hwnd)
    if not hwnd_dc:
        raise SystemExit("GetWindowDC 失败")
    mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
    bmp = gdi32.CreateCompatibleBitmap(hwnd_dc, w, h)
    gdi32.SelectObject(mem_dc, bmp)

    ok = user32.PrintWindow(hwnd, mem_dc, PW_RENDERFULLCONTENT)

    bi = BITMAPINFOHEADER()
    bi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bi.biWidth = w
    bi.biHeight = -h  # 负数 = 自上而下，省得翻转
    bi.biPlanes = 1
    bi.biBitCount = 32
    bi.biCompression = 0
    buf_len = w * h * 4
    buf = ctypes.create_string_buffer(buf_len)
    got = gdi32.GetDIBits(mem_dc, bmp, 0, h, buf, ctypes.byref(bi), 0)

    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(mem_dc)
    user32.ReleaseDC(hwnd, hwnd_dc)

    if not ok:
        raise SystemExit("PrintWindow 返回 0（该窗口可能拒绝离屏绘制）")
    if got != h:
        raise SystemExit(f"GetDIBits 只拿到 {got} 行 / 期望 {h}")

    # BGRA -> PNG，直接用 PIL 省事
    from PIL import Image

    img = Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(out)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pid", type=int, default=0)
    ap.add_argument("--title", default="")
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args()

    hwnd, name, w, h = find_window(args.pid or None, args.title or None)
    print(f"窗口 0x{hwnd:x}  {name!r}  {w}x{h}")
    path = capture(hwnd, w, h, args.out)
    print(f"已保存 {path} ({path.stat().st_size} 字节)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
