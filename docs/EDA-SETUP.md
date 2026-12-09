# EasyEDA 连接器配置（含 computer use 实测路径）

本文件记录 2026-11-30 用桌面自动化（截屏 + 模拟点击）实测走通的配置路径。
面向"要推出给别人用"的场景：哪些能脚本化、哪些必须人点、卡在哪。

## 一、结论先行

| 事项 | 能否自动化 | 说明 |
|---|---|---|
| 下载连接器 `.eext` | ✅ | `scripts/setup_eda.py` 自动按 CLI 版本匹配下载 |
| 找到扩展入口 | ✅（需 UI） | 在「高级(A)」菜单，**不在「设置」菜单** |
| 导入 `.eext` | ⚠️ 可模拟点击 | 需文件对话框 + 输入路径，见过一次就能复现 |
| 授予"外部交互"权限 | ⚠️ 弹窗「确认」 | 导入成功后立刻弹安全提示，需点确认 |
| **让连接器真正连上 daemon** | ❌ **当前未成功** | 见第五节 |

## 二、扩展入口的真实位置

**不是**「设置 → 扩展」，而是：

```
菜单栏「高级(A)」→ 扩展管理器(E)...
```

这个入口里有两个标签：`扩展广场` / `已安装`，底部有「导入」按钮。

`扩展广场` 里能直接搜到 **EDA Agent Connector**（发布者 zhoushoujian），
但点「安装」走在线安装，实测点下去**没有反应**（可能要走市场网络）；
`导入` 本地 `.eext` 是可靠路径。

## 三、导入 .eext 的完整步骤（实测）

1. `高级(A)` → `扩展管理器(E)...`
2. 底部蓝色 `导入` 按钮
3. 弹出文件对话框（类型过滤 `*.eext;*.zip`）：
   - 在「文件名(N)」框直接输入**完整路径**
   - **回车不生效**，要用 `Alt+O`（打开）或点右下「打开」按钮
4. 等 2~5 秒，出现两个提示：
   - `Daemon not found — retrying in the background, just start the daemon.`
   - `扩展 EDA Agent Connector vX.Y.Z 导入成功！`
5. **紧接着弹安全提示**：
   > 当前安装的扩展已调用联网、本地文件存取等外部交互接口，
   > 扩展的外部交互权限已默认禁用。请确保您信任该扩展的发布者后再启用该权限……
   → 点「确认」
6. 列表里该扩展变成「卸载」（= 已安装）

## 四、重启后才会出现菜单

导入完成后菜单栏**不会立刻**出现 `EDA Agent`。必须重启 EasyEDA：

```
菜单栏 → 高级(A) → EDA Agent ▸ Reconnect / 停止 / Toggle Auto-Connect / 关于...
```

⚠️ 重启前务必 `Ctrl+S` 保存工程。实测 `CloseMainWindow()` 会正常退出（2 秒内），
但如果工程有未保存改动，可能被拦下来（窗口不关）。

## 五、当前卡点：连不上 daemon

重启后扩展菜单已出现（说明扩展**已加载**），但：

```bash
easyeda health
# → connector: 没有 EasyEDA 窗口连上 daemon    （windows: []）
```

试过 `Reconnect`、`Toggle Auto-Connect`、重启 EasyEDA，均无效。
`debug connector-logs` 只报 `no EasyEDA connector is available`。
EasyEDA 自己的 `E:\lceda-pro\debug.log` 里只有 GPU/DNS/SSL 噪声，没有扩展记录。

**可能原因（未验证）**：

1. **版本不匹配**：导入的是 v1.20.0，市场最新是 **v1.22.0**。
   `extension.json` 要求 `engines.eda ~3.2.0`，EasyEDA 是 4.1.93，
   其内置 API 版本未确认。v1.22.0 的 release note 明确写了
   "连接器运行时有变化（selection.get、autoroute ignoreNets、锁定铜提示），
   用户需更新连接器"。
2. **权限没真正生效**：安全提示点了「确认」，但可能只是关掉弹窗，
   实际权限开关在别处（扩展管理器的权限页 / 「设置 → 客户端」）。
3. **需要打开具体工程**：实测时 EasyEDA 停在**主页**（无工程打开），
   连接器可能要求活动工程才握手。

**下一步建议**：把 CLI + daemon + 连接器**统一升到 v1.22.0**
（`easyeda update` 然后装 v1.22.0 连接器），版本对齐后再验。

## 六、第二条通道：EasyEDA 自带的 `API Gateway`（2026-12-03 打通）

因为 `EDA Agent Connector` 在 EasyEDA 4.1.93 上握手后即断，改试 EasyEDA 自带的
`Run API Gateway` 扩展。它连的是 **`easyeda-api` skill 的 bridge server**：

```
C:\Users\<你的用户名>\.dsh\skills\easyeda-api\scripts\bridge-server.mjs
端口 49620-49629，SERVICE_ID = "easyeda-bridge"
```

协议（HTTP + WebSocket）：
| 端点 | 用途 |
|---|---|
| `GET /health` | `{service, edaConnected, edaWindowCount, activeWindowId}` |
| `GET /eda-windows` | 列出已连的 EasyEDA 窗口 |
| `POST /eda-windows/select` | `{windowId}` 切换活动窗口 |
| `POST /execute` | `{code, windowId?}` 在 EasyEDA 里执行任意 JS，返回 `{success, result}` |

### 11-30 失败、12-03 成功：差别在两处

11-30 那次 `POST /execute` 全部 30 秒超时（连 `1+1` 都不回）。12-03 重试时通了。
两个关键前提，缺一不可：

1. **必须先打开一个 PCB 文档**（不是停在主页）。打开 PCB 后「EDA Agent」和
   「API Gateway」会变成**顶层菜单**（主页时它们藏在「高级」子菜单里）。
2. **bridge 必须活着**。它是普通 node 进程，父 shell 退出就可能一起死；EasyEDA
   只在点击「重新连接」时尝试建连，不会自己无限重试。当端口被占时它会往
   **49621/49622…** 顺延，所以客户端不能写死 49620。

### `/execute` 的三个硬约束（都实测确认）

1. **必须写字面 `return`**：服务端用 `new Function(code)` 执行，表达式语句返回
   `undefined`。`1+1` → `null`；`return 1+1` → `2`。
2. **async 可用**：`eda.*` 方法几乎全是 Promise，包 `return (async () => {…})()`
   即可，bridge 会等它 resolve。
3. **多边形是"命令+数字"扁平数组**，不是点对象数组：

   ```
   ['R', x, y, w, h, rot, round]        矩形
   [x0, y0, 'L', x1, y1, x2, y2, …]     折线
   ['CIRCLE', cx, cy, r]                圆
   [x0, y0, 'ARC', angle, x1, y1]       圆弧
   ```

   传 `[[x,y],…]` / `{points:[…]}` / 扁平坐标一律返回 `undefined`（四种写法全试过）。

4. **Fill 与 Polyline 的签名参数顺序相反**：

   ```
   pcb_PrimitiveFill.create(layer, polygon, net?, …)        # 先层
   pcb_PrimitivePolyline.create(net, layer, polygon, width) # 先 net 后层
   ```

### 12-03 实测通过的能力

封装在 **`pcb_art/eda_bridge.py`**（`EdaBridge`）+ **`scripts/svg_to_eda.py`**（SVG→板）。

### 三个致命坑（都实测踩过，排查了很久）

**① `L` 模式多边形必须显式闭合**

```
[0,0,'L',20,0,20,20,0,20]         → createPolygon 成功，fill 报「无法创建填充图元」
[0,0,'L',20,0,20,20,0,20,0,0]     → 成功（首点重复一次）
```

这个错误**只在 fill 阶段暴露**，`createPolygon` 一脸正常，极易误判成"坐标越界"
"尺寸太小"或"必须在板框内"。对照实验证明都不是：同样的位置、20mm 的方框，
**唯一差别就是闭不闭合**。

**② 数据单位是 mil，不是 mm**

传 `['R',0,0,54,86,0,0]` 画板框，读回来是 `2125.98 × 3385.83`——
`2125.98 / 54 = 39.37`，正是 mm→mil 系数。也就是说 54 被当成 **54 mil = 1.37mm**。

后果很隐蔽：图形**确实画出来了**，只是缩小到 1/39，肉眼在满板上看不出来。
`eda_bridge` 里加了 `mm2mil() / mil2mm()`，`poly_rect` / `poly_line` / `board_bbox`
全部自动换算，对外接口统一用 mm。

**③ `fill_count(layer)` 的层过滤参数不生效**

`getAll(undefined, layer)` 传了层号仍返回全部，会让调用方以为"一个都没画上"。
改成先 `getAll()` 再 `.filter(f => f.layer === N)`。

### 端到端结果（project_002）

| 层 | 子路径 | 画上 | 用时 |
|---|---|---|---|
| `white_silkscreen` → 层 3 | 462 | **462** | 20.3s |
| `purple_top_art` → 层 1 | 335 | **335** | 14.7s |
| `gold_exposed_copper` → 层 1 | 77 | **77** | 3.0s |
| 板框 54×86mm | — | ✅ 读回 54.000×86.000 | — |

铜层合计 412（紫红 335 + 金 77，都落在 Top Layer）。

**Gerber 导出验证**：

```js
await eda.pcb_ManufactureData.getGerberFile('pcbart_test')
// → { name:'pcbart_test', size:305806, type:'application/zip' }
```

299 KB 的标准 Gerber 包，说明这些填充已经是 EasyEDA 认可的**真实可制造数据**，
不是只在画布上好看的图形。

## 七、下一步

1. **降级 EasyEDA** 到 4.0.x / 3.x（连接器声明 `engines.eda ~3.2.0`），这是最快能
   证伪"是不是 EasyEDA 版本问题"的办法。
2. **给两个上游各提一个 issue**（信息都很完整）：
   - `zhoushoujianwork/easyeda-agent`：握手后 EOF
   - `easyeda/easyeda-api-skill`：`/execute` 超时
   两条都附 `EasyEDA Pro 4.1.93` + 当前版本号。
3. 如果降级后两条通道有一条通了，`pcb_art/eda_adapter.py` 只需要换传输层，
   上层 241 个任务的计划、bbox 校验、dry-run 全都不用动。

## 八、给"推给别人用"的判断


- **computer use 能装扩展**，但很脆弱：需要 DPI 感知（`SetProcessDPIAware`）、
  精确窗口坐标、稳定的前台焦点。实测中 EasyEDA 多次被浏览器抢焦点，
  导致点击落到别的窗口上。**不建议作为产品化的唯一路径**。
- **推荐形态**：`scripts/setup_eda.py` 自动处理下载与状态检测，
  首次运行时把上面「三、四」两步用图文引导人做一次（约 15 秒），
  之后所有流程全自动。
- 值得给上游提 issue：加一个 `easyeda connector install --file xxx.eext`
  之类的 CLI，整个生态的自动化都会受益。
