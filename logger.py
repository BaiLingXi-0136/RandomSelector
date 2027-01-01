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
import re
import shutil
import sys
from datetime import date, datetime
from pathlib import Path

from config import BASE_DIR, DATA_SNAPSHOT_DIR, LOG_ARCHIVE_DIR, load_settings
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

# 日志文件名中的日期提取规则（新格式 app_YYYY-MM-DD.log，兼容旧格式 app.log.YYYY-MM-DD）
_ROTATED_LOG_NAME_RE = re.compile(r"^(?:app|debug)_(\d{4}-\d{2}-\d{2})\.log$")
_ROTATED_LOG_DATE_RE = re.compile(r"^.+\.log\.(\d{4}-\d{2}-\d{2})$")
_ROTATED_LOG_RENAME_RE = re.compile(r"^(?P<stem>.+)\.log\.(\d{4}-\d{2}-\d{2})$")
_ERROR_LOG_DATE_RE = re.compile(r"^error_(\d{8})_\d{6}\.log$")
# 数据快照文件名中的时间戳: {stem}_{YYYYMMDD}_{HHMMSS}{suffix}
_SNAPSHOT_TS_RE = re.compile(r"_(\d{8})_(\d{6})$")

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
    app_handler.namer = _rotated_log_namer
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
    debug_handler.namer = _rotated_log_namer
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


def _unique_path(directory: Path, filename: str) -> Path:
    """返回目录中不冲突的目标路径，重名时追加 _1、_2 后缀。"""
    target = directory / filename
    if not target.exists():
        return target
    stem = Path(filename).stem
    suffix = Path(filename).suffix
    index = 1
    while True:
        candidate = directory / f"{stem}_{index}{suffix}"
        if not candidate.exists():
            return candidate
        index += 1


def snapshot_data_file(data_file: Path) -> Path | None:
    """将数据文件快照保存至 DATA_SNAPSHOT_DIR（文件名附带时间戳，重名追加后缀）。

    在数据保存成功后调用，归档旧日志时按日志日期配对移入 archive/，
    从而备份“旧日志时刻”的数据文件而非归档时刻的当前数据。
    失败静默返回 None，不影响数据保存。
    """
    try:
        data_file = Path(data_file)
        if not data_file.is_file():
            return None
        DATA_SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        target_name = f"{data_file.stem}_{timestamp}{data_file.suffix}"
        target = _unique_path(DATA_SNAPSHOT_DIR, target_name)
        shutil.copy2(str(data_file), str(target))
        return target
    except Exception:
        return None


def _rotated_log_namer(default_name: str) -> str:
    """将 TimedRotatingFileHandler 生成的 app.log.YYYY-MM-DD 转为 app_YYYY-MM-DD.log。

    保留 .log 结尾，避免归档重名时产生畸形文件名，并让轮转文件与 error_*.log 风格一致。
    """
    path = Path(default_name)
    match = _ROTATED_LOG_RENAME_RE.match(path.name)
    if match is None:
        return default_name
    return str(path.with_name(f"{match.group('stem')}_{match.group(2)}.log"))


def _log_file_date(path: Path) -> date | None:
    """从旧日志文件名中提取其所属日期（无法识别时返回 None）。

    支持新格式 app_YYYY-MM-DD.log / debug_YYYY-MM-DD.log、旧格式 *.log.YYYY-MM-DD
    以及 error_YYYYMMDD_HHMMSS.log。
    """
    name = path.name
    for regex, fmt in (
        (_ROTATED_LOG_NAME_RE, "%Y-%m-%d"),
        (_ROTATED_LOG_DATE_RE, "%Y-%m-%d"),
        (_ERROR_LOG_DATE_RE, "%Y%m%d"),
    ):
        match = regex.match(name)
        if match:
            try:
                return datetime.strptime(match.group(1), fmt).date()
            except ValueError:
                return None
    return None


def _latest_snapshot_for(log_date: date) -> Path | None:
    """返回与给定日期同一天的最后一份数据快照（无则返回 None）。"""
    try:
        if not DATA_SNAPSHOT_DIR.is_dir():
            return None
        candidates: list[tuple[datetime, Path]] = []
        for path in DATA_SNAPSHOT_DIR.iterdir():
            if not path.is_file():
                continue
            match = _SNAPSHOT_TS_RE.search(path.stem)
            if match is None:
                continue
            try:
                ts = datetime.strptime(match.group(1) + match.group(2), "%Y%m%d%H%M%S")
            except ValueError:
                continue
            if ts.date() == log_date:
                candidates.append((ts, path))
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0])
        return candidates[-1][1]
    except OSError:
        return None


def _archive_data_snapshot(log_date: date, handled_dates: set[date]) -> None:
    """将日志日期对应的数据快照移入归档目录（同一次归档内每个日期只处理一次）。"""
    if log_date in handled_dates:
        return
    snapshot = _latest_snapshot_for(log_date)
    if snapshot is None:
        return
    handled_dates.add(log_date)
    target = LOG_ARCHIVE_DIR / snapshot.name
    if target.exists():
        return
    try:
        LOG_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
        shutil.move(str(snapshot), str(target))
    except OSError:
        pass


def archive_old_logs() -> None:
    """将超出 MAX_LOG_FILES 的最旧日志移入 config/logs/archive/ 永久保留。

    每归档一个旧日志，同步将其所属日期最后一份数据快照移入同一归档目录；
    找不到对应日期的快照时仅归档日志，不备份数据文件。
    """
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        handled_dates: set[date] = set()
        for pattern in _ARCHIVE_LOG_PATTERNS:
            logs = _collect_logs(pattern)
            overflow = len(logs) - MAX_LOG_FILES
            if overflow <= 0:
                continue
            LOG_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
            for oldest in logs[:overflow]:
                log_date = _log_file_date(oldest)
                try:
                    shutil.move(str(oldest), str(_unique_path(LOG_ARCHIVE_DIR, oldest.name)))
                except OSError:
                    continue
                if log_date is not None:
                    _archive_data_snapshot(log_date, handled_dates)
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
