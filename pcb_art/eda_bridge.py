"""通过 easyeda-bridge 直接驱动 EasyEDA Pro（HTTP `/execute`）。

为什么需要它
------------
`easyeda-agent` 的连接器在 EasyEDA 4.1.93 上"握手后立即 EOF"，`eda_adapter.py`
那条 CLI 通道因此完全不可用。而 EasyEDA 自带的 `Run API Gateway` 扩展 + `easyeda-api`
skill 的 bridge server 是**另一条独立通道**，实测可用：

    POST http://127.0.0.1:49620/execute  {"code": "<js>"}  ->  {"success":true,"result":...}

约束（踩过的坑，都实测确认过）
------------------------------
1. **代码必须写字面 `return`**：服务端用 `new Function(code)` 执行，表达式语句
   返回 `undefined`（`1+1` 不行，`return 1+1` 才行）。
2. **async 可用**：`eda.*` 的方法几乎全是 Promise，包一层
   `return (async () => { … })()` 即可，bridge 会等它 resolve。
3. **多边形是"命令+数字"的扁平数组**，不是点对象数组：

       ['R', x, y, w, h, rot, round]       矩形
       [x0, y0, 'L', x1, y1, x2, y2, …]    折线
       ['CIRCLE', cx, cy, r]               圆
       [x0, y0, 'ARC', angle, x1, y1]      圆弧

   传 `[[x,y],…]` 或 `{points:[…]}` 一律返回 undefined（实测四种写法全失败）。
4. **Fill 与 Polyline 的签名不同**：

       pcb_PrimitiveFill.create(layer, polygon, net?, fillMode?, lineWidth?)
       pcb_PrimitivePolyline.create(net, layer, polygon, lineWidth?)

   注意第一个参数的位置是反的——Fill 先层后 polygon，Polyline 先 net 后层。

层号（`pcb_Layer.getAllLayers()` 实测）：1=Top Layer，3=Top Silkscreen，
11=Board Outline，15+=Inner。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

__all__ = ["BridgeError", "EdaBridge", "find_bridge", "poly_rect", "poly_line"]

PORT_RANGE = range(49620, 49630)

#: **EasyEDA 的数据单位是 mil，不是 mm**（实测：传 54 画出的板框读回 2125.98，
#: 而 54 × 39.3700787 = 2125.98）。所有对外用 mm 的接口都要在这里换算一次，
#: 否则整张图会缩成板子的 1/39，而且不容易发现——图形确实画出来了，只是小得看不见。
MM_PER_INCH = 25.4
MIL_PER_MM = 1000.0 / MM_PER_INCH  # 39.37007874015748


def mm2mil(value: float) -> float:
    return value * MIL_PER_MM


def mil2mm(value: float) -> float:
    return value / MIL_PER_MM


#: 实测确认的层号
LAYER_TOP_COPPER = 1
LAYER_BOTTOM_COPPER = 2
LAYER_TOP_SILK = 3
LAYER_BOTTOM_SILK = 4
#: 阻焊层画的是**开窗**（mask aperture），不是阻焊本身。层 5 = 顶层开窗。
LAYER_TOP_MASK = 5
LAYER_BOTTOM_MASK = 6
LAYER_BOARD_OUTLINE = 11


class BridgeError(RuntimeError):
    """bridge 侧返回失败，或 JS 执行抛错。"""


@dataclass
class BridgeInfo:
    port: int
    eda_connected: bool
    window_count: int
    active_window: str | None


def find_bridge(timeout: float = 2.0) -> BridgeInfo | None:
    """在 49620-49629 里找一个活的 bridge。

    EasyEDA 会在**当前端口上被占用时**自动往后挪（实测它曾在 49621 上重试），
    所以不能写死 49620。
    """
    for port in PORT_RANGE:
        url = f"http://127.0.0.1:{port}/health"
        try:
            with urllib.request.urlopen(url, timeout=timeout) as r:
                data = json.loads(r.read().decode())
            if data.get("service") != "easyeda-bridge":
                continue
            return BridgeInfo(
                port=port,
                eda_connected=bool(data.get("edaConnected")),
                window_count=int(data.get("edaWindowCount") or 0),
                active_window=data.get("activeWindowId"),
            )
        except Exception:  # noqa: BLE001 - 端口不通就试下一个
            continue
    return None


def poly_rect(x: float, y: float, w: float, h: float) -> list:
    """矩形多边形（左上角 + 宽高），入参 mm，内部转 mil。"""
    return ["R", mm2mil(x), mm2mil(y), mm2mil(w), mm2mil(h), 0, 0]


def poly_line(*points: tuple[float, float]) -> list:
    """折线/闭合多边形：首点坐标 + 'L' + 后续点。

    单点多于两个时会自动闭合（EasyEDA 文档说"首尾不重合会自动闭合"）。
    """
    if len(points) < 2:
        raise ValueError("至少要两个点")
    (x0, y0), rest = points[0], points[1:]
    flat: list = [mm2mil(x0), mm2mil(y0), "L"]
    for x, y in rest:
        flat += [mm2mil(x), mm2mil(y)]
    return flat


class EdaBridge:
    """把 `POST /execute` 包成几个好用的方法。"""

    def __init__(self, port: int | None = None) -> None:
        info = find_bridge() if port is None else None
        if port is None:
            if info is None:
                raise BridgeError(
                    "找不到 easyeda-bridge（49620-49629）。"
                    "先在 EasyEDA 里打开一个 PCB，再点「API Gateway → 重新连接」。"
                )
            port = info.port
        self.port = port
        self._base = f"http://127.0.0.1:{port}"

    # ------------------------------------------------------------------ #
    # 底层
    # ------------------------------------------------------------------ #

    def raw(self, code: str, timeout: float = 60.0) -> object:
        """执行一段 JS，返回它的 `return` 值。异常统一抛 BridgeError。"""
        payload = json.dumps({"code": code}).encode()
        req = urllib.request.Request(
            f"{self._base}/execute",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = json.loads(r.read().decode())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode()[:400]
            raise BridgeError(f"bridge 返回 {exc.code}：{detail}") from exc
        except Exception as exc:  # noqa: BLE001
            raise BridgeError(f"连不上 bridge：{type(exc).__name__}: {exc}") from exc
        if not body.get("success"):
            raise BridgeError(str(body.get("error") or body)[:400])
        return body.get("result")

    def exec_async(self, body: str, timeout: float = 60.0) -> object:
        """把 `body` 包进 async IIFE 执行，省得每次手写外壳。"""
        return self.raw(f"return (async () => {{\n{body}\n}})()", timeout=timeout)

    def check(self) -> BridgeInfo:
        with urllib.request.urlopen(f"{self._base}/health", timeout=3) as r:
            d = json.loads(r.read().decode())
        return BridgeInfo(
            port=self.port,
            eda_connected=bool(d.get("edaConnected")),
            window_count=int(d.get("edaWindowCount") or 0),
            active_window=d.get("activeWindowId"),
        )

    # ------------------------------------------------------------------ #
    # 读
    # ------------------------------------------------------------------ #

    def layers(self) -> list[dict]:
        return json.loads(self.exec_async(
            "const ls = await eda.pcb_Layer.getAllLayers();\n"
            "return JSON.stringify(ls.map(l => ({id: l.id, name: l.name, type: l.type})));"
        ))

    def copper_layer_count(self) -> int:
        return int(self.exec_async(
            "return await eda.pcb_Layer.getTheNumberOfCopperLayers();"
        ))

    def polyline_count(self, layer: int | None = None) -> int:
        arg = "undefined" if layer is None else str(layer)
        return int(self.exec_async(
            f"const r = await eda.pcb_PrimitivePolyline.getAll(undefined, {arg});\n"
            "return r.length;"
        ))

    def fill_count(self, layer: int | None = None) -> int:
        """填充数量。按层统计时**先取全部再过滤**——实测 `getAll(undefined, layer)`
        的第二个参数不生效（传了层号仍返回全部，会让调用方误以为一个都没画上）。"""
        if layer is None:
            return int(self.exec_async(
                "const r = await eda.pcb_PrimitiveFill.getAll();\nreturn r.length;"
            ))
        return int(self.exec_async(
            "const r = await eda.pcb_PrimitiveFill.getAll();\n"
            f"return r.filter(f => f.layer === {layer}).length;"
        ))

    def board_bbox(self) -> dict | None:
        """板框的包围盒（mm）。没有板框就返回 None。

        注意两件事：
        1. **不能"见数字就当坐标"**——`['R',0,0,54,86,0,0]` 里 54/86 是宽高、
           后面两个 0 是旋转角和圆角，直接当点读会把 54×86 算成 86×86（实测踩过）。
           必须按命令分支解析。
        2. **返回值是 mil，这里换算成 mm 再返回**，保持对外接口一致。
        """
        raw = self.exec_async(
            "const ps = await eda.pcb_PrimitivePolyline.getAll(undefined, 11);\n"
            "if (!ps.length) return JSON.stringify(null);\n"
            "let minX=1e9,minY=1e9,maxX=-1e9,maxY=-1e9;\n"
            "const upd=(x,y)=>{if(x<minX)minX=x;if(x>maxX)maxX=x;if(y<minY)minY=y;if(y>maxY)maxY=y;};\n"
            "for (const p of ps) {\n"
            "  const el = p.polygon || p;\n"
            "  const src = el.getSource ? el.getSource() : null;\n"
            "  if (!src || !src.length) continue;\n"
            "  if (src[0] === 'R') {\n"
            "    const x=src[1], y=src[2], w=src[3], h=src[4];\n"
            "    upd(x,y); upd(x+w,y+h);\n"
            "  } else if (src[0] === 'CIRCLE') {\n"
            "    const cx=src[1], cy=src[2], r=src[3];\n"
            "    upd(cx-r,cy-r); upd(cx+r,cy+r);\n"
            "  } else {\n"
            "    let i=0;\n"
            "    while (i < src.length) {\n"
            "      if (typeof src[i]==='number' && typeof src[i+1]==='number') { upd(src[i],src[i+1]); i+=2; }\n"
            "      else i+=1;\n"
            "    }\n"
            "  }\n"
            "}\n"
            "if (minX===1e9) return JSON.stringify(null);\n"
            "return JSON.stringify({minX,minY,maxX,maxY,width:maxX-minX,height:maxY-minY});"
        )
        d = json.loads(raw) if isinstance(raw, str) else raw
        if not d:
            return None
        return {
            "minX": mil2mm(d["minX"]),
            "minY": mil2mm(d["minY"]),
            "maxX": mil2mm(d["maxX"]),
            "maxY": mil2mm(d["maxY"]),
            "width": mil2mm(d["width"]),
            "height": mil2mm(d["height"]),
        }

    # ------------------------------------------------------------------ #
    # 写
    # ------------------------------------------------------------------ #

    def create_fill(self, layer: int, polygon: list, net: str = "") -> str | None:
        """在建层上创建填充，返回 primitiveId。"""
        code = (
            f"const poly = eda.pcb_MathPolygon.createPolygon({json.dumps(polygon)});\n"
            "if (!poly) return JSON.stringify({ok:false, why:'createPolygon 返回 undefined'});\n"
            f"const f = await eda.pcb_PrimitiveFill.create({layer}, poly, {json.dumps(net)});\n"
            "return JSON.stringify({ok: !!f, id: f && f.primitiveId});"
        )
        d = json.loads(self.exec_async(code))
        if not d.get("ok"):
            raise BridgeError(f"创建填充失败：{d.get('why') or d}")
        return d.get("id")

    def create_polyline(self, layer: int, polygon: list, width_mm: float = 0.15,
                        net: str = "") -> str | None:
        code = (
            f"const poly = eda.pcb_MathPolygon.createPolygon({json.dumps(polygon)});\n"
            "if (!poly) return JSON.stringify({ok:false, why:'createPolygon 返回 undefined'});\n"
            f"const p = await eda.pcb_PrimitivePolyline.create({json.dumps(net)}, {layer}, poly, {width_mm});\n"
            "return JSON.stringify({ok: !!p, id: p && p.primitiveId});"
        )
        d = json.loads(self.exec_async(code))
        if not d.get("ok"):
            raise BridgeError(f"创建折线失败：{d.get('why') or d}")
        return d.get("id")

    def board_outline(self, w_mm: float, h_mm: float, x: float = 0.0, y: float = 0.0) -> str | None:
        """画板框。

        **必须用 `poly_line` 而不是 `poly_rect`（`['R',…]`）**。实测同样的
        `['R',0,0,54,86]` 在画布上看着正常，但 Gerber 导出成 ``Y-8600000..Y0``
        —— `R` 的 y 被当成"上边缘、向下延伸"，而 `'L'` 绝对坐标原样保留。
        结果就是板框跑到 Y 负半轴、艺术图留在 Y 正半轴，两者差整整 86mm；
        板子做出来图会落在板框外面。改成 `'L'` 闭合多边形后与艺术图一致（0..86）。
        """
        return self.create_polyline(
            LAYER_BOARD_OUTLINE,
            poly_line(
                (x, y),
                (x + w_mm, y),
                (x + w_mm, y + h_mm),
                (x, y + h_mm),
                (x, y),
            ),
            0.15,
        )

    def clear_all(self, layers: tuple[int, ...] | None = None) -> dict:
        """删除指定层的所有折线与填充（默认：全部层）。慎用。

        **折线和填充要各写一份条件**：早先两处共用了 `p.layer`，而填充那段
        回调形参是 `f`，于是 `p is not defined` 抛在 filter 里、被外层 `catch`
        吞掉，返回值永远是 ``fills: 0``——看起来"清干净了"，实际一个没删，
        再画一遍就是把整张图叠在旧图上（Gerber 区域数从 77 变 154 才暴露）。
        """
        if layers is None:
            cond_p = "true"
            cond_f = "true"
        else:
            ids = ",".join(map(str, layers))
            cond_p = f"[{ids}].includes(p.layer ?? -1)"
            cond_f = f"[{ids}].includes(f.layer ?? -1)"
        code = (
            "let delP = 0, delF = 0;\n"
            "let errP = null, errF = null;\n"
            "try {\n"
            "  const ps = await eda.pcb_PrimitivePolyline.getAll();\n"
            f"  const ids = ps.filter(p => {cond_p}).map(p => p.primitiveId);\n"
            "  if (ids.length) { await eda.pcb_PrimitivePolyline.delete(ids); delP = ids.length; }\n"
            "} catch (e) { errP = String(e); }\n"
            "try {\n"
            "  const fs = await eda.pcb_PrimitiveFill.getAll();\n"
            f"  const ids2 = fs.filter(f => {cond_f}).map(f => f.primitiveId);\n"
            "  if (ids2.length) { await eda.pcb_PrimitiveFill.delete(ids2); delF = ids2.length; }\n"
            "} catch (e) { errF = String(e); }\n"
            "return JSON.stringify({polylines: delP, fills: delF, errP, errF});"
        )
        d = json.loads(self.exec_async(code, timeout=120))
        # 清空失败必须让调用方知道，不能再静默
        if d.get("errP") or d.get("errF"):
            raise BridgeError(f"清空失败：polylines={d.get('errP')} fills={d.get('errF')}")
        return d
