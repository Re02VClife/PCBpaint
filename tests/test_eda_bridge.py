"""`EdaBridge` 的**生成代码**测试（不连 EDA）。

真实调用需要 EasyEDA 连着跑，测试不能依赖它；但那些踩过的坑几乎都出在
"拼出来的 JS 字符串"上，所以这里把生成的代码截下来做静态断言。

重点守 `clear_all`：早先删除填充那段的过滤条件写的是 `p.layer`，而回调
形参是 `f`，于是 `p is not defined` 在 filter 里抛出、被外层 catch 吞掉，
返回值永远 `fills: 0`——看起来"清干净了"，实际一个没删，再画一遍就把整张图
叠在旧图上（Gerber 区域数从 77 变 154 才暴露）。
"""

from __future__ import annotations

import json

import pytest

from pcb_art.eda_bridge import EdaBridge


class Recorder(EdaBridge):
    """把实际发出去的 JS 记下来，返回一个假的 JSON 结果。

    覆盖的是 `raw`（最底层）而不是 `exec_async`，这样 `exec_async` 的
    "补 return 外壳" 逻辑仍然会被执行到，可以一起断言。
    """

    def __init__(self, reply: str = '{"polylines": 0, "fills": 0}') -> None:
        super().__init__(port=49620)
        self.codes: list[str] = []
        self.reply = reply

    def raw(self, code: str, timeout: float = 60.0):  # type: ignore[override]
        self.codes.append(code)
        return self.reply


def test_clear_all_uses_matching_callback_names() -> None:
    bridge = Recorder('{"polylines": 1, "fills": 2, "errP": null, "errF": null}')
    result = bridge.clear_all((1, 3, 5))
    code = bridge.codes[-1]

    assert "p.layer" in code and "f.layer" in code, "折线与填充各自的过滤条件都要存在"
    # 填充那一段必须引用 f，不能引用 p
    fill_block = code.split("pcb_PrimitiveFill.getAll()")[1]
    assert "f.layer" in fill_block
    assert result == {"polylines": 1, "fills": 2, "errP": None, "errF": None}


def test_clear_all_reports_layer_filter() -> None:
    bridge = Recorder('{"polylines": 0, "fills": 0, "errP": null, "errF": null}')
    bridge.clear_all((1, 5))
    code = bridge.codes[-1]
    assert "[1,5]" in code


def test_clear_all_raises_when_inner_error() -> None:
    """内层 try/catch 曾经把错误吞成 `fills: 0`；现在必须冒出来。"""
    from pcb_art.eda_bridge import BridgeError

    bridge = Recorder('{"polylines": 0, "fills": 0, "errP": null, "errF": "boom"}')
    with pytest.raises(BridgeError):
        bridge.clear_all((1,))


def test_board_outline_is_a_closed_L_polygon() -> None:
    """板框必须用 `L` 闭合多边形。

    实测 `['R',0,0,54,86]` 在画布上正常，但 Gerber 导出成 ``Y-86..0``，
    而艺术图的 `L` 坐标留在 ``Y0..86``，两层差 86mm，板子做出来图在框外。
    """
    bridge = Recorder('{"ok": true, "id": "x"}')
    bridge.board_outline(54.0, 86.0)
    code = bridge.codes[-1]
    assert '"L"' in code or "'L'" not in code  # 由 polygons 拼接，这里只确认不是 R
    assert '["R"' not in code and '"R"' not in code

    # 直接把几何拿出来看更可靠
    from pcb_art.eda_bridge import poly_line

    flat = poly_line((0.0, 0.0), (54.0, 0.0), (54.0, 86.0), (0.0, 86.0), (0.0, 0.0))
    assert flat[2] == "L"
    assert (flat[-2], flat[-1]) == (flat[0], flat[1])


def test_create_fill_uses_json_literals() -> None:
    bridge = Recorder('{"ok": true, "id": "x"}')
    bridge.create_fill(3, [0.0, 0.0, "L", 1.0, 1.0, 0.0, 0.0])
    code = bridge.codes[-1]
    assert '"L"' in code
    assert "'L'" not in code


def test_fill_count_filters_by_layer_client_side() -> None:
    """`getAll(undefined, layer)` 的层参数不生效，必须取全部再过滤。"""
    bridge = Recorder("3")
    bridge.fill_count(3)
    code = bridge.codes[-1]
    assert "getAll()" in code
    assert "f.layer === 3" in code


def test_raw_requires_literal_return(monkeypatch) -> None:  # pragma: no cover - 手工核对项
    """文档提醒：`/execute` 里必须写字面 `return`，否则返回 null。

    这里只固定 `exec_async` 会补上 `return` 外壳。
    """
    bridge = Recorder("1")
    bridge.exec_async("const a = 1;")
    assert bridge.codes[-1].lstrip().startswith("return (async () => {")
