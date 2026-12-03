"""单专家模式后端守卫。

本部署定位为「固定一个 3D 生成工作台专家」：所有用户只能与该专家对话
（可新开会话），不允许新建、安装或删除专家。开关由环境变量
``MESHPOP_SINGLE_EXPERT_LOCK`` 控制（默认开启；置 0/false 关闭以恢复上游多专家行为）。

管理员默认保留维护后门（``MESHPOP_LOCKDOWN_ADMIN_BYPASS=1`` 时仅对管理员放行），
但删除固定专家仍受保护，避免误删导致整个工作台不可用。
"""

from __future__ import annotations

import os
from typing import Any

from octop.infra.errors import ErrorCode, OctopError

LOCK_ENV = "MESHPOP_SINGLE_EXPERT_LOCK"
BYPASS_ENV = "MESHPOP_LOCKDOWN_ADMIN_BYPASS"

# 受保护的固定专家 id；该专家在锁定模式下不允许被删除。
FIXED_EXPERT_ID = "ZYVMVW"


def lock_enabled() -> bool:
    return os.environ.get(LOCK_ENV, "1").strip().lower() not in {"0", "false", "no", "off"}


def _admin_bypass_enabled(user: Any) -> bool:
    return (
        os.environ.get(BYPASS_ENV, "0").strip().lower() in {"1", "true", "yes", "on"}
        and bool(getattr(user, "is_admin", False))
    )


def assert_can_create_expert(user: Any) -> None:
    """锁定模式下禁止新建/安装专家（管理员后门需显式开启）。"""
    if lock_enabled() and not _admin_bypass_enabled(user):
        raise OctopError(
            ErrorCode.FORBIDDEN,
            "单专家模式：本系统只允许使用固定的 3D 生成工作台，不能新建或安装其他专家。",
        )


def assert_can_delete_expert(user: Any, agent_id: str) -> None:
    """锁定模式下禁止删除专家；固定专家即使在后门模式下也受保护。"""
    if not lock_enabled():
        return
    if agent_id == FIXED_EXPERT_ID:
        raise OctopError(
            ErrorCode.FORBIDDEN,
            "固定的 3D 生成工作台专家受保护，不允许删除。",
        )
    if not _admin_bypass_enabled(user):
        raise OctopError(
            ErrorCode.FORBIDDEN,
            "单专家模式：不允许删除专家。",
        )
