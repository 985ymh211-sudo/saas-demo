# 图片压缩工具 · 项目打包说明（供 AI 优化参考）

> **⚠️ 历史文档**：本文记录的是优化前的项目快照（遗留 SaaS 代码、已知问题等均已在后续提交中处理）。
> 当前的项目说明、API、配置与测试请以 [README.md](README.md) 为准。

> 这是一份**自包含**的项目说明，包含产品定位、技术栈、目录结构、完整源码、现状说明与待优化点。请基于这份文档，直接给出针对本项目的优化建议或改进代码。

---

## 一、项目概述

- **产品定位**：一个「图片压缩 + 格式转换」的在线工具（对标 TinyPNG / Squoosh）。
- **当前阶段**：MVP，游客打开网页即可使用（**无需注册登录**）。
- **核心能力**：图片压缩（有损 JPEG/WebP、无损 PNG）、格式转换（JPG/PNG/WebP 互转）、等比缩放、批量处理。
- **技术栈**：Python 3.13 + FastAPI + SQLAlchemy 2.0（SQLite）+ Pillow；前端为**单文件 HTML**（原生 JS + daisyUI/Tailwind 浏览器 CDN）。
- **重要背景**：本项目之前是一个「多租户 SaaS 订阅制演示」（含登录、RBAC、订阅、支付、配额），现已**转向纯图片工具**，前端已简化为工具页。那些 SaaS 相关代码（登录/订阅/支付等）**仍保留在后端**，但当前前端不再使用，属于「可清理 / 未来复用」的遗留代码。

## 二、技术栈

| 层 | 技术 |
|---|---|
| 后端框架 | FastAPI + uvicorn |
| 数据库 | SQLite（SQLAlchemy 2.0 ORM） |
| 图片处理 | Pillow |
| 前端 | 单文件 `static/index.html`（原生 JS + daisyUI 5 + Tailwind 浏览器 CDN） |
| 部署 | `server.py`（读 PORT 环境变量，供云端 PaaS 用） |

## 三、目录结构（含状态标注）

```
saas-demo/
├── requirements.txt        # 依赖清单
├── server.py               # 部署入口（读 PORT 启动）
├── start.bat               # 本地一键启动
├── app/
│   ├── main.py             # 应用入口（注册所有路由 + 挂载静态页）
│   ├── config.py           # 配置（读环境变量/.env）
│   ├── database.py         # 数据库引擎/会话
│   ├── models.py           # 数据模型（⚠️大部分是遗留 SaaS 的表）
│   ├── image_processor.py  # ★当前产品核心：图片压缩/转换引擎
│   ├── security.py         # ⚠️遗留：密码哈希 + JWT
│   ├── deps.py             # ⚠️遗留：认证/权限依赖注入
│   ├── mail.py             # ⚠️遗留：邮件发送
│   ├── seed.py             # ⚠️遗留：种子数据（角色/权限/套餐）
│   └── routers/
│       ├── images.py       # ★当前产品核心：图片处理接口
│       ├── auth.py         # ⚠️遗留：注册/登录/验证码
│       ├── tenants.py      # ⚠️遗留：租户
│       ├── subscriptions.py# ⚠️遗留：订阅/支付/webhook
│       └── billing.py      # ⚠️遗留：配额
└── static/
    └── index.html          # ★当前产品前端：图片压缩工具页
```

标注说明：★ = 当前产品在用；⚠️ = 遗留（前端已不用，但后端 main.py 仍注册着）。

---

## 四、当前产品核心代码

### 4.1 图片处理引擎 `app/image_processor.py`

```python
"""图片处理核心：压缩 + 格式转换 + 缩放。"""
from io import BytesIO
from PIL import Image

SUPPORTED_FORMATS = {"JPEG", "PNG", "WEBP"}


def process_image(
    data: bytes,
    target_format: str = "WEBP",
    quality: int = 80,
    max_width: int | None = None,
) -> bytes:
    fmt = target_format.upper()
    if fmt not in SUPPORTED_FORMATS:
        raise ValueError(f"不支持的目标格式: {target_format}")

    img = Image.open(BytesIO(data))
    # 统一转 RGB，避免 PNG 带透明通道转 JPEG 时报错
    if fmt in ("JPEG", "WEBP"):
        img = img.convert("RGB")

    # 可选等比缩放
    if max_width and img.width > max_width:
        ratio = max_width / img.width
        new_size = (max_width, int(img.height * ratio))
        img = img.resize(new_size, Image.LANCZOS)

    out = BytesIO()
    if fmt == "JPEG":
        img.save(out, format="JPEG", quality=quality, optimize=True)
    elif fmt == "PNG":
        img.save(out, format="PNG", optimize=True)
    elif fmt == "WEBP":
        img.save(out, format="WEBP", quality=quality)
    return out.getvalue()
```

### 4.2 图片处理接口 `app/routers/images.py`

```python
"""图片处理接口：上传 → 压缩/转换 → 下载。游客可直接使用。"""
from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status
from fastapi.responses import Response

from ..image_processor import SUPPORTED_FORMATS, process_image

router = APIRouter(prefix="/images", tags=["图片处理"])
MIME = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}


@router.post("/process")
async def process(
    file: UploadFile = File(...),
    target_format: str = Form("WEBP"),
    quality: int = Form(80),
):
    fmt = target_format.upper()
    if fmt not in SUPPORTED_FORMATS:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"不支持的目标格式: {target_format}")
    quality = max(1, min(100, quality))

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
```

### 4.3 前端 `static/index.html`（工具页，完整）

```html
<!DOCTYPE html>
<html lang="zh-CN" data-theme="light">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>图片压缩工具</title>
<link href="https://unpkg.com/daisyui@5/daisyui.css" rel="stylesheet" type="text/css" />
<script src="https://unpkg.com/@tailwindcss/browser@4/dist/index.global.js"></script>
<script defer src="https://cdnjs.cloudflare.com/ajax/libs/alpinejs/3.14.9/cdn.min.js"></script>
<style>
  [x-cloak] { display: none !important; }
  .hint { font-size: 13px; color: #6b7280; }
  #dropZone.dragover { border-color: #7c3aed; background: #f5f3ff; }
</style>
</head>
<body class="bg-base-200 text-base-content min-h-screen">
<header class="navbar bg-base-100 border-b border-base-300 px-6">
  <div class="flex-1"><span class="text-lg font-semibold text-primary">图片压缩工具</span></div>
</header>
<main class="max-w-3xl mx-auto p-4 flex flex-col gap-4">
  <section class="card bg-base-100 border border-base-300 shadow-sm">
    <h2 class="card-title mb-1">压缩 / 转换图片</h2>
    <p class="hint mb-4">拖拽图片到这里，或点击选择。支持 JPG / PNG / WebP，可多张批量处理。</p>
    <div id="dropZone" class="border-2 border-dashed border-base-300 rounded-box p-10 text-center cursor-pointer hover:border-primary transition">
      <p id="dropHint" class="text-base-content/60">拖拽图片到这里，或 <span class="text-primary font-medium">点击选择</span></p>
      <input type="file" id="fileInput" accept="image/*" multiple class="hidden">
    </div>
    <div class="flex gap-4 items-center flex-wrap mt-5">
      <select id="imgFormat" class="select select-bordered">
        <option value="WEBP">WebP（推荐）</option>
        <option value="JPEG">JPEG</option>
        <option value="PNG">PNG（无损）</option>
      </select>
      <div class="flex items-center gap-2">
        <span class="text-sm">质量</span>
        <input type="range" id="imgQuality" min="1" max="100" value="80" class="range range-primary w-40">
        <span class="text-sm font-medium" id="qualityLabel">80</span>
      </div>
      <button class="btn btn-primary" onclick="processAll()">开始处理</button>
    </div>
    <div id="resultList" class="mt-4 flex flex-col gap-2"></div>
  </section>
</main>
<script>
  let selectedFiles = [];
  const dropZone = document.getElementById('dropZone');
  const fileInput = document.getElementById('fileInput');

  dropZone.addEventListener('click', () => fileInput.click());
  dropZone.addEventListener('dragover', (e) => { e.preventDefault(); dropZone.classList.add('dragover'); });
  dropZone.addEventListener('dragleave', () => dropZone.classList.remove('dragover'));
  dropZone.addEventListener('drop', (e) => { e.preventDefault(); dropZone.classList.remove('dragover'); addFiles(e.dataTransfer.files); });
  fileInput.addEventListener('change', () => addFiles(fileInput.files));
  document.getElementById('imgQuality').addEventListener('input', (e) => {
    document.getElementById('qualityLabel').textContent = e.target.value;
  });

  function addFiles(fileList) {
    for (const f of fileList) {
      if (f.type && f.type.startsWith('image/')) selectedFiles.push(f);
    }
    document.getElementById('dropHint').innerHTML = selectedFiles.length
      ? '已选 <b>' + selectedFiles.length + '</b> 张图片，继续拖拽或点击可添加'
      : '拖拽图片到这里，或 <span class="text-primary font-medium">点击选择</span>';
  }

  function formatSize(bytes) {
    if (bytes < 1024) return bytes + ' B';
    if (bytes < 1048576) return (bytes / 1024).toFixed(1) + ' KB';
    return (bytes / 1048576).toFixed(2) + ' MB';
  }

  async function processAll() {
    if (!selectedFiles.length) return;
    const format = document.getElementById('imgFormat').value;
    const quality = document.getElementById('imgQuality').value;
    const list = document.getElementById('resultList');
    list.innerHTML = '';
    for (const file of selectedFiles) {
      const row = document.createElement('div');
      row.className = 'flex items-center gap-3 p-3 border border-base-300 rounded-box';
      row.innerHTML = '<div class="flex items-center gap-3">' +
        '<img src="' + URL.createObjectURL(file) + '" class="w-16 h-16 object-contain border rounded bg-white">' +
        '<span class="text-sm">' + formatSize(file.size) + '</span>' +
        '<span class="text-sm opacity-50">处理中…</span></div>';
      list.appendChild(row);
      try {
        const fd = new FormData();
        fd.append('file', file);
        fd.append('target_format', format);
        fd.append('quality', quality);
        const res = await fetch('/images/process', { method: 'POST', body: fd });
        if (!res.ok) {
          const d = await res.json().catch(() => ({}));
          throw new Error(d.detail || '处理失败');
        }
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        const pct = (blob.size / file.size * 100).toFixed(0);
        row.innerHTML = '<div class="flex items-center gap-3 flex-wrap">' +
          '<img src="' + URL.createObjectURL(file) + '" class="w-16 h-16 object-contain border rounded bg-white">' +
          '<span class="text-sm">' + formatSize(file.size) + '</span>' +
          '<span class="opacity-40">→</span>' +
          '<img src="' + url + '" class="w-16 h-16 object-contain border rounded bg-white">' +
          '<span class="text-sm">' + formatSize(blob.size) + '</span>' +
          '<span class="badge badge-success badge-sm">- ' + (100 - pct) + '%</span>' +
          '<a class="btn btn-sm btn-primary" href="' + url + '" download="' + file.name.replace(/\.[^.]+$/, '') + '.' + format.toLowerCase() + '">下载</a>' +
        '</div>';
      } catch (e) {
        row.innerHTML = '<div class="text-error text-sm">' + file.name + '：' + e.message + '</div>';
      }
    }
  }
</script>
</body>
</html>
```

---

## 五、基础设施代码

### 5.1 配置 `app/config.py`

```python
import os
from dotenv import load_dotenv
load_dotenv()


class Settings:
    # JWT（遗留，当前未用）
    JWT_SECRET: str = "saas-demo-fixed-jwt-secret-7f3e9c2b8a"
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "30"))
    # 数据库
    DATABASE_URL: str = os.getenv("DATABASE_URL", "sqlite:///./saas.db")
    # webhook 验签（遗留）
    WEBHOOK_SECRET: str = os.getenv("WEBHOOK_SECRET", "webhook-secret-for-demo")
    # PayPal（遗留）
    PAYPAL_MODE: str = os.getenv("PAYPAL_MODE", "sandbox")
    PAYPAL_CLIENT_ID: str = os.getenv("PAYPAL_CLIENT_ID", "***已省略***")
    PAYPAL_CLIENT_SECRET: str = os.getenv("PAYPAL_CLIENT_SECRET", "***已省略***")
    PAYPAL_WEBHOOK_ID: str = os.getenv("PAYPAL_WEBHOOK_ID", "")
    PUBLIC_BASE_URL: str = os.getenv("PUBLIC_BASE_URL", "http://127.0.0.1:8000")
    # 邮件（遗留）
    MAIL_MODE: str = os.getenv("MAIL_MODE", "dev")
    SMTP_HOST: str = os.getenv("SMTP_HOST", "")
    SMTP_PORT: int = int(os.getenv("SMTP_PORT", "587"))
    SMTP_USER: str = os.getenv("SMTP_USER", "")
    SMTP_PASSWORD: str = os.getenv("SMTP_PASSWORD", "")
    SMTP_FROM: str = os.getenv("SMTP_FROM", "")


settings = Settings()
```

### 5.2 数据库 `app/database.py`

```python
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, DeclarativeBase
from .config import settings

connect_args = {"check_same_thread": False} if settings.DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(settings.DATABASE_URL, connect_args=connect_args, echo=False)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
```

### 5.3 应用入口 `app/main.py`

```python
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from .routers import auth, billing, images, subscriptions, tenants
from .seed import init_db

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="SaaS 订阅制 MVP 演示", version="0.1.0", lifespan=lifespan)

app.include_router(auth.router)
app.include_router(tenants.router)
app.include_router(subscriptions.router)
app.include_router(billing.router)
app.include_router(images.router)


@app.get("/health")
def health():
    return {"status": "ok"}


app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
```

### 5.4 依赖 `requirements.txt`

```
fastapi>=0.110,<1.0
uvicorn[standard]>=0.29
sqlalchemy>=2.0,<3.0
PyJWT>=2.8
httpx>=0.27
python-dotenv>=1.0
Pillow>=10.0
python-multipart>=0.0.9
```

### 5.5 部署入口 `server.py`

```python
import os
import uvicorn

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run("app.main:app", host="0.0.0.0", port=port, log_level="info")
```

---

## 六、遗留代码说明（当前前端未使用，可清理或未来复用）

以下模块是之前「SaaS 订阅制演示」遗留的，**当前前端已不调用**，但后端 `main.py` 仍注册了路由。优化时可选择：①清理删除；②保留为未来「免费额度 + 付费订阅」复用。

| 模块 | 作用 | 备注 |
|---|---|---|
| `models.py` | 数据模型 | 含 users/tenants/roles/permissions/plans/subscriptions/orders/usages/verification_codes 9 张表，未来做账号/付费可直接复用 |
| `routers/auth.py` | 注册/登录/验证码/找回密码 | 邮箱验证码已实现（dev 模式） |
| `routers/tenants.py` | 租户增删查 | |
| `routers/subscriptions.py` | 下单/支付/webhook | 已接 PayPal 沙盒 + mock 双模式 |
| `routers/billing.py` | 配额查询/消耗 | |
| `security.py` | 密码哈希 + JWT | |
| `deps.py` | 认证/权限依赖 | |
| `mail.py` | 邮件发送 | dev 模式验证码直接返回 |
| `seed.py` | 种子数据 | 角色/权限/套餐 |

---

## 七、当前已知问题与待优化方向

### 后端（图片处理）
1. **整个文件读进内存**：`data = await file.read()` 对大图/批量有内存风险，应加**文件大小上限**（如 25MB）并流式处理。
2. **无文件类型校验**：只按扩展名/客户端声明，未做 magic byte 校验，可能被传非图片文件。
3. **透明通道丢失**：`img.convert("RGB")` 会把带透明底的 PNG 转成黑底/白底，丢失 alpha 通道。转 WebP/PNG 时应保留 RGBA。
4. **无 AVIF 支持**：AVIF 比 WebP 更小，是现代工具标配。
5. **EXIF 元数据丢失**：压缩后方向信息（旋转）丢失，可能导致竖图变横图。
6. **无防滥用**：游客无限处理，无 IP 限流/免费额度，易被刷。

### 前端
7. **无处理进度条**：批量处理是串行 `for` + `await`，大图时无进度反馈。
8. **无原图/压缩图并排对比**：Squoosh 式滑杆对比是增强说服力的关键。
9. **PNG 时质量滑块无意义**：PNG 无损，应在前端禁用/提示质量滑块。

### 架构
10. **遗留代码与新代码混杂**：`main.py` 注册了 5 个 router，实际只用到 `images`，可精简。
11. **配置里残留 PayPal/邮件等无关项**：对纯工具而言是噪音，可移出或拆分。

---

## 八、如何运行

```bash
cd saas-demo
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt   # Windows
.venv/Scripts/python -m uvicorn app.main:app --reload
# 打开 http://127.0.0.1:8000/
```

---

## 九、请优化时注意

- 请**优先针对「图片压缩工具」这个当前产品**做优化，而不是遗留的 SaaS 功能。
- 若建议清理遗留代码，请说明影响面（哪些功能会消失、未来要加回时怎么办）。
- 给出代码改动时，请保持「单文件前端 + FastAPI 后端 + SQLite」的技术栈不变。
