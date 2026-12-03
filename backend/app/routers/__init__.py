"""业务路由汇总：固定路径的业务流程路由在前，通用资源路由兜底在后。"""
from __future__ import annotations

from app.routers import resource, workflow

# 顺序有意义：/api/equipment/... 等固定路径必须早于 /api/{module}/{entry_id}。
ROUTERS = [workflow, resource]
