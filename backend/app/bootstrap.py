from __future__ import annotations

import logging
import os
import secrets
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import Settings
from .models import User
from .security import hash_access_code, new_access_code

logger = logging.getLogger("autotomato.bootstrap")

INITIAL_CODE_FILENAME = "initial-access-code.txt"


def initial_code_path(settings: Settings) -> Path:
    return settings.data_dir / INITIAL_CODE_FILENAME


def _fsync_directory(directory: Path) -> None:
    """尽力把目录项（rename 结果）刷盘；Windows 等无 O_DIRECTORY 的平台跳过。"""
    if not hasattr(os, "O_DIRECTORY"):
        return
    try:
        dir_fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        os.close(dir_fd)


def _atomic_write_private_file(path: Path, text: str) -> None:
    """同目录临时文件（0600）+ fsync + 原子替换；失败时保留旧文件并清理临时文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.{secrets.token_hex(8)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    fd = os.open(tmp_path, flags, 0o600)
    try:
        data = text.encode("utf-8")
        with os.fdopen(fd, "wb") as handle:
            fd = -1  # 文件描述符已交给 handle，由其负责关闭。
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        # 目标要么是完整的新文件，要么保持原样；不会出现半写入的授权码。
        os.replace(tmp_path, path)
    except BaseException:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    _fsync_directory(path.parent)


def _write_initial_code(settings: Settings, code: str) -> Path:
    path = initial_code_path(settings)
    _atomic_write_private_file(path, code + "\n")
    return path


def bootstrap_admin(db: Session, settings: Settings) -> Path | None:
    """无管理员时创建唯一管理员并输出一次性随机授权码；已有用户则不做任何事。

    写入顺序保证任一步失败/崩溃后仍可恢复登录（L-01）：

    - 首次初始化：先把授权码以 0600 原子写入（同目录临时文件 + fsync + os.replace），
      落盘成功后才提交管理员。文件写不进去会直接抛错，不会留下“已有用户但授权码丢失”
      的永久锁死状态；若写完文件、提交前崩溃，下次启动仍找不到用户，会重新生成并原子
      覆盖旧文件。
    - 损坏状态恢复：唯一管理员仍处于强制修改初始码状态、但授权码文件缺失（旧版本可能
      留下的状态）时，先把新哈希提交进数据库，再原子写文件；若写文件失败或中途崩溃，
      下次启动仍会进入本分支重试，不会再次永久锁死。
    """
    admin = db.scalar(select(User).order_by(User.id.asc()).limit(1))
    if admin is None:
        code = new_access_code()
        path = _write_initial_code(settings, code)
        try:
            db.add(User(access_code_hash=hash_access_code(code), must_change_code=True))
            db.commit()
        except BaseException:
            db.rollback()
            raise
        logger.warning(
            "已创建管理员并生成初始授权码：%s （仅首次显示，请登录后立即修改；同时保存在 %s）",
            code,
            path,
        )
        return path
    path = initial_code_path(settings)
    if admin.must_change_code and not path.is_file():
        code = new_access_code()
        admin.access_code_hash = hash_access_code(code)
        try:
            db.commit()
        except BaseException:
            db.rollback()
            raise
        try:
            _write_initial_code(settings, code)
        except OSError:
            # 数据库已是新哈希而文件未写出：下次启动仍满足“文件缺失”条件，会再次恢复。
            logger.exception("初始授权码文件写入失败，将在下次启动时重试恢复。")
            raise
        logger.warning(
            "管理员尚未修改初始授权码但授权码文件缺失，已重新生成初始授权码：%s"
            " （请登录后立即修改；同时保存在 %s）",
            code,
            path,
        )
        return path
    return None
