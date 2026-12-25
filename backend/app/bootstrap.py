from __future__ import annotations

import logging
import os
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import Settings
from .models import User
from .security import hash_access_code, new_access_code

logger = logging.getLogger("autotomato.bootstrap")

INITIAL_CODE_FILENAME = "initial-access-code.txt"


def initial_code_path(settings: Settings) -> Path:
    return settings.data_dir / INITIAL_CODE_FILENAME


def bootstrap_admin(db: Session, settings: Settings) -> Path | None:
    """无管理员时创建唯一管理员并输出一次性随机授权码；已有用户则不做任何事。"""
    count = db.scalar(select(func.count()).select_from(User)) or 0
    if count > 0:
        return None
    code = new_access_code()
    db.add(User(access_code_hash=hash_access_code(code), must_change_code=True))
    db.commit()
    path = initial_code_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(code + "\n", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    logger.warning(
        "已创建管理员并生成初始授权码：%s （仅首次显示，请登录后立即修改；同时保存在 %s）",
        code,
        path,
    )
    return path
