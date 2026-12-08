"""发布推理(/deploy)— Recipe 目录独立页。

从「推理服务列表」的「发布推理」进入:GPU 概览(prober 实时)+ 模型 recipe
目录(按真实空闲显存过滤,三档徽标)+ 选中模型的变体/TP/命令预览,一键跳到
与本地模板同一条提交路径的启动页(/quickstart/recipe/{slug})。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from src.console import recipe_source
from src.console.models import User
from src.webui.deps import get_current_user
from src.webui.templating import templates

router = APIRouter(tags=["deploy"])


@router.get("/deploy")
async def deploy(request: Request, user: User = Depends(get_current_user)):
    return templates.TemplateResponse(
        request, "pages/deploy.html",
        {"user": user, "view": recipe_source.deploy_view()},
    )
