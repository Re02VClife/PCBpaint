"""Gate A 的碎片项：只提示、永不判 FAIL。

这条策略是**还原原图优先**的落点：exact 模式刻意保留每一个细节，碎片多是
细节多的代价而不是缺陷。锁住它，避免以后有人把碎片数改回硬闸门。
"""
from types import SimpleNamespace

from pcb_art import gates


class _Project:
    def __init__(self, manifest: dict) -> None:
        self._manifest = manifest

    def read_manifest(self) -> dict:
        return self._manifest


def _config(max_fragments: int) -> SimpleNamespace:
    return SimpleNamespace(
        gates=SimpleNamespace(max_coverage_deviation_pp=3.0),
        validation=SimpleNamespace(max_fragments=max_fragments),
        pipeline_tonal_screen=False,
    )


def _manifest(fragments: dict[str, int]) -> dict:
    return {
        "layers": [
            {"name": name, "stats": {"coverage": 0.25, "fragments": frag}}
            for name, frag in fragments.items()
        ]
    }


def _stub_reference(monkeypatch) -> None:
    # 基准与实测都是 25%，覆盖率项全 PASS，把焦点留给碎片项
    monkeypatch.setattr(
        gates,
        "reference_coverage",
        lambda project, config: {
            "white": 25.0,
            "red_purple": 25.0,
            "black_purple": 25.0,
            "gold": 25.0,
        },
    )


def test_fragments_far_over_notice_line_still_pass(monkeypatch) -> None:
    _stub_reference(monkeypatch)
    project = _Project(
        _manifest(
            {
                "white_silkscreen": 45_000,
                "purple_top_art": 99_999,
                "gold_exposed_copper": 30_001,
            }
        )
    )
    gate = gates.evaluate_gate_a(project, _config(30_000))

    assert gate.finalize() == "PASS"
    rows = [r for r in gate.rows if r["item"].startswith("fragments:")]
    assert len(rows) == 3
    assert all(r["status"] == "PASS" for r in rows)
    # 超提示线的那几行必须带"仅提示"，否则提示就丢了
    assert all("仅提示" in r["detail"] for r in rows)


def test_fragments_under_notice_line_pass_without_notice(monkeypatch) -> None:
    _stub_reference(monkeypatch)
    project = _Project(
        _manifest({"white_silkscreen": 820, "purple_top_art": 6_221})
    )
    gate = gates.evaluate_gate_a(project, _config(30_000))

    assert gate.finalize() == "PASS"
    rows = [r for r in gate.rows if r["item"].startswith("fragments:")]
    assert len(rows) == 2
    assert all(r["status"] == "PASS" for r in rows)
    assert not any("仅提示" in r["detail"] for r in rows)
