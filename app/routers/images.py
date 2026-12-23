"""图片处理接口：上传 → 压缩/转换 → 下载。

游客可直接使用，无需登录（账号/额度/付费后续再补）。
"""
from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status
from fastapi.responses import Response

from ..image_processor import SUPPORTED_FORMATS, process_image

router = APIRouter(prefix="/images", tags=["图片处理"])

# 输出格式对应的 MIME 类型
MIME = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}


@router.post("/process")
async def process(
    file: UploadFile = File(...),
    target_format: str = Form("WEBP"),
    quality: int = Form(80),
):
    """处理单张图片：校验参数 → 处理 → 返回结果（可下载）。"""
    fmt = target_format.upper()
    if fmt not in SUPPORTED_FORMATS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f"不支持的目标格式: {target_format}"
        )
    quality = max(1, min(100, quality))  # 限制到 1-100

    data = await file.read()
    try:
        out = process_image(data, fmt, quality)
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"图片处理失败：{e}")

    return Response(
        content=out,
        media_type=MIME[fmt],
        headers={"Content-Disposition": f'attachment; filename="processed.{fmt.lower()}"'},
    )
