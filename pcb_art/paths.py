"""项目目录布局。

路径集中定义在这里，其他模块不要再自己拼 ``"layers/" + name + ".png"``。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

PROJECT_FILE = "project_state.json"


@dataclass
class ProjectPaths:
    root: Path

    # ---- 目录 ----
    @property
    def source(self) -> Path:
        return self.root / "source"

    @property
    def prompts(self) -> Path:
        return self.root / "prompts"

    @property
    def previews(self) -> Path:
        return self.root / "previews"

    @property
    def final(self) -> Path:
        return self.root / "final"

    @property
    def layers(self) -> Path:
        return self.root / "layers"

    @property
    def eda(self) -> Path:
        return self.root / "eda"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    # ---- 文件 ----
    @property
    def state_file(self) -> Path:
        return self.root / PROJECT_FILE

    @property
    def analysis_file(self) -> Path:
        return self.prompts / "analysis.json"

    @property
    def approved_image(self) -> Path:
        return self.final / "approved.png"

    @property
    def manifest_file(self) -> Path:
        return self.layers / "layer_manifest.json"

    @property
    def preflight_file(self) -> Path:
        return self.eda / "preflight.json"

    @property
    def batch_plan_file(self) -> Path:
        return self.eda / "batch_plan.json"

    @property
    def execution_log_file(self) -> Path:
        return self.eda / "execution_log.json"

    @property
    def verification_file(self) -> Path:
        return self.eda / "verification.json"

    def prompt_file(self, version: int) -> Path:
        return self.prompts / f"prompt_v{version:03d}.md"

    def preview_file(self, version: int, ext: str = "png") -> Path:
        return self.previews / f"preview_{version:03d}.{ext}"

    def prompt_versions(self) -> list[Path]:
        return sorted(self.prompts.glob("prompt_v*.md"))

    def preview_versions(self) -> list[Path]:
        return sorted(self.previews.glob("preview_*.png"))

    def ensure(self) -> None:
        for p in (
            self.source,
            self.prompts,
            self.previews,
            self.final,
            self.layers,
            self.eda,
            self.logs,
        ):
            p.mkdir(parents=True, exist_ok=True)

    def layer_png(self, name: str) -> Path:
        return self.layers / f"{name}.png"

    def layer_svg(self, name: str) -> Path:
        return self.layers / f"{name}.svg"
