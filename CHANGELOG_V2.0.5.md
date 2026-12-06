# Blender 插件管家 V2.0.5 修改说明

基于 V2.0.4 源码增量修改，保留界面布局、深色主题、功能模块、JSON 数据结构与既有功能，没有推倒重写。本轮只解决一件事：**启用/禁用插件太慢**。

## 一、问题原因（实测数据）

截图里的状态是“正在启用插件 0/1 · 启动 Blender 并加载已启用插件，可能较慢…”，进度 0%。

用 `tools/bench_toggle.py` 在临时配置副本上测（结果见 `tools/bench_toggle.json`）：

| 场景 | 总耗时 | 真正的插件操作 |
| --- | --- | --- |
| 5.2.4 `--factory-startup`（8 个模块） | 0.91 秒 | disable + save 0.039 秒 |
| 5.2.4 正常偏好（108 个已启用插件） | **163.81 秒** | `addon_disable` 0.006 秒 + `save_userpref` 0.004 秒 |

结论：慢的不是“改插件”，而是**每次都要新起一个 Blender，把它启动时加载 108 个插件的 160 多秒重跑一遍**。

三个常见疑问的答案：

1. **有没有命令行开关“加载偏好但不加载插件”？** 没有。`--factory-startup` 能跳过插件，但也跳过用户偏好，用它保存会把 108 条记录清空；`--disable-crash-handler`、`--no-splash` 之类只省 1–2 秒。
2. **每次启用/禁用都要后台开 Blender 吗？** 以前是，现在不是：Blender 已经开着时直接在它的主线程里改，不重启、不新开进程。
3. **用 C 写会不会快？** 不会。耗时发生在 Blender 进程内部逐个 import + register 插件解释执行，外壳是 Python 还是 C 与它无关。只有“自己解析并回写 `userpref.blend`”这条路 C 才有意义，但 SDNA 格式 2.93–5.2 各不相同、可能被压缩，为了省几毫秒去手写格式风险不划算（而且 Python 读 3 MB 本就是毫秒级）。

## 二、修改内容

### 1. 桥接升级到 v1.1（`app/core/bridge/bm_bridge.py`）

| 项目 | 说明 |
| --- | --- |
| 版本 | `BRIDGE_VERSION = "1.1"`，实例文件里也记录该版本 |
| 命令 | 新增 `set`（启用/禁用，可带 `save`）；`save` 也改成走主线程 |
| 线程模型 | socket 线程只做校验与入队，`bpy.ops` 全部由 `bpy.app.timers`（0.2 秒一拍）在主线程执行（`bpy.ops` 不是线程安全的） |
| 结果 | 返回 `{ok, module, before, after, saved, message}`，管理器据此判断是否真的改了 |
| 快照 | 有任务时立即刷新；平时每 3 拍（约 0.6 秒）刷一次，比原来的 0.5 秒固定刷新更省 |
| 批处理 | 批量只在最后一个插件上 `save_userpref()`，避免反复写 3 MB 偏好文件 |
| 校验 | 模块名必须匹配 `[A-Za-z0-9_.-]{1,120}`，防止拼出奇怪路径 |
| 就绪判断 | 主线程定时器跑起来才置 `ready=True`；`ping` 返回 `ready/uptime` |
| 超时 | 等待方超时后任务标记 `cancelled`，之后不会偷偷执行（返回“本次未改动任何插件，已取消”） |
| 后台模式 | `--background` 没有主线程事件循环，`set/save` 直接拒绝并说明，不冒险执行 |

### 2. 管理器侧新增能力（`app/core/live_bridge.py`）

- `ping(version)`：读运行实例的桥接版本、是否可切换、是否已就绪；
- `supports_toggle(version)`：只有桥接 ≥ 1.1、非后台模式、已就绪才允许，否则返回可直接展示的原因；
- `toggle(version, modules, enable, save)`：逐个下发 `set`，汇总每条结果；旧桥接收到的“未知命令”会被识别为 `unsupported`；
- 操作后自动失效该版本的实时缓存，状态列立刻重新取。

### 3. 新增编排层（`app/core/addon_toggle.py`）

三条路径自动选择，界面无需关心：

1. `live`：该版本 Blender 正在运行且桥接可用 → 在运行实例里改（实测 0.15–1.5 秒）；
2. `background`：没在运行 → 原来的后台流程 `tester.toggle_addons()`（一次启动处理全部选中插件）；
3. `blocked`：在运行但桥接缺失/过旧/没响应/还在启动 → **明确拦下并说明原因，绝不静默另起后台 Blender**，否则后台那次 `save_userpref()` 会把用户正开着的界面偏好覆盖掉。

`live` 路径会先用实时状态跳过“已是目标状态”的插件，结果里带 `mode`、`verified`、`duration_ms`，并在 `log_dir` 写 `toggle_live_<版本>_<动作>_<时间>.log`。

### 4. 界面（`app/ui/pages/addons.py`、`app/ui/pages/install.py`、`app/ui/pages/settings.py`）

- 单个/批量启用、安装页“启用”按钮：出确认框前先 `plan()`，文案按实际路径变：
  - 运行中：“将在你正在运行的 Blender 里直接切换并保存偏好，通常不到 1 秒。不会另起 Blender 进程。”——去掉原来的“建议先关闭 Blender”；
  - 未运行：说明会后台启动，插件多时需要时间；
  - 被拦下：弹出三条出路（手动切换 / 关闭后再操作 / 设置中心更新桥接并重启 Blender），不再让用户白等。
- 进度文字分路径：“在运行中的 Blender 内部切换，不会重启 Blender…” / “启动 Blender 并加载已启用插件，可能较慢…”；
- 结果框新增“方式”一行，`live` 路径额外显示实测耗时；
- 设置中心的桥接说明补充“v1.1 起支持在运行实例内切换，更新后需重启 Blender 才生效”。

### 5. 版本号

`app/config.py`、`app/services/database.py` 两处 `APP_VERSION` / `app_version` → `2.0.5`；README 新增 V2.0.5 章节并更新功能说明、已知限制、测试命令。

## 三、测试结果（`tools/test_v205.py`，31/31 通过）

A 部分（16 项，纯逻辑）：桥接版本、后台模式拒绝、`save` 经主线程队列执行、非法模块名拦截、未就绪拒绝、超时取消、`plan()` 三路判定、live 跳过已目标状态、旧桥接 `unsupported` 处理、blocked 不静默回退。

B 部分（15 项，真实 Blender 5.2 GUI + **临时配置副本**，全程不碰你的 `userpref.blend`）：

| 检查 | 结果 |
| --- | --- |
| 桥接安装并启动 | 启动 1.5 秒后实例文件出现，版本 1.1 |
| 主线程就绪（109 个插件加载完） | +8.1 秒 |
| `ping` | `bridge=1.1`、`can_toggle=True`、`ready=True` |
| 实时读到启用模块 | 109 个，快照延迟 0.0 秒 |
| 禁用 `ANIMAX` | 成功，**1.45 秒**，`before=True → after=False`，`saved=True` |
| 重新启用 `ANIMAX` | 成功，**0.15 秒** |
| 偏好文件 | `userpref.blend` 的 mtime 由 Blender 自己改写（说明是 `save_userpref()` 落的盘，不是管理器伪造） |
| 重复启用 | 返回“已是目标状态，未做改动” |
| 实时状态 | 禁用后不在列表、启用后回到列表 |

对比：同一台机器“后台启动 Blender 再改”是 163.8 秒。省掉的就是那一次启动。

另外：`tools/test_ui_state.py` 14/14、`tools/smoke_test.py` 冒烟 7 页全部正常。`tools/test_v204.py` 那组用例要验证“启动 → 关闭”的完整变化，要求该版本 Blender 当前是关闭的；你的 5.2 正开着时脚本会直接跳过并提示，不会给出误报失败（`tools/test_v204_results.json` 里已注明这次重跑的环境冲突）。

## 四、使用提示

1. 桥接已随本次代码更新为 v1.1，但**当前正在运行的 Blender 里加载的还是旧版 v1.0**，需要重启一次 Blender 才会加载新的 startup 脚本。重启前管理器会提示“运行中的 Blender 加载的是旧版桥接 v1.0”，并拒绝在内切换（不会退回后台启动）。
2. Blender 刚打开、还在加载插件时（主线程定时器未就绪）点启用会被拦下并提示“还在启动”，等界面可用再点即可。
3. Blender 正在渲染或弹着模态窗口时，定时器不跑，请求会超时并明确说“未改动任何插件，已取消”——不会出现“提示失败但状态其实变了”。
4. 没开 Blender 时仍然是原来的后台流程，慢是 Blender 启动本身的代价，不是程序空转。

## 五、涉及文件

- 修改：`app/core/bridge/bm_bridge.py`、`app/core/live_bridge.py`、`app/ui/pages/addons.py`、`app/ui/pages/install.py`、`app/ui/pages/settings.py`、`app/config.py`、`app/services/database.py`、`README.md`
- 新增：`app/core/addon_toggle.py`、`tools/test_v205.py`、`tools/test_v205_results.json`、`tools/test_v205_timing.json`、`CHANGELOG_V2.0.5.md`
