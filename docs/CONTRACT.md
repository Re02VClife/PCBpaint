# 模块契约（并行开发的唯一依据）

改任何模块的公开签名前，先改本文件。三个并行工作组按此实现，不要互相猜。

## 通用约定

- 解释器：`D:\vscode\PCBpaint\.venv\Scripts\python.exe`（Python 3.11.4）
- 包根：`pcb_art/`；测试：`tests/`。**不得修改**：`config.py`、`state.py`、`project.py`、
  `paths.py`、`errors.py`、`log.py`、`hashing.py`、`cli.py`、`config.yaml`。
- 需要新配置项 → 先在 `config.yaml` 加，再在 `config.py` 的 dataclass 加默认值；如果
  不属于你负责的模块，改用函数参数，别动 config。
- 所有失败抛 `pcb_art.errors` 里的具体异常，不要 `print` 后就 `return None`。
- 单位：外部图纸尺寸一律 mm + mil，中间像素运算一律整数 px。转换用
  `Config.px_to_mm / mm_to_px / px_to_mil / mil_to_px`。
- 图层 PNG 约定：**RGBA，透明背景，画布尺寸严格等于 `canvas.width_px × height_px`，
  像素原点一律左上角**。有内容处 alpha=255、颜色为对应调色板色；无内容处 alpha=0。
- 图层 SVG 约定：`viewBox="0 0 {width_mm} {height_mm}"`（单位 mm），只有填充路径
  （`fill-rule="evenodd"`），不使用 stroke 表达图形。

---

## A. `comfy_client.py`（ComfyUI）

```python
@dataclass
class GenerationResult:
    prompt_id: str
    image: Path                 # 落盘的 png 绝对路径
    seed: int
    prompt: str
    workflow: str               # 用的工作流文件名
    elapsed_s: float
    references: list[Path]
    history: dict               # 原始 history 片段，便于追溯
    meta_path: Path             # 同目录 <image>.json，记录全部参数

class ComfyClient:
    def __init__(self, config: Config, logger: Logger) -> None: ...
    def health(self) -> dict: ...                       # 不可达抛 ComfyUnavailable
    def upload_image(self, path: Path, *, subfolder: str = "pcb_art") -> str:
        """返回可用在 LoadImage.image 里的引用（subfolder/name）。"""
    def submit(self, workflow: dict, *, client_id: str | None = None) -> str:
        """返回 prompt_id。"""
    def wait(self, prompt_id: str, *, timeout: float | None = None) -> dict:
        """轮询 /history，返回该 prompt 的 history 条目；超时抛 ComfyError。"""
    def download(self, image_ref: dict, dest: Path) -> Path: ...
    def generate(
        self,
        *,
        prompt: str,
        seed: int | None = None,
        reference_images: Sequence[Path] = (),
        dest: Path,
        mode: str = "edit",          # "edit" | "finalize"
        max_pixels: int | None = None,
    ) -> GenerationResult: ...

def load_workflow(path: Path) -> dict: ...
def apply_node_mapping(workflow: dict, mapping: dict, *, prompt: str, seed: int,
                       image_refs: Sequence[str], max_pixels: int | None) -> dict: ...
```

`workflows/node_mapping.json` 结构：

```json
{
  "prompt_node": "6",
  "seed_node": "20",
  "image_input_nodes": ["26", "27"],
  "output_node": "25",
  "width_node": "8",
  "height_node": "8",
  "notes": "由 build_workflows.py 依据 API 工作流实测生成"
}
```

## B. 图像处理（`color_quantize.py` / `mask_processor.py` / `texture.py` /
`vectorizer.py` / `layer_mapper.py` / `manifest.py` / `validators.py` / `pipeline.py`）

信号量约定：蒙版一律 `np.ndarray` `dtype=bool`、形状 `(H, W)`、`True` = 该处有该颜色。

```python
# color_quantize.py
def quantize_lab(
    rgb: np.ndarray,                       # (H,W,3) uint8
    palette: dict[str, tuple[int, int, int]],
    *,
    max_distance: float = 45.0,
    boundary_majority: bool = True,
    boundary_window: int = 3,
) -> QuantizeResult
# QuantizeResult: labels (H,W) int16（-1 = 未归类），index_to_name list[str]，
#                 confidence (H,W) float32，ambiguous_pixels int

# mask_processor.py
def clean_mask(mask: np.ndarray, *, kind: str, px_per_mm: float,
               min_island_mm2: float, opening_mm: float, closing_mm: float) -> np.ndarray
def mask_stats(mask: np.ndarray, px_per_mm: float) -> MaskStats
# MaskStats: pixels, coverage, fragments, largest_fragment, min_feature_mm,
#            touches_border, width_px, height_px
# 注意 clean_mask 的 kind 内部还有一套 KIND_PROFILES 乘数（silkscreen 的 opening ×0.5、
# copper 的 closing ×0.5 等），传入的 opening_mm/closing_mm 是「名义值」。
# 300dpi 下 1px ≈ 0.085mm：名义值折不到 2px 就等于不做运算，别指望它。实测见
# tmp/mask_kind_demo.png 与 quant 组的报告。

# texture.py（已实现，返回 TextureResult 而不是裸 ndarray）
def apply_halftone(mask, *, px_per_mm, pitch_mm, dot_mm, angle_deg=45.0,
                   min_dot_mm=None, min_gap_mm=0.20) -> TextureResult
def apply_lines(mask, *, px_per_mm, pitch_mm, line_mm, angle_deg=45.0, ...) -> TextureResult
def apply_crosshatch(mask, *, px_per_mm, pitch_mm, line_mm) -> TextureResult
def safe_apply(fn, mask, **kw) -> TextureResult      # 糊死/被吃掉时自动重试一次再回退
def texture_for(layer_key: str, mask, *, config, px_per_mm) -> TextureResult
# TextureResult.mask 才是叠加纹理后的布尔蒙版。
# 策略由 layer_specs 的 kind 决定：silkscreen→halftone，copper→lines，negative→none。
# 白名单 = config.texture.layers（PipelineOptions 用 texture_layers 字段）。

# layer_mapper.py（已实现）
def build_layer_masks(labels, index_to_name, *, config=None,
                      imagenet_px=None, target_px=None) -> LayerMasks
# LayerMasks.visual: dict[key, bool mask]；LayerMasks.manufacturing: dict[top_*, bool mask]
def enforce_negative_space(visual) -> dict[str, np.ndarray]   # 优先级 white > gold > red_purple
def merge_manufacturing(visual) -> dict[str, np.ndarray]
def check_consistency(visual, manufacturing) -> list[str]

# vectorizer.py
def mask_to_svg(mask: np.ndarray, dest: Path, *, width_mm: float, height_mm: float,
                px_per_mm: float, min_area_px: float, simplify_px: float) -> VectorizeResult
# VectorizeResult: path, contours, vertices, holes, min_feature_mm, area_mm2

# pipeline.py
@dataclass
class PipelineOptions:
    board_width_mm: float
    board_height_mm: float
    dpi: int
    palette: dict[str, str]
    texture_enabled: bool
    halftone_pitch_mm: float
    halftone_dot_mm: float
    quantize: QuantizeConfig
    validation: ValidationConfig

def generate_layers(image: Path, out_dir: Path, options: PipelineOptions, *,
                    logger: Logger | None = None, dry_run: bool = False) -> dict
    """返回完整 manifest dict（同时写 out_dir/layer_manifest.json）。
    任一层量化后为空 → 抛 EmptyMaskError。"""
```

### 图层语义基准：`pcb_art/layer_specs.py`（已实现，直接 import，不要重写）

方案原文的"四色 = 四层"是**错的**，不能照抄。已在该模块固化正确语义：

- **视觉层**（`LAYER_SPECS` / `VISUAL_ORDER`）：`white`→`white_silkscreen`、
  `gold`→`gold_exposed_copper`、`red_purple`→`purple_top_art`、
  `black_purple`→`dark_purple_negative`。四个 PNG/SVG 都要产出，供人审阅。
- **制造层**（`MANUFACTURING_SPECS`）：只有两个。
  - `top_silkscreen`（layer 3，`pcb.silk.import_svg`）← 由 `white` 合并
  - `top_copper`（layer 1，`pcb.fill.create`）← 由 `gold` + `red_purple` 合并
- 原因：金色（露铜）与紫色（阻焊覆盖）在物理上都是"有铜"，区别只在阻焊开窗；
  深紫是"无铜"，不落层。而阻焊开窗当前**没有** typed action 可用（见
  `docs/EDA-FINDINGS.md`），所以这一层差异必须在 manifest 里如实标注为人工处理项。
- `top_copper` 是 `one_call_per_polygon=True`：每个不连通块要单独调一次
  `fill.create`，因为该 action 一次只接受一个多边形。

### 图层与制造语义映射（`LAYER_SPECS`，硬约束）

| 视觉键 | name | type | 制造语义 |
|---|---|---|---|
| white | `white_silkscreen` | `silkscreen` | 顶层丝印 |
| gold | `gold_exposed_copper` | `copper` | 顶层铜 |
| red_purple | `purple_top_art` | `copper` | 顶层铜（阻焊下） |
| black_purple | `dark_purple_negative` | `negative_space` | 无铜区域 |

**已知工具链限制（写进 manifest 的 `eda.notes`，不允许粉饰）**：
`easyeda-agent` 没有阻焊开窗（solder mask aperture）的 typed action。因此"金色裸铜"
只能落实为"顶层铜图形"，是否露铜取决于板厂阻焊规则；`purple_top_art` 同理。
`dark_purple_negative` 是布尔依据，不落层（`eda.supported=false`）。

## C. `eda_adapter.py`（easyeda-agent）

执行通道：**一律通过 `easyeda` CLI（`C:\Users\24628\.local\bin\easyeda.exe`）**
子进程调用 typed action，禁止任何 JS 注入。核心封装：

```python
class EDAAdapter:
    def __init__(self, config: Config, logger: Logger, *,
                 project: str = "", document: str = "", window: str = "") -> None: ...
    def cli(self, args: list[str], *, timeout: float = 120) -> CliResult   # 统一执行+日志
    def call_action(self, action: str, payload: dict | None = None) -> dict
    def health(self) -> dict
    def current_project(self) -> dict
    def list_documents(self) -> dict
    def list_pcb_docs(self) -> dict
    def inspect_action(self, action: str) -> dict
    def preflight(self, manifest: dict, *, plan: dict | None = None) -> dict
    def dry_run(self, plan: dict) -> dict
    def execute(self, plan: dict) -> dict            # 逐层、逐批次，失败即隔离
    def save(self) -> dict
    def reload(self) -> dict
    def readback(self) -> dict
    def verify(self, plan: dict, readback: dict) -> dict
```

`CliResult`：`ok: bool, code: int, stdout: str, stderr: str, json: dict | None, argv: list[str], elapsed_s: float`。

产出文件（写进项目 `eda/`）：`preflight.json`、`batch_plan.json`、`execution_log.json`、`verification.json`。

`batch_plan.json` 结构（逐层一步，带唯一 task id）：

```json
{
  "plan_version": "1.0",
  "created_at": "...",
  "target": {"project": "...", "document": "...", "document_uuid": "...", "window": "..."},
  "manifest_sha256": "...",
  "tasks": [
    {
      "task_id": "T01",
      "layer": "white_silkscreen",
      "manufacturing_target": "TOP_SILKSCREEN",
      "action": "pcb.silk.import_svg",
      "argv": ["pcb", "silk-import-svg", "--file", "...", "--x", "0", "--y", "0",
               "--width", "2125.98", "--layer", "3"],
      "expected": {"bbox_mil": [0, 0, 2125.98, 3385.04], "contours": 12},
      "dry_run": {"ok": true, "bbox_mil": [...], "contours": 12, "min_feature_mil": 9.8},
      "status": "planned"
    }
  ],
  "unsupported": [
    {"layer": "dark_purple_negative", "reason": "负空间不落层", "action": null}
  ]
}
```
