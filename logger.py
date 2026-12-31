"""统一日志模块

基于 Python 标准库 logging，提供按天滚动的文件日志 + 控制台输出。
日志格式: [时间戳] [级别] [模块] 消息

日志分级写入：
- app.log  — INFO 及以上（INFO / WARN / ERROR），日常操作和异常信息
- debug.log — 仅 DEBUG（需在选项中启用），详细调试信息，避免干扰主日志
- stdout   — 仅启用调试日志时输出（DEBUG 及以上），正常启动时保持静默

用法:
    from logger import get_logger
    log = get_logger(__name__)
    log.info("something happened")
    log.debug("detailed debug info")  # 需启用 debug_log 后才写入文件
"""

import logging
import shutil
import sys
from datetime import datetime
from pathlib import Path

from config import BASE_DIR, LOG_ARCHIVE_DIR, get_data_file_path, load_settings
from constants import MAX_LOG_FILES

# ---------- 常量 ----------

LOG_DIR = BASE_DIR / "config" / "logs"
LOG_FORMAT = "[%(asctime)s.%(msecs)03d] [%(levelname)-5s] [%(module)-8s] %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

# 模块名最多显示 8 个字符
_MODULE_MAX_LEN = 8

# 当前正在写入的日志文件，归档时跳过
_ACTIVE_LOG_FILES = {"app.log", "debug.log"}

# 按分组归档的日志文件名模式
_ARCHIVE_LOG_PATTERNS = ("error_*.log", "app*", "debug*")

# 调试日志开关（默认关闭，由 config/settings.json 中的 debug_log_enabled 控制）
_debug_log_enabled = False

# ---------- 过滤器 ----------


class _DebugOnlyFilter(logging.Filter):
    """仅放行 DEBUG 级别的日志记录，过滤掉 INFO 及以上。"""

    def filter(self, record):
        return record.levelno == logging.DEBUG


class _DebugLogGateFilter(logging.Filter):
    """根据 _debug_log_enabled 开关控制是否放行 DEBUG 日志。

    默认不放行（debug.log 为空），用户通过"工具 → 选项"启用后才写入。
    """

    def filter(self, record):
        return _debug_log_enabled


class _AsyncioCloseResetFilter(logging.Filter):
    """过滤关闭窗口时 asyncio Proactor 传输层清理套接字产生的无害 ConnectionResetError。

    Flet 桌面模式下 Python 进程与本机 Flutter 窗口通过 localhost TCP 通信；关闭窗口时
    对端进程退出导致连接被重置，_ProactorBasePipeTransport._call_connection_lost() 中
    调用 socket.shutdown() 时抛出 WinError 10054，由 asyncio 默认异常处理器记为 ERROR。
    该异常发生在退出阶段且不影响功能，仅过滤这一特定场景，其他 asyncio 异常照常记录。
    """

    def filter(self, record):
        exc_info = record.exc_info
        if (
            record.name == "asyncio"
            and record.levelno == logging.ERROR
            and exc_info
            and exc_info[0] is ConnectionResetError
            and "_ProactorBasePipeTransport._call_connection_lost" in record.getMessage()
        ):
            return False
        return True


# ---------- 模块名裁剪 Formatter ----------


class _ShortModuleFormatter(logging.Formatter):
    """将模块名裁剪/补齐到固定宽度（8个字符），级别名缩为5个字符"""

    def format(self, record):
        record.module = record.name.split(".")[-1][:_MODULE_MAX_LEN].ljust(_MODULE_MAX_LEN)
        # 统一级别名为 5 字符: INFO / WARN / ERROR
        if record.levelname == "WARNING":
            record.levelname = "WARN "
        elif record.levelname == "CRITICAL":
            record.levelname = "CRIT "
        record.levelname = record.levelname.ljust(5)[:5]
        return super().format(record)


# ---------- 初始化 ----------

_initialized = False


def setup_logging() -> None:
    """初始化日志系统（在 main.py 启动时调用一次）。

    - 按天滚动文件日志，超出数量上限的旧日志归档至 config/logs/archive/
    - 仅当设置中启用调试日志时输出到 stdout
    """
    global _initialized, _debug_log_enabled
    if _initialized:
        return
    _initialized = True

    # 启动时先读取调试开关，保证首条日志的控制台输出策略即已生效
    _debug_log_enabled = bool(load_settings().get("debug_log_enabled", False))

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    archive_old_logs()

    # 避免重复添加 handler（测试等场景）
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)

    if root.handlers:
        return

    formatter = _ShortModuleFormatter(
        fmt=LOG_FORMAT,
        datefmt=DATE_FORMAT,
    )

    from logging.handlers import TimedRotatingFileHandler

    # 主日志 handler：INFO 及以上 → app.log（按天滚动，backupCount=0 不自动删除）
    app_handler = TimedRotatingFileHandler(
        filename=str(LOG_DIR / "app.log"),
        when="midnight",
        interval=1,
        backupCount=0,
        encoding="utf-8",
    )
    app_handler.suffix = "%Y-%m-%d"
    app_handler.setFormatter(formatter)
    app_handler.setLevel(logging.INFO)
    app_handler.addFilter(_AsyncioCloseResetFilter())

    # 调试日志 handler：仅 DEBUG → debug.log（按天滚动，backupCount=0 不自动删除）
    debug_handler = TimedRotatingFileHandler(
        filename=str(LOG_DIR / "debug.log"),
        when="midnight",
        interval=1,
        backupCount=0,
        encoding="utf-8",
    )
    debug_handler.suffix = "%Y-%m-%d"
    debug_handler.setFormatter(formatter)
    debug_handler.setLevel(logging.DEBUG)
    debug_handler.addFilter(_DebugOnlyFilter())
    debug_handler.addFilter(_DebugLogGateFilter())

    # 控制台 handler：默认静默，仅在设置中明确启用调试日志后输出全部级别
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)
    console_handler.setLevel(logging.DEBUG)
    console_handler.addFilter(_DebugLogGateFilter())
    console_handler.addFilter(_AsyncioCloseResetFilter())

    root.addHandler(app_handler)
    root.addHandler(debug_handler)
    root.addHandler(console_handler)


# ---------- 日志归档 ----------


def _collect_logs(pattern: str) -> list[Path]:
    """收集匹配模式的日志文件（不含当前活动日志），按修改时间从旧到新排序。"""
    logs = []
    for path in LOG_DIR.glob(pattern):
        try:
            if not path.is_file() or path.name in _ACTIVE_LOG_FILES:
                continue
            # 仅保留日志类文件（app.log、app.log.2026-08-03 等）
            if path.suffix not in (".log", "") and ".log." not in path.name:
                continue
            logs.append(path)
        except OSError:
            continue
    return sorted(logs, key=lambda p: p.stat().st_mtime)


def _unique_archive_path(filename: str) -> Path:
    """返回归档目录中不冲突的目标路径，重名时追加 _1、_2 后缀。"""
    target = LOG_ARCHIVE_DIR / filename
    if not target.exists():
        return target
    stem = Path(filename).stem
    suffix = Path(filename).suffix
    index = 1
    while True:
        candidate = LOG_ARCHIVE_DIR / f"{stem}_{index}{suffix}"
        if not candidate.exists():
            return candidate
        index += 1


def _backup_data_file() -> None:
    """将当前数据文件备份至归档目录（文件名附带时间戳，重名追加后缀）。"""
    try:
        data_file = get_data_file_path()
        if not data_file.is_file():
            return
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        target_name = f"{data_file.stem}_{timestamp}{data_file.suffix}"
        shutil.copy2(str(data_file), str(_unique_archive_path(target_name)))
    except Exception:
        pass


def archive_old_logs() -> None:
    """将超出 MAX_LOG_FILES 的最旧日志移入 config/logs/archive/ 永久保留。

    发生归档时，同步将当前数据文件备份到同一归档目录。
    """
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        archived = False
        for pattern in _ARCHIVE_LOG_PATTERNS:
            logs = _collect_logs(pattern)
            overflow = len(logs) - MAX_LOG_FILES
            if overflow <= 0:
                continue
            LOG_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
            for oldest in logs[:overflow]:
                try:
                    shutil.move(str(oldest), str(_unique_archive_path(oldest.name)))
                    archived = True
                except OSError:
                    pass
        if archived:
            _backup_data_file()
    except Exception:
        pass


def set_debug_log_enabled(enabled: bool) -> None:
    """设置调试日志开关。

    - True  → DEBUG 日志写入 debug.log，并允许控制台输出
    - False → 不写入任何 DEBUG 日志，控制台保持静默（默认）

    在"工具 → 选项"中由用户控制。
    """
    global _debug_log_enabled
    _debug_log_enabled = enabled


def is_debug_log_enabled() -> bool:
    """返回调试日志开关的当前状态。"""
    return _debug_log_enabled


def get_logger(name: str) -> logging.Logger:
    """获取指定名称的 logger（便捷函数）。

    Usage:
        from logger import get_logger
        log = get_logger(__name__)
    """
    return logging.getLogger(name)
