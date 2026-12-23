# 图片压缩工具

一个「图片压缩 + 格式转换 + 等比缩放」的在线工具（对标 TinyPNG / Squoosh）。
游客打开网页即可使用，无需注册登录；图片只在服务器内存中处理，不保存、不记录。

- **压缩 / 转换**：JPG、PNG、WebP、AVIF 互转，支持「保持原格式」
- **透明通道**：转 WebP / AVIF / PNG 保留透明底；转 JPG 自动合成到白色背景
- **方向与隐私**：按 EXIF Orientation 自动旋转，随后剥离全部 EXIF（含 GPS）
- **色彩保真**：保留 ICC 色彩配置，广色域照片不偏色
- **等比缩放**：可选最大宽度，只缩小不放大
- **批量体验**：拖拽 / 点击 / 粘贴截图，进度条与取消，原图对比滑杆，一键打包 ZIP 下载
- **防滥用**：按 IP 限流、单文件大小与像素上限、并发控制、文件内容校验

技术栈：FastAPI + SQLAlchemy 2.0（SQLite）+ Pillow；前端为单文件 `static/index.html`（原生 JS + 内联 CSS，零外部依赖）。

---

## 一、快速开始

```bash
cd saas-demo

# 1) 创建虚拟环境（隔离依赖）
python -m venv .venv

# 2) 安装依赖
#    Windows:   .venv\Scripts\python -m pip install -r requirements.txt
#    Mac/Linux: .venv/bin/python -m pip install -r requirements.txt

# 3) 启动
#    Windows:   .venv\Scripts\python -m uvicorn app.main:app --reload
#    Mac/Linux: .venv/bin/python -m uvicorn app.main:app --reload
```

打开 <http://127.0.0.1:8000/> 即网站首页，<http://127.0.0.1:8000/docs> 是在线 API 文档。
Windows 也可以直接双击 `start.bat`。

> 所有配置都有默认值，**不需要任何密钥**，零配置即可运行。

---

## 二、环境变量

复制 `.env.example` 为 `.env` 后按需修改；不配置则使用默认值。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `DATABASE_URL` | `sqlite:///./data.db` | 仅用于按 IP 限流计数（运行时自动建表） |
| `MAX_UPLOAD_MB` | `25` | 单个文件大小上限（MB） |
| `MAX_PIXELS` | `50000000` | 单张图片像素总数上限（防压缩炸弹） |
| `MAX_CONCURRENCY` | `2` | 单个 worker 同时处理的图片数 |
| `RATE_LIMIT_PER_MINUTE` | `60` | 每个 IP 每分钟最多处理次数；`0` 表示关闭 |
| `WEB_CONCURRENCY` | `2` | `server.py` 启动的 uvicorn worker 数 |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | 信任的反向代理 IP（cloudflared / Nginx 在本机时保持默认） |

---

## 三、API

### `POST /images/process`

`multipart/form-data` 上传一张图片，直接返回处理后的图片二进制（不落盘）。

| 字段 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `file` | 文件 | 必填 | 待处理图片。支持 JPG / PNG / WebP / AVIF / GIF / BMP / TIFF（不支持动图） |
| `target_format` | 字符串 | `AUTO` | `AUTO` 保持原格式；或 `JPEG` / `PNG` / `WEBP` / `AVIF`。GIF / BMP / TIFF 在 `AUTO` 下转 WebP |
| `quality` | 整数 1-100 | `80` | 仅对 JPEG / WebP / AVIF 生效；PNG 为无损，忽略该参数 |
| `max_width` | 整数 16-16384 | 空 | 可选，等比缩小到该宽度（只缩小，不放大） |

**请求示例**

```bash
curl -X POST http://127.0.0.1:8000/images/process \
  -F "file=@photo.png" \
  -F "target_format=WEBP" \
  -F "quality=80" \
  -F "max_width=1920" \
  -o photo.webp -D -
```

**响应头**

| 响应头 | 说明 |
|---|---|
| `Content-Type` | 实际输出格式的 MIME（`image/jpeg` / `image/png` / `image/webp` / `image/avif`） |
| `Content-Disposition` | `attachment`，保留原文件名（ASCII 兜底 + RFC 5987 中文文件名） |
| `X-Output-Format` | 实际输出格式（`JPEG` / `PNG` / `WEBP` / `AVIF`） |
| `X-Output-Width` / `X-Output-Height` | 输出尺寸（已包含 EXIF 旋转与缩放） |
| `X-Original-Size` / `X-Output-Size` | 原始 / 输出字节数 |
| `Cache-Control` | `no-store` |

**错误码**

| 状态码 | 场景 | 示例 detail |
|---|---|---|
| `400` | 目标格式不支持、文件为空、图片损坏 | `不支持的目标格式：BMP（可选 AUTO / AVIF / JPEG / PNG / WEBP）` |
| `413` | 文件超过大小上限，或像素数超过上限 | `文件过大，单个文件不能超过 25 MB` |
| `415` | 不是支持的图片（含动图、HEIC 等） | `暂不支持动图（GIF / 动态 WebP / APNG），请上传静态图片` |
| `422` | 参数越界（quality / max_width 非数字或超范围） | FastAPI 校验详情 |
| `429` | 触发 IP 限流（带 `Retry-After` 头） | `请求过于频繁（每分钟最多 60 次），请 23 秒后再试` |
| `503` | 并发处理槽位已满，等待超时 | `当前处理任务较多，请稍后重试` |

### `GET /health`

```json
{"status": "ok"}
```

---

## 四、限制与安全

- **不落盘**：上传内容读入内存后交给 Pillow 处理，结果直接从内存返回；不写临时文件、不写数据库、不记录图片内容。
- **文件校验**：按 Pillow 识别出的真实格式（magic bytes）判断，不信任扩展名和客户端 MIME；拒绝动图与未知格式。
- **压缩炸弹防护**：打开后先检查宽×高，超过 `MAX_PIXELS` 直接拒绝，避免小文件解压出超大位图。
- **内存与 CPU**：上传分块读取、超限立即中止；图片处理放到线程池并限制并发数；`server.py` 默认 2 个 worker。
- **限流**：按 IP 的固定 1 分钟时间窗计数（SQLite UPSERT，多 worker 安全），超限返回 429 + `Retry-After`。
  位于 cloudflared / Nginx 之后时，`server.py` 开启了 `proxy_headers`，按 `X-Forwarded-For` 识别真实客户端 IP。
- **响应头**：`X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: no-referrer`；首页额外下发 CSP（只允许同源资源与 `blob:` 预览图）。
- **EXIF 隐私**：默认剥离 EXIF / XMP 等元数据，避免照片里的 GPS 位置、设备信息随文件外泄；ICC 色彩配置会保留。

---

## 五、目录结构

```
saas-demo/
├── app/
│   ├── main.py             # 应用入口：路由、安全头、静态页挂载
│   ├── config.py           # 配置（环境变量，无密钥）
│   ├── database.py         # SQLite：限流计数表（SQLAlchemy Core）
│   ├── ratelimit.py        # 按 IP 的固定时间窗限流依赖
│   ├── image_processor.py  # ★ 图片处理引擎（压缩/转换/缩放）
│   └── routers/
│       └── images.py       # ★ 图片处理接口
├── static/
│   └── index.html          # ★ 单文件前端（内联 CSS/JS，零外部依赖）
├── tests/
│   ├── conftest.py
│   ├── test_image_processor.py
│   └── test_api.py
├── scripts/
│   └── e2e_browser.py      # 可选：真实 Chrome 端到端测试
├── server.py               # 部署入口（PORT / WEB_CONCURRENCY / proxy_headers）
├── start.bat               # 本地一键启动
├── tunnel.bat              # cloudflared 内网穿透（临时公网演示）
├── requirements.txt        # 运行时依赖
├── requirements-dev.txt    # 测试依赖
├── pytest.ini
└── .env.example
```

---

## 六、测试

```bash
.venv\Scripts\python -m pip install -r requirements-dev.txt   # Windows
.venv\Scripts\python -m pytest                                 # 54 个用例
```

覆盖点：透明通道保留 / JPEG 白底合成、EXIF 方向烘焙与剥离、ICC 保留、`AUTO` 格式解析、AVIF 输出、等比缩放、
CMYK / 调色板模式、动图与非图片拒绝、像素与大小上限、参数校验、限流 429、中文文件名与注入清洗、遗留路由已下线、首页无外部依赖、文档页 CSP。

**浏览器端到端测试（可选）**：用真实 Chrome 跑完整流程（选图 → 压缩 → 对比滑杆 → 改宽度重跑 → ZIP 下载校验）。

```bash
.venv\Scripts\python -m pip install playwright
.venv\Scripts\python scripts/e2e_browser.py
```

脚本会自动在空闲端口启动临时服务（独立临时数据库、关闭限流），结束后自动清理；本机没有 Chrome 时会回退到 Playwright 自带的 Chromium。

---

## 七、部署

```bash
python server.py     # 监听 0.0.0.0:$PORT，默认 2 个 worker，开启 proxy_headers
```

- 图片处理是 CPU 密集任务，多 worker 可以避免一张大图拖住整个进程；每个 worker 的并发由 `MAX_CONCURRENCY` 控制。
- 在 cloudflared / Nginx 后面时保持 `FORWARDED_ALLOW_IPS=127.0.0.1`（代理在本机），限流才能拿到真实 IP。
- `tunnel.bat` 会启动本地服务并通过 cloudflared 暴露一个临时公网地址，仅用于演示；公网地址任何人可访问，用完请关闭窗口。
- 数据库仅用于限流计数，`data.db` 删除后会自动重建；多实例部署时请把 `DATABASE_URL` 换成共享数据库（如 PostgreSQL，代码已兼容 UPSERT 方言）。

---

## 八、这次优化做了什么

针对原 MVP 的 11 项已知问题，逐项处理：

| 原问题 | 处理方式 |
|---|---|
| 整个文件读进内存、无大小上限 | 分块读取，超过 `MAX_UPLOAD_MB` 立即返回 413 |
| 无文件类型校验 | 按 Pillow 真实格式白名单校验，拒绝动图与非图片（415） |
| 透明通道丢失（变黑底） | WebP / AVIF / PNG 保留 alpha；JPEG 合成白底 |
| 无 AVIF 支持 | 新增 AVIF 输出（Pillow ≥ 11.3 内置 libavif） |
| EXIF 方向丢失 | 先 `exif_transpose` 烘焙方向，再剥离全部 EXIF；保留 ICC |
| 无防滥用 | 按 IP 限流（SQLite）+ 像素上限 + 并发信号量 + 多 worker |
| 无进度条 | 并发 3 路处理 + 进度条 + 取消（保留已完成结果） |
| 无原图/压缩图对比 | 对比弹窗（拖动滑杆 / 滑块，棋盘格透明底） |
| PNG 时质量滑块无意义 | 选 PNG 时禁用滑块并提示；AUTO 下提示仅对 JPG/WebP/AVIF 生效 |
| 遗留代码与新代码混杂 | 删除 SaaS 遗留模块与路由、移除硬编码 PayPal/JWT 凭证，`main.py` 只挂图片接口 |
| 配置残留无关项 | `config.py` 仅保留图片工具配置，无任何密钥 |

额外修复/增强：
- `async` 路由里同步跑 Pillow 阻塞事件循环 → 改为线程池执行 + 并发限制
- 等比缩放 `max_width` 引擎支持但接口/前端没暴露 → 接口参数 + 前端输入框 + 测试
- 前端输出比原图大时显示 `- -12%` → 改为琥珀色 `+12%` 并提示
- `URL.createObjectURL` 泄漏 → 移除/清空/重新处理时统一回收
- 重复选择同一文件不触发 `change`、不能移除/清空已选文件 → 已修复
- `innerHTML` 拼接文件名/错误信息 → 全部改用 DOM API + `textContent`
- 外部 CDN（Tailwind 运行时编译、daisyUI、未使用的 Alpine、未锁版本）→ 改为零依赖内联 CSS/JS，首屏无闪烁、可离线、可下发严格 CSP
- 缺少 favicon / SEO 描述 / 隐私说明 / 可访问性 → 已补齐（键盘操作、label、aria、对比滑杆）
- 新增批量 ZIP 下载（纯前端 store 方式打包，无第三方库）

---

## 九、关于已移除的 SaaS 遗留代码

原项目是「多租户 SaaS 订阅制演示」，后转向纯图片工具。本次已删除以下遗留模块与路由：

`app/models.py`、`security.py`、`deps.py`、`mail.py`、`seed.py`、`paypal.py`、`schemas.py`、
`app/routers/auth.py`、`tenants.py`、`subscriptions.py`、`billing.py`，以及 `PAYPAL_SETUP.md`、`demo_flow.py`。

**影响面**：`/auth/*`、`/tenants/*`、`/subscriptions/*`、`/billing/*` 全部下线；启动时不再建 9 张 SaaS 表、不再写种子数据；
`JWT_SECRET` / PayPal / SMTP 配置与 `PyJWT`、`httpx` 运行时依赖一并移除。

**需要时如何找回**：全部代码仍在 git 历史里（基线提交 `1391369`），可按需查看或取回：

```bash
git log --oneline                       # 查看提交历史
git show 1391369:app/routers/auth.py    # 查看某个旧文件的完整内容
git checkout 1391369 -- app/models.py app/security.py app/deps.py app/mail.py app/seed.py app/paypal.py app/schemas.py \
  app/routers/auth.py app/routers/tenants.py app/routers/subscriptions.py app/routers/billing.py
```

> 取回旧模块时还需要对应的配置项（JWT / PayPal / SMTP），请参考 `git show 1391369:app/config.py` 按需合并；
> **不要整文件覆盖**，因为旧 `config.py` 里含硬编码的 PayPal 沙盒凭证。

> 注意：原 `app/config.py` 里曾把 PayPal 沙盒 Client ID / Secret 作为默认值写进代码并提交进 git 历史。
> 代码里的引用已删除，但**凭证本身仍留在历史中，请到 PayPal 开发者后台重置/轮换那对沙盒凭证**。
> 本地 `.env` 里若还留着旧 PayPal 配置，可直接删除。
