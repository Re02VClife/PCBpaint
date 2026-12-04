"""PCB Art Automation — 从视觉创作到 PCB 制造数据的转换系统。

模块职责边界（重要，改动前先读）：

* ``config``    配置加载与校验，唯一的全局配置来源。
* ``errors``    统一异常类型。
* ``log``       结构化日志（JSONL + 控制台）。
* ``paths``     项目目录布局（只定义路径，不做 IO 之外的事）。
* ``state``     状态机 + 审批记录（只管阶段与哈希绑定，不碰文件内容）。
* ``project``   项目生命周期（创建、读状态、写状态、证据校验）。
* ``comfy_client``   ComfyUI HTTP 客户端（预览/终稿生成）。
* ``pipeline``      图像 → 图层的总编排。
* ``color_quantize`` Lab 调色板量化。
* ``mask_processor`` 蒙版清理与几何统计。
* ``texture``       网点/排线纹理合成。
* ``vectorizer``    蒙版 → SVG 路径。
* ``layer_mapper``  视觉图层 → 制造语义。
* ``manifest``      Layer Manifest 生成与校验。
* ``validators``    制造规则与几何校验。
* ``eda_adapter``   easyeda-agent MCP 的类型化动作封装。
"""

__version__ = "1.0.0"
