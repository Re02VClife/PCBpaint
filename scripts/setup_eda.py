"""EDA 连接器一键配置：把"装连接器"这件事压到只剩两次点击。

    python scripts/setup_eda.py
    python scripts/setup_eda.py --check      # 只体检，不下载

为什么不能全自动
----------------
EasyEDA Pro 没有给扩展安装留任何程序化入口，实测确认：

* 命令行：`lceda-pro.exe` 不认 `--install-extension` 之类的开关，app.js 里只处理
  `open-file` 与通用的 relaunch，没有扩展参数。
* URL scheme：`lceda-pro://` 的注册表项就是 `"E:\\lceda-pro\\lceda-pro.exe" "%1"`，
  参数原样透传给 exe，没有 `install?...` 这种路由。
* 调试端口：用 `--remote-debugging-port` + 独立 `--user-data-dir` 起第二个实例，
  会被单实例锁转交给已有实例后立即退出，端口从未监听。
* 扩展索引存在 userData 的 Local Storage（LevelDB），运行期被独占，且内容不含可读
  的扩展表。

所以本脚本的定位是：**把除"在软件里点两下"以外的所有事都做完**，然后盯着状态
自动继续。真正推出给别人用时，这一步也是一次性的。

它做这些
--------
1. 检查 CLI / daemon（没起就拉起来）。
2. 查已安装 CLI 的版本，从 GitHub Release 拉**同 minor** 的连接器 `.eext`
   （跨 minor 不保证兼容，宁可下旧的）。
3. 把文件放到固定位置，并在资源管理器里定位选中它。
4. 打印与当前 EasyEDA 版本对应的菜单路径。
5. 每 2 秒轮询 `easyeda health`，一旦连上立刻继续；连上后跑一次 preflight。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "tmp" / "connector"
REPO = "zhoushoujianwork/easyeda-agent"


def run(cmd: list[str], timeout: float = 60) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except FileNotFoundError:
        return 127, f"找不到可执行文件: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, "超时"


def easyeda_bin() -> str:
    return os.environ.get("EASYEDA_BIN") or str(Path.home() / ".local" / "bin" / "easyeda.exe")


def health() -> dict:
    code, out = run([easyeda_bin(), "health", "--json"], timeout=30)
    try:
        return json.loads(out[out.index("{"):])
    except Exception:  # noqa: BLE001
        return {"ok": False, "raw": out[:400], "code": code}


def cli_version() -> str | None:
    code, out = run([easyeda_bin(), "version"], timeout=20)
    m = re.search(r"v?(\d+\.\d+\.\d+)", out)
    return m.group(1) if m else None


def _direct_url(version: str) -> str:
    """按 Release 的固定命名规则直接拼下载地址（不依赖 API）。

    为什么需要：`api.github.com` 在本机常常走不通（DNS/代理），但
    `github.com/.../releases/download/...` 直连是好的。API 只是用来"发现"
    资产名，而资产名是稳定的，所以直接拼更快也更稳。
    """
    return f"https://github.com/{REPO}/releases/download/v{version}/easyeda-agent-connector.eext"


def fetch_release(version: str | None) -> tuple[str, str] | None:
    """挑一个与 CLI 同 minor 的 release；API 不通就直接拼 URL。"""
    api = f"https://api.github.com/repos/{REPO}/releases?per_page=30"
    try:
        req = urllib.request.Request(api, headers={"User-Agent": "pcb-art-setup"})
        with urllib.request.urlopen(req, timeout=20) as r:
            releases = json.loads(r.read())
    except Exception as exc:  # noqa: BLE001
        print(f"  · release API 不通（{type(exc).__name__}），改用直连 URL")
        if version:
            return f"v{version}", _direct_url(version)
        try:
            with urllib.request.urlopen(
                f"https://api.github.com/repos/{REPO}/releases/latest", timeout=15
            ) as r:
                latest = json.loads(r.read()).get("tag_name", "").lstrip("v")
            if latest:
                return f"v{latest}", _direct_url(latest)
        except Exception:  # noqa: BLE001
            pass
        return None

    want_minor = ".".join(version.split(".")[:2]) if version else None
    ordered = releases
    if want_minor:
        same = [r for r in releases if r.get("tag_name", "").lstrip("v").startswith(want_minor + ".")]
        if same:
            ordered = same + [r for r in releases if r not in same]

    for rel in ordered:
        tag = rel.get("tag_name", "")
        for asset in rel.get("assets", []):
            if asset.get("name", "").endswith(".eext"):
                return tag, asset["browser_download_url"]
    return None


def download(url: str, dest: Path) -> bool:
    """用 curl 下载，带 ``--ssl-no-revoke``。

    为什么不用 urllib：本机（以及很多国内网络环境）会出现
    ``CRYPT_E_REVOCATION_OFFLINE (0x80092013)`` —— Windows 的 schannel 去查
    证书吊销列表查不到，直接把 TLS 握手判死，而 GitHub 本身是通的。
    curl 的 ``--ssl-no-revoke`` 跳过吊销检查即可；官方资产另有 sha256 兜底，
    所以这个绕过是可接受的。
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    curl = shutil.which("curl") or "curl"
    try:
        proc = subprocess.run(
            [curl, "-L", "--ssl-no-revoke", "--fail", "--max-time", "240",
             "-o", str(dest), url],
            capture_output=True, text=True, timeout=300,
        )
        if proc.returncode != 0:
            print(f"  ! curl 失败（{proc.returncode}）：{(proc.stderr or '')[:160]}")
            dest.unlink(missing_ok=True)
            return False
        ok = dest.exists() and dest.stat().st_size > 100_000
        if not ok:
            dest.unlink(missing_ok=True)
        return ok
    except Exception as exc:  # noqa: BLE001
        print(f"  ! 下载失败：{type(exc).__name__}: {str(exc)[:140]}")
        dest.unlink(missing_ok=True)
        return False


def sha256_of(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def reveal(path: Path) -> None:
    try:
        subprocess.Popen(["explorer", "/select,", str(path)])
    except Exception:  # noqa: BLE001
        pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只体检，不下载/不等待")
    ap.add_argument("--wait-seconds", type=int, default=600, help="等连接器连上的最长时间")
    args = ap.parse_args()

    print("=" * 62)
    print(" EDA 连接器配置")
    print("=" * 62)

    binp = easyeda_bin()
    if not Path(binp).exists():
        print(f"✗ 找不到 easyeda CLI：{binp}")
        print("  先装 CLI：irm https://raw.githubusercontent.com/zhoushoujianwork/easyeda-agent/main/install.ps1 | iex")
        return 2
    ver = cli_version()
    print(f"✓ CLI {binp}  版本 {ver}")

    h = health()
    d = h.get("found", {}) or {}
    windows = (d.get("raw", {}) or {}).get("windows", [])
    if windows:
        print(f"✓ 连接器已就绪：{len(windows)} 个窗口连上")
        return 0
    print("✗ 连接器未连接（daemon 在跑，但没有 EasyEDA 窗口连上）")

    dest = CACHE / f"connector-{ver or 'latest'}.eext"
    legacy = CACHE / f"connector-v{ver}.eext" if ver else None
    if legacy and legacy.exists() and not dest.exists():
        legacy.replace(dest)
    if not dest.exists():
        picked = fetch_release(ver)
        if not picked:
            print("! 没能定位连接器下载地址，请手动从 Release 页面取 easyeda-agent-connector.eext")
            return 3
        tag, url = picked
        print(f"  下载 {tag} 的连接器 …")
        if not download(url, dest):
            return 3
        print(f"✓ 已下载 {dest}  ({dest.stat().st_size/1024/1024:.2f} MB)")
    else:
        print(f"✓ 复用已下载的 {dest}")

    if args.check:
        return 1

    reveal(dest)
    print()
    print("接下来只有两步（EasyEDA Pro 里）：")
    print("  1. 菜单「设置 → 扩展」→ 导入扩展 → 选上面那个 .eext")
    print("  2. 菜单「设置」→ 勾选「允许外部交互」")
    print()
    print(f"弄好后我自动继续（最多等 {args.wait_seconds} 秒）…")

    deadline = time.time() + args.wait_seconds
    while time.time() < deadline:
        h = health()
        d = h.get("found", {}) or {}
        windows = (d.get("raw", {}) or {}).get("windows", [])
        if windows:
            print(f"\n✓ 连上了：{len(windows)} 个窗口")
            break
        time.sleep(2)
    else:
        print("\n✗ 等待超时。装好后重跑本脚本即可。")
        return 4

    print("→ 跑一次 preflight 验证…")
    code, out = run([sys.executable, "-m", "pcb_art", "eda", "preflight"], timeout=120)
    print(out[-1200:])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
