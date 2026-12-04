"""阻焊开窗与铜是否**逐点对齐**（下单前跑一次）。

为什么要单独验
--------------
层 5 上有 77 个区域、层 1 上也有对应铜，数量对得上不代表坐标对得上。
实测过一个反例：`['R',10,10,8,8]` 画出的矩形在 Gerber 里是 X10–18 / Y2–10，
Y 不是 10–18，说明导出端对 Y 有自己的处理。如果这种处理只作用在某一层，
开窗就会整体错位，金色会跑到别处去。

做法
----
同一位置、同一尺寸，在层 1 和层 5 各画一个矩形，只导这两层，
然后比对两个 Gerber 里该矩形的坐标是否完全一致。最后删掉实验件。
"""

from __future__ import annotations

import base64
import io
import json
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pcb_art.eda_bridge import MIL_PER_MM, EdaBridge  # noqa: E402

DRAW = """
  const MIL = %f;
  const mk = async (L) => {
    const p = eda.pcb_MathPolygon.createPolygon(['R', 20*MIL, 30*MIL, 10*MIL, 10*MIL, 0, 0]);
    const f = await eda.pcb_PrimitiveFill.create(L, p, '');
    return f ? f.primitiveId : null;
  };
  return JSON.stringify({l1: await mk(1), l5: await mk(5)});
"""

EXPORT = """
  const f = await eda.pcb_ManufactureData.getGerberFile(
    'alignprobe', true, 0, { integerNumber: 3, decimalNumber: 5 },
    { metallicDrillingInformation: false, nonMetallicDrillingInformation: false,
      drillTable: false, flyingProbeTestingFile: false },
    [ { layerId: 1, isMirror: false }, { layerId: 5, isMirror: false } ],
    ['CopperFilled', 'SolidRegion', 'Track', 'Line', 'Pad', 'Via']
  );
  if (!f) return JSON.stringify({ok:false});
  const buf = new Uint8Array(await f.arrayBuffer());
  let s = ''; const CH = 8192;
  for (let i = 0; i < buf.length; i += CH) s += String.fromCharCode.apply(null, buf.subarray(i, i + CH));
  return JSON.stringify({ok:true, b64: btoa(s)});
"""

DEL = """
  const fs = await eda.pcb_PrimitiveFill.getAll();
  const ids = [];
  for (const f of fs) {
    let src = null;
    try { src = f.complexPolygon && f.complexPolygon.getSource ? f.complexPolygon.getSource() : null; } catch(e) {}
    if (src && src[0] === 'R') ids.push(f.primitiveId);
  }
  if (ids.length) await eda.pcb_PrimitiveFill.delete(ids);
  return JSON.stringify({deleted: ids.length, after: (await eda.pcb_PrimitiveFill.getAll()).length});
"""


def regions(body: str) -> list[list[tuple[int, int]]]:
    """把 G36…G37 之间的坐标全部提出来。"""
    out = []
    for block in re.findall(r"G36\*(.*?)G37\*", body, re.S):
        pts = [
            (int(m.group(1)), int(m.group(2)))
            for m in re.finditer(r"X(-?\d+)Y(-?\d+)", block)
        ]
        out.append(pts)
    return out


def main() -> int:
    bridge = EdaBridge()
    print("画:", bridge.exec_async(DRAW % MIL_PER_MM, timeout=60))
    try:
        r = json.loads(bridge.exec_async(EXPORT, timeout=300))
        if not r.get("ok"):
            raise SystemExit("导出失败")
        zf = zipfile.ZipFile(io.BytesIO(base64.b64decode(r["b64"])))
        print("zip 文件:", zf.namelist())

        # 找出哪个文件是 GTL / GTS
        gtl = gts = None
        for name in zf.namelist():
            if name.endswith(".GTL"):
                gtl = zf.read(name).decode("utf-8", "replace")
            elif name.endswith(".GTS"):
                gts = zf.read(name).decode("utf-8", "replace")
        if gtl is None or gts is None:
            raise SystemExit("没找到 GTL/GTS")

        def find_rect(body: str, tag: str) -> list[tuple[int, int]]:
            rs = regions(body)
            # 取 10×10mm = 1000000 单位的那个
            for pts in rs:
                xs = [p[0] for p in pts]
                ys = [p[1] for p in pts]
                if (max(xs) - min(xs)) == 1000000 and (max(ys) - min(ys)) == 1000000:
                    print(f"  {tag}: X {min(xs)}..{max(xs)}  Y {min(ys)}..{max(ys)}  点数 {len(pts)}")
                    return pts
            print(f"  {tag}: 没找到 10×10mm 的区域（共 {len(rs)} 个区域）")
            return []

        a = find_rect(gtl, "GTL 铜层")
        b = find_rect(gts, "GTS 阻焊层")
        if a and b:
            same = sorted(a) == sorted(b)
            print("\n对齐:", "✓ 完全一致" if same else "✗ 不一致")
            print("  GTL 点集:", sorted(a)[:3], "...")
            print("  GTS 点集:", sorted(b)[:3], "...")
        return 0 if a and b and sorted(a) == sorted(b) else 3
    finally:
        print("清理:", bridge.exec_async(DEL, timeout=60))


if __name__ == "__main__":
    raise SystemExit(main())

