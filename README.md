# Mimi — DeepSeek Harness 桌宠插件

Mimi 随 DSH 启动，支持工作会话跟随、桌宠聊天和本地文件整理。右键菜单顶部的「今日助手」可以处理任务、便签、提醒和专注。DSH 会话顶部的 Mimi 右侧面板仍可管理计时和提醒。

[今日助手与桌面整理使用指南](docs/ASSISTANT.md)包含操作示例、界面预览、撤销范围和性能数据。

- 工作区基线为 `1.1.1`，`engines.dsh` 声明 `>=0.1.7-rc.1 <0.3.0`（含 0.2.x 系列）。旧版 DSH（0.1.6 及更早）请继续使用 `0.7.6`。右侧引导页的 Mimi 入口带稳定 id `mimi-companion`。
- 1.0.0 是第一个完整版：10 套造型、每套 15 个动作与拖拽姿势全部就位，素材从 349 MB 压到 152 MB。
- 1.1.0 修复了换装后交互大面积失效、拖拽没有方向/动画、头顶聊天栏不显示与落地抽搐等问题，详见 `CHANGELOG.md`。
- 本次功能改动及测试范围见[重构计划与验收记录](docs/REFACTOR-PLAN.md)。
- 已有 DSH 的用户直接沿用当前安装，无需为这组功能另装一套 DSH。
- npm：<https://www.npmjs.com/package/mimi-desktop-pet>
- 源码：<https://github.com/mekos2772/dsh-plugin-mimi>

## 桌宠常用操作

| 右键入口 | 使用方法 |
| --- | --- |
| 今日助手 → 今日清单 | 在本地输入 `记一下 买牛奶` 或 `待办 周报｜收集数据｜写摘要`。任务与到期提醒可直接处理。 |
| 今日助手 → 问 Mimi | 从所选记录生成可编辑草稿，发送后可把回答存为便签或生成任务草稿。 |
| 整理桌面 | 选择目录或文件，预览分类，勾选并确认移动。可以撤销最近一批。 |
| 记录与任务 → 全部便签 | 在全部、归档、回收站中搜索。编辑冲突可另存副本。删除后可在回收站恢复，保留期为 7 天。 |
| 记录与任务 → 任务 → 全部任务 | 选择任务后点「完成这一步」。已完成的任务可撤销末步，已取消的任务可恢复。 |
| 设置 → 健康小卡 → 设置日期、时段与间隔 | 分别设置喝水、护眼、活动肩颈的开关、星期、每天一到两个时段、间隔及上限。默认关闭，默认时段为周一至周五 09:00–18:00。 |
| 陪她一会儿 → 布置小空间 | 选择最多三件物品。点「编辑布局」后拖动物品，再打开同一菜单保存或取消。 |
| 造型 | 先试穿，再选「保存这套」或「取消试穿」。 |

便签、任务和收尾写入失败时，输入会留在当前卡片中供修正和重试。草稿仅在本次运行中保留。

## DSH 内嵌专注与提醒

打开一个 DSH 会话，点击顶部 **Mimi**，或在右侧面板的新标签引导页选择 Mimi。

| 操作 | 行为 |
|---|---|
| 开始专注 | 默认 25 分钟，可设置 1–240 分钟；支持暂停、继续、取消和 5 分钟休息 |
| 勿扰 | 减少自主走动和普通工具提示；保留正常回复、待回答及待批准入口 |
| 一句话安排 | 例如“陪我专注 25 分钟”“20 分钟后提醒我喝水”“明天 18:00 提醒我下班” |
| 提醒 | 添加、修改、完成、取消、稍后 10 分钟；到期后仍保留在待处理列表 |
| 最近通知 | 查看专注和提醒记录；气泡消散后仍可找回 |
| 桌宠右键或陪伴气泡 | 请求 DSH 打开 Mimi 面板；不弹出另一个窗口 |

这些操作在本机计算，不消耗模型调用。

专注开始默认开启本次勿扰；暂停、取消或结束后恢复原来的独立勿扰设置。Windows 锁屏、休眠以及重启恢复后保持暂停，由用户手动继续。DSH 退出或插件卸载会保存并关闭桌宠；关闭期间不提供后台提醒，下次启动补记未送达的到期事项。

## 原有桌宠能力

- **10 套造型 × 15 个动作**（摸头、戳脸、庆祝、挥手、点头、打哈欠、鼓掌、落地恢复、倾听、抬头、害羞、坐姿、歪头、左右走），每套都带拖拽姿势。
- 23 套正式动作、Live Rig v5、视线跟随、呼吸、眨眼和微笑。
- 分区触摸、摸头后击掌、投喂、拖拽/落地、久坐久睡和欢迎回来。
- DSH 工作会话跟随和独立桌宠会话。桌宠模式可在「问 Mimi」中回看近期对话。
- 内置 Computer Use `0.3.1`：窗口观察、点击、输入、按键、滚动与拖动，沿用操作后重新观察的规则；DSH 0.1.7+ 装有官方 computer-use 契约包时，以 `mimi-computer-use` 认领唯一提供方席位，席位被其他提供方占用时自动让位。`0.3.1` 起 peer 依赖放宽到 `<0.3.0`，在 DSH 0.2.0 系列上不再被官方闸门跳过。
- 好感度只来自既有桌宠互动和受限的正向聊天；工作任务、专注、休息和提醒均不加减好感度。

## 设置与已有配置

配置命名空间为 **`mimi-pet`**（profile 条目 id）。DSH `0.1.7` 的设置界面只为带 live 字段的条目自动生成表单；Mimi 的字段都随插件重启生效，因此没有自动表单页——通过 profile 的 `cordis.patch.yml` 文档（DSH 设置中的文档编辑器）或重装插件修改 `mimi-pet` 条目的 `config`，更改后 DSH 重启插件，宿主和桌宠在同一生命周期使用同一组配置。

| 字段 | 默认值与说明 |
|---|---|
| `enabled` | `true`，随 DSH 启动和退出 Mimi |
| `companionEnabled` | `true`，启用内嵌专注与提醒（更改后随插件重启生效） |
| `focusMinutes` | `25`，默认专注时长，范围 1–240 分钟（更改后随插件重启生效） |
| `petDir` | 空，优先使用插件内 `pet/`；可显式指向现有本地项目 |
| `python` | 空，自动探测 `pythonw.exe`；可指定已安装解释器的完整路径 |
| `scale` | `100`，桌宠缩放百分比，范围 1–200 |
| `computerUseEnabled` | `true`，启用 Windows 界面操作 |
| `computerUseAskBeforeActions` | `false`，是否每个界面动作都请求 DSH 批准 |
| `computerUseScreenshot` | `true`，观察时附带窗口截图 |
| `computerUseGrid` | `true`，截图显示编号点选标记 |

旧版使用的 `mimiPet` 命名空间在 DSH `0.1.7` 中同样不被识别（设置按 profile 条目 id `mimi-pet` 归档）。本版不删除、覆盖或自动迁移旧设置；原 bundle 的 entry config 仍作为基础配置。如果曾在 `mimiPet` 中自定义关闭能力、Python 路径、缩放等，应在启用更新前把对应字段复制到 `mimi-pet`，保留原配置作为备份。

陪伴数据位于 `%APPDATA%\MimiDesktopPet\companion.json`，独立于好感度和 DSH 会话数据，支持原子保存及损坏备份。

## 依赖、权限与边界声明

本节对应插件市场供应链审查所需的权限与依赖声明。

**运行时依赖**：Node.js ≥ 18、DSH `>=0.1.7-rc.1 <0.3.0`（`engines`）；npm 依赖 `@deepseek-ai/schemastery` 与 `@milkuovo/dsh-computer-use`（均由 registry 解析，无捆绑副本）；桌宠本体为随包分发的 Python 3.11 + PySide6 运行时（`pet/`），由宿主自动探测本机 `pythonw.exe` 启动。

**能力与权限**：

| 类别 | 实际使用范围 |
|---|---|
| 文件 | 读写 `%APPDATA%\MimiDesktopPet\*`（好感度、陪伴、状态，原子保存）；读取插件自身的 `pet/` 素材与运行文件；`%TEMP%` 下的日志与截图临时文件。便签导出写入用户选择的位置。桌面整理检查所选文件元数据，确认后移动或还原文件，最近一批的路径和元数据保存在本地 |
| 网络 | 仅连接 DSH 本机回环（`127.0.0.1:<port>` 的 HTTP RPC 与 `remote.mux` WebSocket）；启动时查询一次 `registry.npmjs.org` 检查插件更新（失败静默）。不连接其他外部服务 |
| 凭据 | 仅使用 DSH 自己签发的会话令牌（`authenticatedUrl`）连接本机 DSH；不读取、存储或转发任何第三方密钥 |
| 命令/进程 | 启动并管理一个 `pythonw.exe` 子进程（桌宠本体）；Computer Use 通过 PowerShell UIA 内核执行界面观察与输入。全部子进程随插件卸载终止 |

AI 聊天由 DSH 通过所配置的模型服务处理。桌宠实时接收回答需要 `websocket-client`。整理文件和本地指令均在本机执行。

**失败边界**：DSH 未运行时桌宠不启动；素材缺失时启动报错提示而非静默失败；桌宠进程崩溃不影响 DSH 宿主；更新检查离线静默；陪伴数据损坏时自动回滚备份。高权限能力（Computer Use 界面操作）默认开启，可在配置中关闭或改为逐动作请求 DSH 批准。

## 本地开发与验证

从本仓库根目录运行。完整测试需要 Python 3.11+、PySide6、NumPy、Pillow 和 Node.js。macOS/Linux 命令、测试范围及验收步骤见[重构计划](docs/REFACTOR-PLAN.md)。

```powershell
$env:QT_QPA_PLATFORM='offscreen'
$env:PYTHONPATH='pet/mimi_app/src'
$env:MIMI_DEBUG_LOG='0'
$env:MIMI_SINGLETON_KEY="mimi-test-$PID"
$env:APPDATA = [System.IO.Directory]::CreateTempSubdirectory().FullName
python -X utf8 -m unittest discover -s pet/mimi_app/tests -q
python -X utf8 -m mimi_pet --dry-run
node --test tests/companion-timers.test.mjs
```

## 发布与规划

| 文档 | 内容 |
|---|---|
| [`CHANGELOG.md`](CHANGELOG.md) | 逐版本用户可见变更 |
| [`docs/RELEASE-1.1.0.md`](docs/RELEASE-1.1.0.md) | 1.1.0 发布说明：七个缺陷的成因、修复与验证数据 |
| [`docs/PLAN-ASSET-SPLIT.md`](docs/PLAN-ASSET-SPLIT.md) | **下一步**：素材拆包计划（当前包 198.9 MB，上限 200 MB） |

## 许可

MIT
