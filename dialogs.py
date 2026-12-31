"""对话框构建器

集中管理所有 AlertDialog 的创建，保持 UI 层精简。
"""
import flet as ft
from pathlib import Path
from typing import Callable

from config import BASE_DIR, RESOURCE_DIR
from constants import (
    BTN_CANCEL, BTN_CONFIRM, COLOR_HINT, COLOR_SUBTLE,
    FONT_SIZE_HINT, GITHUB_ISSUES_URL, HINT_SEED, SEED_INPUT_WIDTH,
    UPDATE_OPTION_AUTO_CHECK, OPTION_DEBUG_LOG,
)


# ==================== 关于 / 帮助 ====================

def show_about_dialog(page: ft.Page):
    """打开关于对话框（内容从 ABOUT.md 读取）"""
    # 优先从可写目录查找（打包后用户可修改），其次从资源目录查找
    about_text: str = ""
    for base in (BASE_DIR, RESOURCE_DIR):
        about_path = base / "docs" / "ABOUT.md"
        if about_path.exists():
            try:
                about_text = about_path.read_text(encoding="utf-8")
                break
            except OSError:
                continue
    else:
        about_text = "无法加载关于信息"

    dialog = ft.AlertDialog(
        title=ft.Text("关于"),
        content=ft.Container(
            ft.Markdown(
                about_text,
                selectable=True,
                extension_set=ft.MarkdownExtensionSet.GITHUB_WEB,
                auto_follow_links=True,
            ),
            width=500,
        ),
        actions=[
            ft.TextButton(BTN_CONFIRM, on_click=lambda _: page.close(dialog)),
        ],
    )
    page.open(dialog)


def on_menu_about(e):
    """菜单栏事件处理器：打开关于对话框"""
    show_about_dialog(e.page)


def open_help_dialog(page: ft.Page):
    """在给定 page 上打开使用说明对话框（内容从 README.md 读取）"""
    # 优先从资源目录查找（开发模式），其次从 exe 所在目录查找（打包后）
    help_text = ""
    for base in (RESOURCE_DIR, BASE_DIR):
        readme_path = base / "README.md"
        if readme_path.exists():
            try:
                help_text = readme_path.read_text(encoding="utf-8")
                break
            except OSError:
                continue
    else:
        help_text = "无法加载使用说明"

    dialog = ft.AlertDialog(
        title=ft.Text("使用说明"),
        content=ft.Column(
            [
                ft.Markdown(
                    help_text,
                    selectable=True,
                    extension_set=ft.MarkdownExtensionSet.GITHUB_WEB,
                    auto_follow_links=True,
                ),
            ],
            scroll=ft.ScrollMode.AUTO,
            width=700,
            height=450,
        ),
        actions=[
            ft.TextButton("用户反馈", on_click=lambda _: page.launch_url(GITHUB_ISSUES_URL)),
            ft.TextButton(BTN_CONFIRM, on_click=lambda _: page.close(dialog)),
        ],
    )
    page.open(dialog)


def on_menu_help(e):
    """菜单栏事件处理器：打开使用说明对话框"""
    open_help_dialog(e.page)


# ==================== Markdown 文件查看器 ====================

def show_md_viewer_dialog(page: ft.Page, file_path: Path):
    """打开任意 Markdown 文件查看对话框"""
    try:
        md_text = file_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        md_text = f"无法读取文件：{file_path.name}"

    dialog = ft.AlertDialog(
        title=ft.Text(f"查看 - {file_path.name}"),
        content=ft.Column(
            [
                ft.Markdown(
                    md_text,
                    selectable=True,
                    extension_set=ft.MarkdownExtensionSet.GITHUB_WEB,
                    auto_follow_links=True,
                ),
            ],
            scroll=ft.ScrollMode.AUTO,
            width=700,
            height=480,
        ),
        actions=[
            ft.TextButton(BTN_CONFIRM, on_click=lambda _: page.close(dialog)),
        ],
    )
    page.open(dialog)


# ==================== 选项（种子）对话框 ====================

def show_options_dialog(
    page: ft.Page,
    seed_enabled: bool,
    seed_value: int,
    auto_check_update: bool,
    download_path: str,
    debug_log_enabled: bool,
    on_save: Callable[[bool, int, bool, str, bool], None],
):
    """打开选项配置对话框，用户确认后通过 on_save 回调保存"""

    auto_check_checkbox = ft.Checkbox(
        label=UPDATE_OPTION_AUTO_CHECK,
        value=auto_check_update,
    )

    debug_log_checkbox = ft.Checkbox(
        label=OPTION_DEBUG_LOG,
        value=debug_log_enabled,
    )

    seed_checkbox = ft.Checkbox(
        label="启用固定种子 (Seed)",
        value=seed_enabled,
    )
    seed_input = ft.TextField(
        label="种子值",
        value=str(seed_value),
        width=SEED_INPUT_WIDTH,
        keyboard_type=ft.KeyboardType.NUMBER,
        text_align=ft.TextAlign.CENTER,
        disabled=not seed_enabled,
    )

    def on_checkbox_change(_e):
        seed_input.disabled = not seed_checkbox.value
        seed_input.update()

    seed_checkbox.on_change = on_checkbox_change

    # 下载路径
    download_path_text = ft.Text(
        download_path if download_path else "默认（Downloads 文件夹）",
        size=FONT_SIZE_HINT,
        color=COLOR_SUBTLE,
        italic=True,
        max_lines=2,
        overflow=ft.TextOverflow.ELLIPSIS,
    )
    folder_picker = ft.FilePicker(
        on_result=lambda e: _on_download_dir_picked(e, download_path_text),
    )
    page.overlay.append(folder_picker)

    def _on_download_dir_picked(e: ft.FilePickerResultEvent, text_widget: ft.Text):
        if e.path:
            text_widget.value = e.path
        else:
            text_widget.value = download_path if download_path else "默认（Downloads 文件夹）"
        text_widget.update()

    def on_confirm(_e):
        try:
            val = int((seed_input.value or "").strip())
            if val < 0:
                raise ValueError
        except ValueError:
            seed_input.error_text = "请输入非负整数"
            seed_input.update()
            return

        page.close(dialog)
        download_value = download_path_text.value or ""
        on_save(
            bool(seed_checkbox.value), val, bool(auto_check_checkbox.value),
            download_value if download_value != "默认（Downloads 文件夹）" else "",
            bool(debug_log_checkbox.value),
        )

    def on_cancel(_e):
        page.close(dialog)

    dialog = ft.AlertDialog(
        title=ft.Text("选项"),
        content=ft.Column(
            [
                auto_check_checkbox,
                debug_log_checkbox,
                ft.Divider(height=1, color=COLOR_HINT),
                ft.Text("后台下载路径：", weight=ft.FontWeight.BOLD),
                ft.Row([
                    ft.Container(
                        download_path_text,
                        expand=True,
                    ),
                    ft.ElevatedButton(
                        "更改...",
                        on_click=lambda _: folder_picker.get_directory_path(
                            dialog_title="选择下载目录",
                        ),
                        height=32,
                    ),
                ]),
                ft.Divider(height=1, color=COLOR_HINT),
                seed_checkbox,
                ft.Row([ft.Text("种子值："), seed_input]),
                ft.Text(
                    HINT_SEED,
                    size=FONT_SIZE_HINT,
                    color=COLOR_SUBTLE,
                    italic=True,
                ),
            ],
            tight=True,
            spacing=8,
        ),
        actions=[
            ft.TextButton(BTN_CANCEL, on_click=on_cancel),
            ft.TextButton(BTN_CONFIRM, on_click=on_confirm),
        ],
    )
    page.open(dialog)


# ==================== 确认对话框 ====================

def show_confirm_dialog(
    page: ft.Page,
    title: str,
    content: str,
    confirm_label: str,
    on_confirm: Callable[[], None],
    on_cancel: Callable[[], None] | None = None,
):
    """通用确认对话框"""
    def _confirm(_e):
        page.close(dialog)
        on_confirm()

    def _cancel(_e):
        page.close(dialog)
        if on_cancel:
            on_cancel()

    dialog = ft.AlertDialog(
        title=ft.Text(title),
        content=ft.Text(content),
        actions=[
            ft.TextButton(BTN_CANCEL, on_click=_cancel),
            ft.TextButton(confirm_label, on_click=_confirm),
        ],
    )
    page.open(dialog)


def show_clear_records_confirm(page: ft.Page, on_confirm: Callable[[], None]):
    """清空记录确认对话框"""
    show_confirm_dialog(
        page=page,
        title="确认清空",
        content="确定要清空所有选择记录吗？\n此操作不可撤销，所有人员的选中状态将被重置。",
        confirm_label="确定清空",
        on_confirm=on_confirm,
    )


def show_mopping_redo_confirm(page: ft.Page, on_confirm: Callable[[], None]):
    """拖地模式重新抽选确认对话框"""
    show_confirm_dialog(
        page=page,
        title="今日已抽选",
        content=(
            "今天已经进行过一次拖地模式抽选。\n"
            "若确认重新抽选，将清除最近3条拖地记录并重新随机选择3人。\n\n"
            "确定要继续吗？"
        ),
        confirm_label="确认重新抽选",
        on_confirm=on_confirm,
    )
