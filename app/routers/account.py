"""额度查询与激活码兑换接口。

- ``GET /usage``：返回当前 IP 的免费额度、Pro 状态、方案限制与升级信息。
- ``POST /activate``：校验并兑换激活码，成功后把 Pro 绑定到当前 IP。
  激活码由站长通过本地脚本 ``scripts/generate_codes.py`` 生成，不提供公开的生成接口。
"""
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from ..activation import ActivationError, build_usage_payload, redeem_code
from ..ratelimit import activation_rate_limit, client_ip

router = APIRouter(tags=["Pro 与额度"])


class ActivateRequest(BaseModel):
    code: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="激活码，例如 ABCD-EFGH-JKLM（不区分大小写，可省略连字符）",
    )


@router.get(
    "/usage",
    summary="查询当前 IP 的免费额度与 Pro 状态",
    description=(
        "返回当前 IP 今天已用 / 剩余免费额度、是否为 Pro、批量与像素上限，"
        "以及升级 Pro 所需的价格与 PayPal 链接。"
    ),
)
def get_usage(request: Request):
    return build_usage_payload(client_ip(request))


@router.post(
    "/activate",
    summary="使用激活码解锁 Pro",
    description=(
        "激活码一码一用，首次兑换后绑定到当前 IP；已解锁的 IP 再次提交会幂等返回成功。"
        "月付码解锁后有效期为配置的天数，终身码永久有效。"
    ),
    dependencies=[Depends(activation_rate_limit)],
    responses={
        200: {"description": "解锁成功，返回最新额度与方案信息"},
        400: {"description": "激活码格式错误 / 无效 / 已过期 / 已失效"},
        409: {"description": "激活码已被其他 IP 使用"},
        429: {"description": "激活尝试过于频繁"},
        503: {"description": "激活服务暂时不可用"},
    },
)
def activate(payload: ActivateRequest, request: Request):
    ip = client_ip(request)
    try:
        _activation, already_active = redeem_code(payload.code, ip)
    except ActivationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

    return {
        "ok": True,
        "already_active": already_active,
        "message": "当前 IP 已解锁 Pro" if already_active else "Pro 已解锁",
        "usage": build_usage_payload(ip),
    }
