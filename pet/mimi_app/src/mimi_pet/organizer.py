"""本地文件整理。只检查名称与元数据，预览不建目录，移动永不覆盖。"""

from __future__ import annotations

import ctypes
import errno
import os
import stat
import sys
from contextlib import ExitStack
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
from itertools import islice
from pathlib import Path

from .expansion_store import JsonStore, user_data_root

BATCH_LIMIT = 150
SCAN_LIMIT = 4000
_CATEGORIES = {
    "图片": "jpg jpeg png gif webp svg bmp heic heif tif tiff avif raw dng",
    "文档": "pdf txt md doc docx odt rtf pages wps",
    "表格": "xls xlsx csv tsv ods numbers et",
    "演示文稿": "ppt pptx key odp dps",
    "音频": "mp3 wav aac flac m4a ogg opus aiff wma",
    "视频": "mp4 mov mkv webm avi wmv m4v flv mpg mpeg",
    "压缩包": "zip rar 7z tar gz tgz bz2 xz zst",
    "电子书": "epub mobi azw3",
    "设计稿": "psd ai sketch fig xd",
}
_BY_SUFFIX = {"." + ext: group for group, exts in _CATEGORIES.items() for ext in exts.split()}
_PACKAGES = {".app", ".bundle", ".framework", ".pkg", ".plugin", ".photoslibrary",
             ".xcodeproj", ".rtfd", ".pages", ".numbers", ".key", ".playground"}
_PROTECTED_FLAGS = sum(getattr(stat, name, 0) for name in (
    "UF_HIDDEN", "SF_RESTRICTED", "SF_DATALESS", "SF_IMMUTABLE", "UF_IMMUTABLE",
))


@dataclass(frozen=True)
class Item:
    name: str
    # 设备、文件编号、字节数、内容修改与元数据变更时间（纳秒）。
    stamp: tuple[int, ...]

    @property
    def category(self) -> str:
        return _BY_SUFFIX[Path(self.name).suffix.lower()]


@dataclass(frozen=True)
class Batch:
    root: Path
    identity: tuple[int, int]
    items: tuple[Item, ...]


@dataclass(frozen=True)
class Preview:
    batch: Batch
    skipped: int
    limited: bool
    problems: tuple[str, ...]


@dataclass(frozen=True)
class Result:
    moved: tuple[Item, ...]
    problems: tuple[str, ...]


def _eligible(name: str) -> bool:
    # 只匹配独立的普通文件名。记录也要重新校验，不能提供任意目标路径。
    return (name.isprintable() and not name.startswith((".", "~$"))
            and not any(ch in name for ch in "/\\:")
            and Path(name).suffix.lower() in _BY_SUFFIX)


@lru_cache(maxsize=1)
def _libc():
    return ctypes.CDLL(None, use_errno=True)


def _protected(path: Path, info: os.stat_result) -> bool:
    # Windows 隐藏、系统、重解析点、脱机文件。macOS 还需识别 Finder 替身和不可见标志。
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x1406:
        return True
    if getattr(info, "st_flags", 0) & _PROTECTED_FLAGS:
        return True
    if sys.platform == "darwin":
        data = ctypes.create_string_buffer(32)
        # XATTR_NOFOLLOW，仅读取 32 字节的 FinderInfo 元数据。
        size = _libc().getxattr(os.fsencode(path), b"com.apple.FinderInfo", data, 32, 0, 1)
        if size < 0:
            return ctypes.get_errno() not in (errno.ENOATTR, errno.ENOTSUP)
        # Finder 也可以把没有标准扩展名的目录标为软件包（kHasBundle）。
        return bool(data.raw[8] & (0xE0 if stat.S_ISDIR(info.st_mode) else 0xC0))
    return False


def _directory(path: Path) -> tuple[int, int]:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or _protected(path, info):
        raise ValueError("文件夹不可用或为隐藏项、链接")
    return info.st_dev, info.st_ino


def _local(path: Path) -> Path:
    if (not path.is_absolute() or ".." in path.parts or not path.name
            or path.anchor.startswith(("//", "\\\\"))):
        raise ValueError("请选择本机的文件夹或文件")
    # macOS 的系统临时目录有固定别名。其余目录逐层检查，不跟随用户链接。
    if sys.platform == "darwin" and path.parts[1] in ("tmp", "var"):
        path = Path("/private", *path.parts[1:])
    return path


def _root_id(root: Path) -> tuple[int, int]:
    if _local(root) != root:
        raise ValueError("目录路径已变化")
    system_dirs = {"windows", "program files", "program files (x86)", "programdata"} if os.name == "nt" else {
        "system", "library", "applications", "usr", "etc", "boot", "bin", "sbin", "proc", "dev", "sys",
    }
    if root.is_relative_to(user_data_root()) or root.parts[1].casefold() in system_dirs:
        raise ValueError("请勿整理应用或系统目录")
    for part in root.parts[1:]:
        if part.startswith(".") or Path(part).suffix.lower() in _PACKAGES:
            raise ValueError("请勿整理隐藏目录或软件包")
    # Path.parents only supports slicing from Python 3.10.
    for parent in reversed(tuple(root.parents)[:-1]):
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("请直接选择原目录，不能通过链接进入")
    return _directory(root)


def _item(path: Path, device: int) -> Item:
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_dev != device
            or _protected(path, info)):
        raise ValueError("不是同卷普通文件，或为隐藏项、链接")
    return Item(path.name, (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))


def error_message(error: Exception) -> str:
    if isinstance(error, FileExistsError):
        return "已有同名项"
    if isinstance(error, FileNotFoundError):
        return "文件或目录已不存在"
    if isinstance(error, PermissionError):
        return "没有访问权限或文件正在使用"
    if isinstance(error, OSError):
        return f"系统拒绝操作（{error.errno}）"
    return str(error)


def _category_dir(batch: Batch, item: Item, *, create: bool) -> tuple[int, int] | None:
    folder = batch.root / item.category
    try:
        identity = _directory(folder)
    except FileNotFoundError:
        if not create:
            return None
        folder.mkdir()
        identity = _directory(folder)
    if identity[0] != batch.identity[0]:
        raise ValueError("分类目录不在同一卷")
    return identity


def preview(paths) -> Preview:
    """拖入单个目录时只看一层。拖入文件时严格限定在这份名单内。"""
    if isinstance(paths, (str, os.PathLike)):
        paths = [paths]
    paths = list(dict.fromkeys(_local(Path(p)) for p in islice(paths, SCAN_LIMIT + 1)))
    if not paths or len({p.parent for p in paths}) != 1:
        raise ValueError("一次请选择一个文件夹，或同一文件夹内的文件")
    scan = False
    if len(paths) == 1:
        info = paths[0].lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("请直接选择原文件或目录，不能通过链接进入")
        scan = stat.S_ISDIR(info.st_mode)
    root = paths[0] if scan else paths[0].parent
    batch = Batch(root, _root_id(root), ())
    items, problems = [], []
    skipped, limited = 0, False
    with ExitStack() as stack:
        names = stack.enter_context(os.scandir(root)) if scan else paths
        for index, entry in enumerate(names):
            if index >= SCAN_LIMIT or len(items) + len(problems) >= BATCH_LIMIT:
                limited = True
                break
            name = entry.name
            if not _eligible(name):
                skipped += 1
                continue
            try:
                item = _item(root / name, batch.identity[0])
            except ValueError:
                skipped += 1
                continue
            except OSError as exc:
                problems.append(f"{name}：{error_message(exc)}")
                continue
            try:
                if _category_dir(batch, item, create=False):
                    try:
                        (root / item.category / name).lstat()
                    except FileNotFoundError:
                        pass
                    else:
                        raise FileExistsError()
                items.append(item)
            except (ValueError, OSError) as exc:
                problems.append(f"{name}：{error_message(exc)}")
    items.sort(key=lambda item: (item.category, item.name.casefold()))
    return Preview(replace(batch, items=tuple(items)), skipped, limited, tuple(problems))


def _move(batch: Batch, item: Item, *, undo: bool) -> Item:
    """使用系统的排他性重命名。不能保证不覆盖时直接报错，不做复制或删除。"""
    root = batch.root
    folder = root / item.category
    src, dst = (folder, root) if undo else (root, folder)
    if _root_id(root) != batch.identity:
        raise ValueError("来源目录已变化")
    if not undo and _item(root / item.name, batch.identity[0]) != item:
        raise ValueError("预览后文件已变化")
    folder_id = _category_dir(batch, item, create=not undo)
    if folder_id is None:
        raise FileNotFoundError()
    with ExitStack() as stack:
        if os.name != "nt":
            # 将操作绑定到已校验的目录，避免分类目录被换成指向别处的链接。
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            base = os.open(root, flags)
            stack.callback(os.close, base)
            sub = os.open(item.category, flags, dir_fd=base)
            stack.callback(os.close, sub)
            for fd, identity in ((base, batch.identity), (sub, folder_id)):
                opened = os.fstat(fd)
                if (opened.st_dev, opened.st_ino) != identity:
                    raise ValueError("文件夹已变化")
        if _item(src / item.name, batch.identity[0]) != item:
            raise ValueError("文件已修改或被替换")
        if os.name == "nt":
            # Windows 的 os.rename 在目标存在时总是失败。
            os.rename(src / item.name, dst / item.name)
        else:
            a, b = (sub, base) if undo else (base, sub)
            name = os.fsencode(item.name)
            if sys.platform == "darwin":
                result = _libc().renameatx_np(a, name, b, name, 4)  # RENAME_EXCL
            elif sys.platform.startswith("linux") and hasattr(_libc(), "renameat2"):
                result = _libc().renameat2(a, name, b, name, 1)  # RENAME_NOREPLACE
            else:
                raise ValueError("此系统不支持安全移动")
            if result:
                code = ctypes.get_errno()
                raise OSError(code, os.strerror(code))
    after = _item(dst / item.name, batch.identity[0])
    if after.stamp[:-1] != item.stamp[:-1]:
        raise ValueError("移动时文件发生变化，请检查两个位置")
    return after


def _encode(batch: Batch | None) -> dict | None:
    return {**asdict(batch), "root": str(batch.root)} if batch else None


def _decode(data: dict) -> Batch:
    try:
        root, identity = Path(data["root"]), tuple(data["identity"])
        items = tuple(Item(entry["name"], tuple(entry["stamp"])) for entry in data["items"])
        if (not root.is_absolute() or len(identity) != 2 or not 0 < len(items) <= BATCH_LIMIT
                or any(not _eligible(item.name) or len(item.stamp) != 5 for item in items)):
            raise ValueError
        return Batch(root, identity, items)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ValueError("撤销记录格式异常，操作已停止") from exc


class Organizer:
    """记录只保存上一次成功的批次。先持久化移动计划，再落盘实际结果。"""

    def __init__(self):
        self.store = JsonStore(user_data_root() / "organizer.json", schema_version=1)

    def last(self) -> Batch | None:
        if self.store.path.is_symlink() or self.store.path.parent.is_symlink():
            raise ValueError("记录位置是链接，暂时无法安全读写")
        data = self.store.load()
        if self.store.error:
            raise ValueError(self.store.error)
        if data.get("pending"):
            # 中途退出或最终写盘失败时，按原身份、大小、mtime 恢复已移动的项目。
            plan = _decode(data["pending"])
            recovered = []
            if _root_id(plan.root) != plan.identity:
                raise ValueError("上次整理目录已变化，请检查文件位置")
            for item in plan.items:
                try:
                    if _category_dir(plan, item, create=False):
                        now = _item(plan.root / item.category / item.name, plan.identity[0])
                        if now.stamp[:-1] == item.stamp[:-1]:
                            recovered.append(now)
                except (FileNotFoundError, ValueError):
                    continue
            if recovered:
                return replace(plan, items=tuple(recovered))
        return _decode(data["last"]) if data.get("last") else None

    def organize(self, batch: Batch) -> Result:
        return self._apply(batch, undo=False)

    def undo(self, batch: Batch) -> Result:
        return self._apply(batch, undo=True)

    def _apply(self, batch: Batch, *, undo: bool) -> Result:
        if (not batch.items or len(batch.items) > BATCH_LIMIT
                or any(not _eligible(item.name) for item in batch.items)):
            raise ValueError("请重新预览并选择文件")
        previous = self.last()
        if undo and previous != batch:
            raise ValueError("撤销记录已变化，请重新查看")
        if not self.store.save({"last": _encode(previous), "pending": None if undo else _encode(batch)}):
            raise ValueError("无法保存撤销记录，未移动文件")
        moved, remaining, problems = [], [], []
        for item in batch.items:
            try:
                moved.append(_move(batch, item, undo=undo))
            except (OSError, ValueError) as exc:
                problems.append(f"{item.name}：{error_message(exc)}")
                remaining.append(item)
        saved = remaining if undo else moved
        last = replace(batch, items=tuple(saved)) if saved else (None if undo else previous)
        if not self.store.save({"last": _encode(last)}):
            problems.append("未能更新撤销记录，请检查文件位置后重试")
        return Result(tuple(moved), tuple(problems))
