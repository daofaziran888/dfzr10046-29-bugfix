"""业务路由汇总：专用链路路由在前，通用资源路由兜底。"""
from __future__ import annotations

from app.routers import quality_gate, resource

ROUTERS = [quality_gate, resource]
