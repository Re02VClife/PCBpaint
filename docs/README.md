# 文档索引

## 先读

| 文档 | 说明 |
|---|---|
| [`../README.md`](../README.md) | 项目全貌、快速开始、目录结构 |
| [`PROGRESS.md`](PROGRESS.md) | 版本进度、验收记录、已知缺口 |
| [`CONTRACT.md`](CONTRACT.md) | 模块契约与不变量 |

## 设计与实测

| 文档 | 说明 |
|---|---|
| [`design/UI-reference.txt`](design/UI-reference.txt) | PCB 工坊界面参考（React 组件稿） |
| [`EDA-FINDINGS.md`](EDA-FINDINGS.md) | 嘉立创 EDA 实测结论 |
| [`EDA-SETUP.md`](EDA-SETUP.md) | EDA 环境搭建 |
| [`INTEGRATION-NOTES.md`](INTEGRATION-NOTES.md) | 与 DSH / ComfyUI 的集成记录 |
| [`HANDOFF.md`](HANDOFF.md) | 交接：当前真实状态与踩坑 |

## 插件

| 文档 | 说明 |
|---|---|
| [`../dsh-plugin/README.md`](../dsh-plugin/README.md) | 插件安装与能力 |
| [`../dsh-plugin/docs/DETAIL.md`](../dsh-plugin/docs/DETAIL.md) | 功能、任务模型、事件协议 |
| [`../dsh-plugin/docs/API.md`](../dsh-plugin/docs/API.md) | `/pcb/*` 与工具参数 |
| [`../dsh-plugin/docs/SECURITY.md`](../dsh-plugin/docs/SECURITY.md) | 路径 / CSRF / 限制 |
| [`../dsh-plugin/docs/TROUBLESHOOTING.md`](../dsh-plugin/docs/TROUBLESHOOTING.md) | 排错 |

## 维护参考

| 文档 | 说明 |
|---|---|
| [`../AGENTS.md`](../AGENTS.md) | 日常改动只需先看这一份：红线、验收、交付 |
| [`PITFALLS.md`](PITFALLS.md) | 已知陷阱与血泪（按踩坑概率排序） |
| [`EDITOR.md`](EDITOR.md) | 图像编辑模块的数据模型、波点算法与调试锚点 |
| [`QUICKREF.md`](QUICKREF.md) | CLI 命令、`/pcb/*` 路由与落盘结构速查 |
| [`UI-OPT-CONTRACT.md`](UI-OPT-CONTRACT.md) | UI 优化轮次契约 |

## 归档（历史）

| 文档 | 说明 |
|---|---|
| [`archive/基础方案.txt`](archive/基础方案.txt) | V1.0 设计方案 |
| [`archive/PCB-Art-Automation-V1.1-实测驱动版.md`](archive/PCB-Art-Automation-V1.1-实测驱动版.md) | V1.1 实测修订 |
| [`archive/方案评审.md`](archive/方案评审.md) | V1.0 逐条评审 |
| [`archive/还原度基准.md`](archive/还原度基准.md) | 还原度与 exact 模式实测 |

归档文档只作历史参考；当前行为以 README、PROGRESS 与代码为准。
