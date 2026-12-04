"""列出参考图目录的尺寸与比例，便于挑竖版构图。"""

import sys
from pathlib import Path

from PIL import Image

d = Path(sys.argv[1])
rows = []
for p in sorted(d.iterdir()):
    if not p.is_file():
        continue
    try:
        with Image.open(p) as im:
            w, h = im.size
        rows.append((w / h, w, h, p.name, p.stat().st_size))
    except Exception as exc:  # noqa: BLE001 - 目录里可能有 avif/heif
        rows.append((0.0, 0, 0, p.name, -1))
rows.sort()

print("ratio   W x H         name")
for ratio, w, h, n, s in rows:
    mark = ""
    if 0.6 <= ratio <= 0.72:
        mark = "  <- 接近板型 0.628"
    elif w == 0:
        mark = "  (读不了)"
    print(f"{ratio:>5.2f}  {w:>5} x {h:<5}  {n}{mark}")
