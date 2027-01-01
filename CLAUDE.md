# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
# 安装依赖（版本已锁定）
pip install -r requirements.txt

# 开发模式运行
python main.py

# 打包为 Windows EXE + Inno Setup 安装包（版本号自动从 constants.APP_VERSION 读取）
python build.py

# 仅清理上次打包产物
python build.py --clean-only

# 打包但跳过 Inno Setup 安装包
python build.py --no-installer
```

依赖（`requirements.txt`）：`flet == 0.28.3`、`flet-desktop == 0.28.3`、`pandas == 3.1.2`、`openpyxl == 3.1.5`、`pyinstaller >= 3.1.0`
运行环境：Python ≥ 3.12（Windows）。注意：flet 锁定 0.28.3，1.x 不兼容。

项目当前没有自动化测试套件（无 `tests/`、`run_tests.py`）。

## Architecture Overview

**Flet 桌面应用**（基于 Flutter 的 Python GUI），从 Excel 人员名单中随机抽取人员。

### 数据流

```
main.py              → 入口：单实例互斥体（Windows Named Mutex）→ ft.app(target=main)
  ├── logger.py       → 统一日志模块：DEBUG/INFO 双通道、按天滚动、超量归档
  ├── config.py       → 路径抽象层：BASE_DIR（可写）/ RESOURCE_DIR（只读）/ LOG_DIR / LOG_ARCHIVE_DIR
  ├── error_handler.py → 全局异常捕获（monkey-patch Flet 事件循环）+ 集成主日志 + 错误弹窗
  ├── update_check.py → GitHub 版本检测（纯标准库，hosts DNS 劫持回退 IP 直连）
  ├── download_manager.py → 后台下载管理器：暂停/恢复/取消/断点续传/大小校验
  ├── constants.py    → 所有颜色、字体、标签、尺寸、限制值（唯一配置源）
  ├── dialogs.py      → AlertDialog 工厂：关于、帮助、Markdown 查看器、选项、确认对话框
  ├── ui_helpers.py   → DataTable / 菜单项构建器
  └── RandomSelectorUI → 主界面 + 所有业务逻辑
        ├── PersonnelManager   → pandas Excel 读写 + 选中状态管理
        ├── FileLockMonitor    → 后台线程轮询文件可写入性
        ├── dialogs            → AlertDialog 工厂函数
        └── update_check / download_manager → 版本检查与后台下载
```

`main(page)` 内启动顺序：`setup_logging()` → `bootstrap()` → `setup_error_handler(page)` → 构建主界面 → 首次运行帮助弹窗 → 自动检查更新（后台线程）→ `setup_file_monitor()`。
窗口尺寸按系统 DPI 自适应，限制在屏幕宽 85% / 高 80% 以内（`main.py`）。

### 核心设计决策

**路径双轨制** (`config.py`)：
- `BASE_DIR` — 可写数据目录。开发时 = 项目根目录，PyInstaller 打包后 = exe 所在目录
- `RESOURCE_DIR` — 只读资源目录。开发时 = 项目根目录，打包后 = `sys._MEIPASS`（PyInstaller 临时解压目录）
- `CONFIG_DIR = BASE_DIR / "config"`，另有 `DATA_DIR`、`LOG_DIR`、`LOG_ARCHIVE_DIR = LOG_DIR / "archive"`、`DATA_SNAPSHOT_DIR = CONFIG_DIR / "data_snapshots"`、`SETTINGS_FILE`
- `bootstrap()` 在首次运行时将 `docs/` 和默认 `DefaultList.xlsx` 从 RESOURCE_DIR 复制到 BASE_DIR
- 新增只读资源需同时更新 `config.bootstrap()` 与 `build.py` 的 `DATAS`

**全局异常捕获** (`error_handler.py`)：
Flet 将同步事件处理器（`on_click` 等）通过 `ThreadPoolExecutor` 执行，异常会被 `Future` 吞掉，`sys.excepthook` 无法捕获。解决方案：
1. **主路径**：Monkey-patch `Page.__context_wrapper`（通过 Python name mangling `_Page__context_wrapper`），在用户回调外层包裹 try/except
2. **兜底**：`sys.excepthook` 覆盖，处理事件循环之外的异常（如后台线程）
异常发生时写入 `config/logs/error_YYYYMMDD_HHMMSS.log` 和主日志（模块标签 `ERROR`），并弹出错误对话框；弹窗 Traceback 截取前 30 行。

**文件占用监测** (`file_monitor.py`)：
后台守护线程每 `FILE_MONITOR_INTERVAL`（3 秒）尝试 `open(path, 'a')` 检测文件是否被 Excel/WPS 锁定。状态变化时通过回调通知 UI 层：锁定时显示橙色警告栏、禁用拖地模式并强制切回临时模式；解锁后自动恢复。

**种子系统** (`random_selector_ui.py`)：
- `seed_enabled=True` → 使用固定种子值（`seed_value`，默认 `DEFAULT_SEED = 1589564`），相同种子+相同数据=相同结果
- `seed_enabled=False` → 每次抽选自动生成随机种子并缓存在 `_effective_seed` 中
- `start_selection()` 重置 `_effective_seed = None`；回溯替换后也会重置，使下次回溯产生不同结果
- 种子信息会写入运行日志

**两种抽选模式**：
- **临时模式**：1~20 人（用户输入），不保存状态到文件
- **拖地模式**：固定 3 人，将选中状态写入 Excel。每天仅允许一次（依据 `选择时间` 是否为当天），重复点击弹出确认对话框（确认后清除最近 3 条并重抽）

**回溯替换** (`random_selector_ui.py`)：
输入学号实时校验（绿色=在选中列表中，红色=不在），点击"回溯替换"后从候选池随机选 1 人替换。`_backtracked_ids` 记录本轮已回溯剔除的学号，防止重复选中同一人；拖地模式会同步更新 Excel 的选中状态与时间。

**版本检测与后台下载** (`update_check.py` / `download_manager.py`)：
- `check_for_updates()` / `check_for_updates_async()` 比较 GitHub 最新版本与 `APP_VERSION`；启动时若 `auto_check_update` 为 true 则静默检查
- 检测 hosts 文件 DNS 劫持（如 Steam++），命中时回退 GitHub IP 直连
- `DownloadManager` 在后台线程下载安装包，支持暂停/恢复（`threading.Event`）、取消、HTTP Range 断点续传、文件大小校验；下载目录可由 `download_path` 配置（空 = 系统 Downloads 文件夹）
- 主界面底部显示下载进度条、速度、剩余时间与"打开安装包"按钮

**运行日志** (`logger.py`)：
基于 Python 标准库 `logging` 模块，全程自动记录操作日志：
- **app.log**（按天滚动，`backupCount=0` 不自动删除）：INFO 及以上（INFO / WARN / ERROR），日常操作和异常信息
- **debug.log**（按天滚动，`backupCount=0` 不自动删除）：仅 DEBUG，需在 **工具 → 选项** 启用"调试日志"开关后才写入（`set_debug_log_enabled()` 控制，默认关闭）
- **stdout**：仅当设置中启用 `debug_log_enabled` 时输出（DEBUG 及以上）；正常启动时完全静默
- **格式**：`[时间戳.毫秒] [级别] [模块] 消息` — 模块名裁剪/补齐至 8 字符，级别名统一为 5 字符（`INFO` / `WARN ` / `ERROR`）
- **级别**：`DEBUG`（调试）、`INFO`（正常操作）、`WARN`（需注意）、`ERROR`（异常）
- **模块标签**：APP / FILE / CONFIG / SELECT / BACKTRACK / CLEAR / ERROR
- **超量归档**（`archive_old_logs()`）：按 `error_*.log`、`app*`、`debug*` 三组分别按 mtime 排序，超出 `MAX_LOG_FILES`（3）的最旧文件移入 `config/logs/archive/` 永久保留；跳过当前活动文件 `app.log` / `debug.log`；重名追加 `_1`、`_2` 后缀。启动时（`setup_logging()`）和写入异常日志时触发
- **轮转命名**：`app_handler` / `debug_handler` 通过 `namer` 将轮转文件命名为 `app_YYYY-MM-DD.log` / `debug_YYYY-MM-DD.log`（保留 `.log` 后缀）；日期解析兼容旧格式 `*.log.YYYY-MM-DD`
- **数据快照与配对备份**：`PersonnelManager.save_data()` 成功写入 Excel 后调用 `snapshot_data_file()`，将数据文件复制到 `config/data_snapshots/`（命名 `{stem}_{YYYYMMDD_HHMMSS}{suffix}`）；归档旧日志时按日志文件名中的日期（`app_YYYY-MM-DD.log` / `debug_YYYY-MM-DD.log` / `error_YYYYMMDD_HHMMSS.log`，兼容旧格式 `*.log.YYYY-MM-DD`）取当天最后一份快照移入 `archive/`，找不到对应日期的快照则跳过数据备份（不再复制归档时刻的当前数据）
- 异常同时写入主日志和独立的 `error_YYYYMMDD_HHMMSS.log`（用于弹窗展示路径）
- 已取消原有的手动导出功能（`工具 → 导出结果...`），所有操作由日志自动记录

### Excel 数据格式

必须包含列：`姓名`、`学号`、`班级`、`性别`。程序自动维护 `是否已选`（是/否）和 `选择时间` 两列（缺失时自动补全，`选择时间` 统一转为字符串）。

### 配置持久化

`config/settings.json`（JSON，通过 `config.py` 的 `load_settings`/`save_settings` 读写；`save_settings` 会合并现有字段再写入）：

| 字段 | 说明 |
|------|------|
| `first_run` | 首次运行标记（`true` 时自动弹出帮助） |
| `data_file` | 当前数据文件路径 |
| `seed_enabled` | 是否启用固定种子 |
| `seed_value` | 种子值（非负整数） |
| `auto_check_update` | 启动时自动检查更新（默认 `true`） |
| `debug_log_enabled` | 是否允许 DEBUG 日志写入 `debug.log`（默认 `false`） |
| `download_path` | 后台下载保存目录（空字符串 = 默认 Downloads 文件夹） |

### 打包

`build.py` 流程：`clean()` → `generate_version_file()` → PyInstaller → `generate_iss_file()` / `build_installer()`。
- 从 `constants.APP_VERSION` 动态生成 `config/version_info.txt`，通过 PyInstaller `--version-file` 嵌入到 EXE 属性（文件版本、产品名称、版权等）。生成的 `version_info.txt` 已加入 `.gitignore`，只需维护 `constants.py` 中的版本号即可。
- PyInstaller 使用 `--windowed --clean --noconfirm`，资源通过 `DATAS` 打包：`config/icon.ico`、`config/data/DefaultList.xlsx`、`docs/`、`README.md`
- 自动生成 Inno Setup 脚本 `config/RandomSelector_v{APP_VERSION}_Setup.iss`，找到 `ISCC.exe` 时编译安装包，输出到 `dist/RandomSelector_v{APP_VERSION}_Setup.exe`；可用 `--no-installer` 跳过

### 编码约定（详见 `docs/DEVELOPER.md`）

- 所有颜色/字号/尺寸/文案常量集中在 `constants.py`，其他文件禁止硬编码
- 所有文件 I/O、JSON 解析均包裹 try/except，失败静默降级
- Flet 事件处理器签名为 `def handler(self, e)`（未使用参数命名为 `_e`）；更新控件前检查 `control.page is not None`
- 类型注解使用 Python 3.10+ 风格（`Path | None`、`tuple[bool, str | None]`）
- 菜单项通过 `ui_helpers.menu_item()` 构建；新增资源需同步 `config.bootstrap()` 与 `build.py`
- 项目文档：`README.md`（用户手册）、`docs/DEVELOPER.md`（开发者文档）、`docs/UPDATE.md`（版本记录）

### 文件分布（关键文件）

| 文件 | 行数 | 职责 |
|------|------|------|
| `random_selector_ui.py` | ~1764 | 主界面类 `RandomSelectorUI`，包含所有 UI 构建和业务逻辑 |
| `download_manager.py` | ~653 | `DownloadManager`：后台下载、暂停/续传/校验 |
| `update_check.py` | ~363 | GitHub 版本检测：DNS 劫持检测与 IP 直连回退 |
| `dialogs.py` | ~310 | AlertDialog 工厂：关于、帮助、Markdown 查看器、选项（种子/更新/调试日志/下载路径）、确认对话框 |
| `build.py` | ~275 | PyInstaller 打包脚本 + Inno Setup 安装包生成，含版本信息自动生成 |
| `error_handler.py` | ~251 | 全局异常捕获 + 集成主日志 + 错误弹窗 |
| `logger.py` | ~227 | 统一日志模块：双通道、按天滚动、超量归档至 `archive/` |
| `main.py` | ~160 | 入口：单实例互斥体 → setup_logging → bootstrap → 启动 Flet app；窗口 DPI 自适应 |
| `ui_helpers.py` | ~150 | DataTable 构建、菜单项、表格分栏 |
| `constants.py` | ~137 | 应用级常量：颜色、字体、标签、尺寸、限制值 |
| `file_monitor.py` | ~106 | `FileLockMonitor` 类，后台线程轮询文件可写性 |
| `config.py` | ~95 | 路径解析、设置读写、首次运行初始化 |
| `personnel_manager.py` | ~82 | pandas Excel 读写 + 选中状态 CRUD |
