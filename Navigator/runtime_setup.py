"""Assist with a separate, interactive AzurLua installer. Never edit game files."""

import hashlib
import os
import re
from pathlib import Path

import pywintypes

PACKAGE = Path(__file__).resolve().parent / "setup" / "AzurLua-Setup.exe"


def verify(file, expected):
    """Require an independently supplied release digest before opening setup."""
    expected = expected.strip().lower()
    if not re.fullmatch("[0-9a-f]{64}", expected):
        raise ValueError("请提供发布者公布的 64 位 SHA-256 校验值。")
    if (not file.is_absolute() or file.drive.startswith("\\")
            or file.suffix.lower() != ".exe" or "azurlua" not in file.stem.lower()
            or not file.is_file() or file.is_symlink()
            or file.resolve().drive.startswith("\\")):
        raise ValueError("请选择本机上的 AzurLua 原版 EXE 安装程序。")
    with file.open("rb") as stream:
        if stream.read(2) != b"MZ":
            raise ValueError("所选文件不是 Windows 安装程序。")
        stream.seek(0)
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != expected:
        raise ValueError("安装包与发布者的 SHA-256 不匹配，已取消安装。")
    return actual


def game_running():
    from win32com.client import GetObject

    try:
        service = GetObject("winmgmts:root\\cimv2")
        return bool(service.ExecQuery(
            "SELECT ProcessId FROM Win32_Process WHERE Name='AzurPromilia.exe'"
        ).Count)
    except (OSError, AttributeError, pywintypes.com_error) as error:
        raise ValueError("无法确认游戏是否已退出，请检查后重试。") from error


def select_package(parent):
    from PySide6.QtWidgets import QFileDialog, QInputDialog

    digest = PACKAGE.with_suffix(".sha256")
    if PACKAGE.exists() or digest.exists():
        return PACKAGE, digest.read_text("ascii").strip()
    selected, _ = QFileDialog.getOpenFileName(
        parent, "选择原版 AzurLua 安装程序", "", "AzurLua 安装程序 (*AzurLua*.exe)"
    )
    if not selected:
        return None
    expected, ok = QInputDialog.getText(
        parent, "校验安装包",
        "粘贴原发布者公布的 SHA-256 校验值。\n没有可信校验值时请取消，切勿用文件自算的值代替。",
    )
    return (Path(selected), expected) if ok else None


def setup_dialog(parent, *, running=False):
    from PySide6.QtWidgets import QMessageBox

    try:
        if running or game_running():
            QMessageBox.information(
                parent, "安装 AzurLua",
                "游戏正在运行，助手不会关闭游戏或修改游戏文件。\n\n"
                "若已安装，请先核对运行目录和启用状态。\n"
                "首次安装请退出游戏和启动器，再点「连接游戏」→「AzurLua 安装选项」。\n"
                "安装后重新启动游戏，进入大世界再连接。",
            )
            return
        bundled = PACKAGE.exists()
        info = QMessageBox(QMessageBox.Information, "安装 AzurLua",
                           "自动扫荡需要游戏加载 AzurLua。离线编辑路线无需安装。", parent=parent)
        info.setInformativeText(
            ("此版本附带独立安装程序，助手将先核对校验值。" if bundled else
             "此版本没有附带安装程序。可选用原发布者提供的 EXE 安装包和 SHA-256 校验值。"
             "源码压缩包和管理器目录无法代替安装包。")
            + "\n请先关闭游戏和启动器。安装完成后，正常启动游戏再连接。"
        )
        choose = info.addButton("校验安装包" if bundled else "选择本地安装包", QMessageBox.ActionRole)
        cancel = info.addButton("取消", QMessageBox.RejectRole)
        info.setDefaultButton(cancel)
        info.exec()
        if info.clickedButton() is not choose:
            return
        selected = select_package(parent)
        if not selected:
            return
        file, expected = selected
        digest = verify(file, expected)
        answer = QMessageBox.question(
            parent, "打开 AzurLua 安装向导",
            f"校验一致。确认打开此安装程序并按向导完成安装吗？\n{file}\nSHA-256\n{digest}\n\n"
            "安装程序可能使用管理员权限。请确认来源可信，游戏和启动器均已关闭。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        if game_running():
            raise ValueError("游戏已启动，未打开安装程序。")
        verify(file, digest)
        os.startfile(file, "open", cwd=str(file.parent))
    except (ValueError, OSError) as error:
        QMessageBox.warning(parent, "未启动安装程序", str(error))
