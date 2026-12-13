import os
import stat
from contextlib import suppress
from uuid import uuid4


def write_bytes(path: str, content: bytes) -> None:
    # If path already contains content, don't write
    if _file_contains(path, content):
        return

    # Otherwise, write & replace
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = _temp_path(path)
    try:
        with open(tmp, "xb") as handle:
            handle.write(content)
        os.replace(tmp, path)
    except BaseException:
        with suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def write_link(path: str, target: str) -> None:
    if os.path.islink(path) and os.readlink(path) == target:
        return

    tmp = _temp_path(path)
    os.symlink(target, tmp)
    os.replace(tmp, path)


def _file_contains(path: str, content: bytes) -> bool:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False

    # A symlink should be replaced
    if not stat.S_ISREG(info.st_mode) or info.st_size != len(content):
        return False

    with open(path, "rb") as handle:
        return handle.read() == content


def _temp_path(path: str) -> str:
    return os.path.join(os.path.dirname(path), f".tmp-{uuid4().hex}")
