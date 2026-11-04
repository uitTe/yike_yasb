"""桌面整理使用的固定文件类型分类。"""

from pathlib import PureWindowsPath

from win32com.shell import shellcon

from core.desktop.models import BoxCategory, ShellDesktopItem

APP_EXTENSIONS = frozenset({
    ".exe", ".com", ".bat", ".cmd", ".msi", ".msp", ".ps1", ".vbs", ".js", ".lnk", ".url", ".appref-ms",
})
DOCUMENT_EXTENSIONS = frozenset({
    ".pdf", ".doc", ".docx", ".odt", ".rtf", ".txt", ".md", ".xls", ".xlsx", ".ods", ".csv",
    ".ppt", ".pptx", ".odp", ".epub",
})
MEDIA_EXTENSIONS = frozenset({
    ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".svg", ".ico", ".tif", ".tiff", ".avif", ".heic",
    ".mp3", ".wav", ".flac", ".aac", ".m4a", ".ogg", ".opus", ".wma",
    ".mp4", ".m4v", ".mov", ".avi", ".mkv", ".wmv", ".webm",
})
RECYCLE_BIN = "::{645ff040-5081-101b-9f08-00aa002f954e}"


def category_for(item: ShellDesktopItem) -> BoxCategory:
    return category_for_attributes(item.parsing_name, item.attributes)


def category_for_attributes(parsing_name: str, attributes: int) -> BoxCategory:
    if parsing_name.casefold() == RECYCLE_BIN:
        return BoxCategory.APPS
    if attributes & shellcon.SFGAO_LINK:
        return BoxCategory.APPS
    if not attributes & shellcon.SFGAO_FILESYSTEM:
        return BoxCategory.OTHER
    if attributes & shellcon.SFGAO_FOLDER:
        return BoxCategory.FOLDERS
    extension = PureWindowsPath(parsing_name).suffix.casefold()
    if extension in APP_EXTENSIONS:
        return BoxCategory.APPS
    if extension in DOCUMENT_EXTENSIONS:
        return BoxCategory.DOCUMENTS
    if extension in MEDIA_EXTENSIONS:
        return BoxCategory.MEDIA
    return BoxCategory.OTHER
