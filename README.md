# YASB Yike

适用于 Windows 10 与 Windows 11 的状态栏，使用 Python 与 PyQt6 编写，基于 [amnweb/yasb](https://github.com/amnweb/yasb) 修改。

本项目提供简体中文界面、顶部窗口标签、底部 Dock、桌面整理、可视化配置页面、Codex 用量统计和天气位置设置。

## 项目功能

| 功能 | 本项目的修改 |
| --- | --- |
| Codex 用量 | 显示账户额度与重置时间，合并本机会话日志和数据库累计用量，统计模型分布与每日活动；支持在界面设置 Codex 程序路径 |
| 天气 | Open-Meteo 天气弹窗支持城市搜索与自定义经纬度，位置保存到配置文件；天气详情、预报和小时曲线支持简体中文 |
| 顶部状态栏 | 每个屏幕显示本屏幕的窗口标签，窗口跨屏移动时自动转移标签；支持切换、最小化、关闭、溢出列表和窗口注意提示；顶部栏可以折叠 |
| 底部 Dock | 读取 Windows 固定应用，支持拖动排序、取消固定、开始菜单入口及多显示器共享顺序 |
| 系统任务栏 | Dock 接管系统任务栏，独立进程在程序退出后恢复任务栏状态 |
| 桌面整理 | 按类型把桌面项目显示在盒子中，支持新建、解散、改名、拖动、八个方向缩放，以及列表和平铺视图切换；布局和视图选择自动保存 |
| 可视化配置 | 独立配置窗口，支持组件搜索、添加、移除和必要输入设置；保存时校验配置并保留 YAML 注释 |
| 界面语言 | 简体中文与英文切换，涵盖菜单、组件、配置窗口及 Qt 原生控件 |
| 窗口行为 | 包含 Codex 窗口恢复、窗口显示顺序、多显示器、Win+D 和标签溢出相关修改 |

默认配置包含顶部状态栏与底部 Dock，读取程序目录的 `defaults` 文件夹，保存配置和样式后自动重新加载。

## 顶部窗口标签

默认在全部已连接屏幕显示顶部状态栏，每个屏幕的窗口标签只包含本屏幕的应用窗口。同一个应用打开多个窗口时，各窗口分别按所在屏幕显示。

- 拖动窗口标题栏或使用 Windows 跨屏快捷键移动窗口后，标签自动转移到目标屏幕；最小化窗口的标签保留在所属屏幕。
- 点击标签可以激活、最小化或恢复窗口，右键菜单提供关闭等操作；窗口较多时，通过“更多应用”入口查看溢出列表。
- 应用请求用户注意时，对应标签以暖金色边框和深色背景闪烁，每秒切换一次，十秒后保留高亮，激活窗口后解除提示。
- 隐藏在溢出列表中的窗口需要处理时，“更多应用”入口同步闪烁，列表中的对应窗口持续高亮；窗口跨屏移动后，提示跟随窗口显示。

顶部栏通过 `bars.primary-bar.screens: ["**"]` 覆盖全部屏幕，窗口标签通过 `widgets.window_tabs.options.monitor_exclusive: true` 按屏幕显示。更新已有安装时，需要同步更新程序文件、安装目录的 `defaults/config.yaml` 和 `defaults/dock.css`。详细规则见[顶部应用栏分屏设计](docs/Taskbar-Per-Monitor-Design.md)。

## 桌面整理

在配置页面的“桌面整理”中启用功能，通过托盘菜单或桌面空白处的右键菜单选择“新建盒子”和“整理桌面”。Windows 11 的桌面菜单入口位于“显示更多选项”。

- 按程序与快捷方式、文档、图片与媒体、文件夹和其他类型分类，也可新建空盒子并手动拖入桌面项目。
- 拖动标题移动盒子，拖动边缘或四个角调整尺寸；标题右键菜单提供重命名、解散和视图切换。
- 列表视图中的文件和文件夹显示名称、大小和类型，程序与快捷方式仅显示名称；平铺视图采用图标在上、名称在下的紧凑网格，全部项目只显示图标和名称，长名称显示省略号，悬停显示完整名称。
- 盒子背景不透明度为 0.65，图标和文字保持清晰；隐藏横向和纵向滚动条，支持鼠标滚轮与键盘滚动。
- 盒子中收纳的项目只在盒子内显示，文件继续保留原来的位置。打开、右键菜单、复制、剪切、粘贴、删除和文件拖放使用 Windows Shell 原生能力。
- 每个盒子的名称、位置、尺寸、显示归属和视图选择自动保存。关闭功能、解散盒子或程序退出时，相关项目恢复原桌面显示；宿主异常终止后也会恢复。

盒子外的桌面图标、壁纸、框选、跨屏拖动和原生菜单继续由 Explorer 管理。详细操作与数据位置见[桌面整理说明](docs/Desktop-Host.md)。

## 运行环境

| 项目 | 要求 |
| --- | --- |
| 系统 | Windows 10 或 Windows 11 |
| Python | 3.14 及以上 |
| 界面框架 | PyQt6 6.10.2 |
| 项目版本 | 1.0.0，见[更新日志](CHANGELOG.md) |
| 许可 | MIT |

安装包包含 Python 与运行依赖。源码运行与构建使用 [pyproject.toml](pyproject.toml) 中的依赖。

## 源码运行

源码目录及桌面整理数据目录使用 D 盘。安装 Visual Studio Build Tools 的 C++ 编译工具及 Windows SDK 后，先编译原生桌面显示模块，再启动程序。

```powershell
git clone https://github.com/uitTe/yike_yasb.git
cd yike_yasb
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
& .\src\core\desktop\native\build.ps1
.\.venv\Scripts\python.exe src/main.py
```

ARM64 环境编译原生模块时，给 `build.ps1` 添加 `-Architecture arm64`。

使用 Codex 用量组件时，需要安装 Codex 并完成自己的账户登录。配置页面中的 Codex 程序路径可以填写可执行文件的完整路径。

## 配置与数据

| 文件 | 用途 |
| --- | --- |
| [config.yaml](src/defaults/config.yaml) | 状态栏、Dock、组件及语言配置 |
| [desktop.yaml](src/defaults/desktop.yaml) | 桌面整理启用设置 |
| [styles.css](src/defaults/styles.css) | 主样式及其他样式文件的引用 |
| [topbar.css](src/defaults/topbar.css) | 顶部状态栏样式 |
| [dock.css](src/defaults/dock.css) | Dock 样式 |
| [codex_usage.css](src/defaults/codex_usage.css) | Codex 用量组件与弹窗样式 |
| [schema.json](schema.json) | 配置结构，供编辑器校验使用 |
| [desktop.schema.json](desktop.schema.json) | 独立桌面整理配置结构 |
| [CHANGELOG.md](CHANGELOG.md) | 按版本记录的更新日志 |

右键点击托盘图标，选择“打开配置页面”，可以编辑组件与状态栏。保存后自动重新加载的行为由 `watch_config` 和 `watch_stylesheet` 控制。

程序配置固定保存在自身的 `defaults` 目录。天气和用量缓存默认保存在 `%LOCALAPPDATA%\YASB`，Dock 固定应用数据默认保存在程序目录的 `data` 文件夹。设置 `YASB_DATA_HOME` 可以统一指定运行数据目录。仓库忽略运行数据、日志和凭据。

桌面整理的盒子布局默认保存在 `D:/AI_GUI/YASB/desktop/boxes.json`，可通过 `YASB_DESKTOP_DATA_DIRECTORY` 指定其他 D 盘目录。

## 构建

```powershell
cd src
..\.venv\Scripts\python.exe build.py build
..\.venv\Scripts\python.exe build.py bdist_msi
```

应用目录输出到 `src/dist`，安装包输出到 `releases`，安装包名称包含北京时间戳。安装目录包含以下程序：

| 程序 | 用途 |
| --- | --- |
| `yasb.exe` | 状态栏主程序 |
| `yasbc.exe` | 命令行工具 |
| `yasb_settings.exe` | 可视化配置页面 |
| `yasb_taskbar.exe` | 系统任务栏恢复进程 |

构建使用的默认配置、示例配置、语言说明和配置页面说明均保存在仓库中。

## 测试

```powershell
New-Item -ItemType Directory -Force .\work\tests\temp | Out-Null
$env:TEMP = (Resolve-Path .\work\tests\temp).Path
$env:TMP = $env:TEMP
$env:QT_QPA_PLATFORM = "windows"
.\.venv\Scripts\python.exe -m pytest
```

保留的测试覆盖桌面盒子布局与视图保存、配置事务、退出与重载、组件导入、配置结构、中文界面、配置保存与监听、Codex 用量、天气、窗口标签分屏与注意提示，以及 Windows 接口。窗口标签分屏与注意提示检查需要至少两个真实屏幕，使用原生窗口、鼠标输入和 Windows 跨屏快捷键验证。原生桌面检查需要实际 Windows 桌面与显示器；Windows SDK 检查需要安装 Visual Studio 或包含 C++ 工具与 Windows SDK 的 Build Tools。

部分检查需要本机 Codex 登录记录、天气缓存或对应的硬件驱动，缺少这些条件时会显示跳过原因。测试会创建独立运行数据目录。

## 项目文档

| 文档 | 内容 |
| --- | --- |
| [顶部应用栏分屏](docs/Taskbar-Per-Monitor-Design.md) | 窗口按屏幕显示、跨屏移动、配置与事件处理规则 |
| [桌面整理](docs/Desktop-Host.md) | 盒子操作、列表与平铺视图、桌面菜单和布局保存 |
| [Codex 用量](docs/codex-usage.md) | 账户额度、本地用量、程序路径与统计范围 |
| [天气组件](docs/weather.md) | 城市搜索、经纬度与中文天气详情 |
| [配置页面](docs/settings-page.md) | 组件与状态栏的编辑方式 |
| [默认配置](docs/default-config.md) | 配置目录与发布维护方式 |
| [语言设置](docs/language.md) | 中文与英文界面的切换 |
| [Dock 固定应用](docs/dock-pinned-apps.md) | 排序、取消固定与数据保存 |
| [系统任务栏](docs/taskbar-replacement.md) | 任务栏接管与退出恢复 |

## 仓库内容

仓库保留源码、运行资源、构建配置、项目说明及相关测试。上游参考资料集中保存在 `work/upstream`，实验内容保存在 `work/experiments`，本地报告与验证输出保存在 `work` 中。[.gitignore](.gitignore) 统一忽略 `work`，并忽略开发工具配置、虚拟环境、构建产物、运行数据、日志和安装包。

## 许可与来源

本项目由 [amnweb/yasb](https://github.com/amnweb/yasb) 修改而来，上游项目派生自 [da-rth/yasb](https://github.com/da-rth/yasb)。项目及上游的 MIT 版权声明保存在 [LICENSE](LICENSE) 中。

其他第三方来源、版权声明和依赖发布条件见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。本项目源码采用 MIT；PyQt6 采用 GPLv3 或商业许可。使用 GPLv3 版 PyQt6 分发组合程序时，需要遵守 GPLv3 并提供完整对应源码及构建所需文件。Qt、certifi 等依赖同时保留各自的许可要求。
