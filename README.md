# 图片压缩工具

一个「图片压缩 + 格式转换 + 等比缩放」的在线工具（对标 TinyPNG / Squoosh）。
游客打开网页即可使用，无需注册登录；图片只在服务器内存中处理，不保存、不记录。

- **压缩 / 转换**：JPG、PNG、WebP、AVIF 互转，支持「保持原格式」；额外支持 ICO 输入（安装 `pillow-heif` 后自动支持 HEIC/HEIF）
- **智能压缩**：开启后按 `target_kb` 自动搜索最高可用质量（二分查找）；PNG 无损压不到目标时自动回退 WebP
- **透明通道**：转 WebP / AVIF / PNG 保留透明底；转 JPG 自动合成到白色背景
- **方向与隐私**：按 EXIF Orientation 自动旋转，随后剥离全部 EXIF（含 GPS）
- **色彩保真**：保留 ICC 色彩配置，广色域照片不偏色
- **等比缩放**：可选最大宽度，只缩小不放大
- **批量体验**：拖拽 / 点击 / 粘贴截图，进度条与取消，原图对比滑杆，一键打包 ZIP 下载
- **免费额度 + Pro 解锁**：每个 IP 每天免费处理 10 张；额度用尽弹出升级 Pro 弹窗，输入激活码即可解锁无限张数、1 亿像素大图、批量处理与开发者 API（详见下文）
- **Pro 开发者 API**：Pro 用户可生成 API Key，通过 `POST /api/v1/compress` 用 JSON（Base64）或 multipart 调用，支持 `response_format=binary`
- **防滥用**：按 IP 限流、每日额度、单文件大小与像素上限、并发控制、文件内容校验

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
> 唯一需要上线前修改的是 `PRO_PAYPAL_LINK`（默认是占位地址 `yourname`，见下一节）。

---

## 二、商业化：免费额度与 Pro

### 2.1 方案与权益

| 方案 | 价格 | 每日张数 | 单张像素上限 | 一次最多选择 | 开发者 API |
|---|---|---|---|---|---|
| Free | $0 | 每 IP 每天 10 张 | 5000 万像素 | 3 张 | — |
| Pro 月付 | **$4.99 / 月** | 无限 | 1 亿像素 | 30 张 | ✓ |
| Pro 终身 | **$29 一次买断** | 无限 | 1 亿像素 | 30 张 | ✓ |

- 免费额度按 **IP + 本地自然日** 计数（默认 UTC+8，零点重置）；**只有成功处理才计数**，格式错误、空文件、损坏图片、超出像素上限、被取消的请求都会退还额度。
- 激活状态按 **IP 存在服务端**（`activated_ips` 表），不依赖 localStorage；同一浏览器清除缓存或换设备（同出口 IP）仍保持 Pro。
- 月付激活码兑换后解锁 `PRO_MONTHLY_DAYS`（默认 30）天，到期自动回到免费额度，**月付到期后 API Key 也同步失效**；终身码永久有效。
- 激活码 **一码一用**，首次兑换后绑定到当前 IP；已解锁的 IP 重复提交会幂等返回成功，不会消耗新码。
- **智能压缩（自动质量 / 目标大小）对所有用户开放**，不限制 Pro；**Pro 专属权益**为：水印、垫白底、1 亿像素大图、批量 30 张、开发者 API。API Key 仅在 Pro 激活的 IP 上可生成与使用，月付到期自动失效。

### 2.2 配置 PayPal 收款（上线前必做）

升级弹窗里的 PayPal 按钮链接由后端配置生成：

```dotenv
# .env
PRO_PAYPAL_LINK=https://www.paypal.com/paypalme/你的PayPalMe用户名
# 可选：终身方案单独链接；不填则复用 PRO_PAYPAL_LINK
PRO_PAYPAL_LIFETIME_LINK=https://www.paypal.com/paypalme/你的PayPalMe用户名/29USD
# 可选：付款后联系方式（邮箱 / Telegram / 微信号），展示在弹窗提示里
PRO_CONTACT=you@example.com
```

- 默认值是占位链接 `https://www.paypal.com/paypalme/yourname`，**不会收到真实付款**，上线前必须替换成你自己的 PayPal.Me 链接（可在链接末尾加金额，如 `/4.99USD`）。
- 升级弹窗从 `GET /usage` 读取链接、价格与权益文案，改 `.env` 重启服务后前端自动更新，无需改 HTML。

### 2.3 人工发码流程（先验证有人愿意付）

没有做自动发码，也不需要注册登录体系；当前流程是「PayPal 收款 → 人工核对 → 本地脚本发码」：

1. 用户在前端升级弹窗点击「用 PayPal 付款」，付款后保留交易号；
2. 你在 PayPal 后台确认到账；
3. 在服务器 / 本机运行脚本生成激活码（使用与网站相同的 `DATABASE_URL`）：

```bash
# 终身码（默认）：兑换后永久解锁
.venv\Scripts\python scripts/generate_codes.py

# 月付码：兑换后解锁 30 天
.venv\Scripts\python scripts/generate_codes.py -n 1 --plan monthly

# 一次生成 5 个，并要求 7 天内兑换（激活码本身的有效期）
.venv\Scripts\python scripts/generate_codes.py -n 5 --plan monthly --expires-days 7

# 脚本调用 / 自动化：输出 JSON
.venv\Scripts\python scripts/generate_codes.py -n 1 --plan lifetime --json
```

4. 把激活码发给用户；用户在网页顶部「升级 Pro」或额度用尽弹窗里输入，`POST /activate` 校验成功后立即解锁，额度提示变为「Pro 已解锁 · 无限处理」，批量上限从 3 张提升到 30 张；
5. 月付到期后自动回到免费额度，可再购买新码；终身码无需续费。

> 安全说明：**没有公开的生成激活码接口**，只能在服务器本地通过脚本生成（避免被人白嫖）。
> 激活码 12 位、约 60 bit 熵，去掉易混淆的 `0/O/1/I`；`/activate` 另有每分钟 20 次的独立限流防暴力尝试。
> 激活码在数据库中明文保存（`activation_codes.code`），请保护好 `data.db` 与备份；删除 `data.db` 会同时清空所有已激活的 Pro 记录。

### 2.4 验收对照

- [x] 游客上传 → 免费额度内正常处理（响应头 `X-Quota-Remaining` 实时更新，顶部显示「今日免费剩余：X 张」）
- [x] 免费额度用尽 → 接口返回 `402` → 前端弹出「今日免费额度已用完」升级 Pro 弹窗
- [x] 输入正确激活码 → 解锁 Pro → 无限处理，自动继续处理刚才因额度中断的图片
- [x] 错误激活码 → 拒绝并在弹窗内提示（格式错误 / 无效 / 已使用 / 已过期 / 已失效分别提示）
- [x] 存在 PayPal 收款入口（升级弹窗内月付 / 终身两个按钮；替换 `PRO_PAYPAL_LINK` 即可真实收款）

---

## 三、环境变量

复制 `.env.example` 为 `.env` 后按需修改；不配置则使用默认值。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `DATABASE_URL` | `sqlite:///./data.db` | 保存限流、每日额度、激活码与 Pro 激活状态（运行时自动建表） |
| `MAX_UPLOAD_MB` | `25` | 单个文件大小上限（MB） |
| `MAX_PIXELS` | `50000000` | 免费用户单张图片像素上限（防压缩炸弹） |
| `PRO_MAX_PIXELS` | `100000000` | Pro 用户单张图片像素上限（不会低于 `MAX_PIXELS`） |
| `MAX_CONCURRENCY` | `2` | 单个 worker 同时处理的图片数 |
| `RATE_LIMIT_PER_MINUTE` | `60` | 每个 IP 每分钟最多处理次数；`0` 关闭 |
| `ACTIVATION_RATE_LIMIT_PER_MINUTE` | `20` | 每个 IP 每分钟最多激活尝试次数；`0` 关闭 |
| `FREE_DAILY_LIMIT` | `10` | 每个 IP 每天免费处理张数；`0` 表示没有免费额度 |
| `FREE_BATCH_LIMIT` | `3` | 免费用户一次最多选择的图片数（前端限制，每日额度由后端兜底） |
| `PRO_BATCH_LIMIT` | `30` | Pro 用户一次最多选择的图片数 |
| `QUOTA_UTC_OFFSET_HOURS` | `8` | 每日额度按哪个时区自然日重置（固定 UTC 偏移，不依赖 tzdata） |
| `PRO_MONTHLY_DAYS` | `30` | 月付激活码兑换后解锁 Pro 的天数 |
| `PRO_MONTHLY_PRICE` | `$4.99` | 升级弹窗展示的月付价格 |
| `PRO_LIFETIME_PRICE` | `$29` | 升级弹窗展示的终身价格 |
| `PRO_PAYPAL_LINK` | `https://www.paypal.com/paypalme/yourname` | PayPal 收款链接（月付按钮；也是终身按钮默认回退）；**上线前替换** |
| `PRO_PAYPAL_LIFETIME_LINK` | 同 `PRO_PAYPAL_LINK` | 终身方案单独收款链接，可留空 |
| `PRO_CONTACT` | 空 | 付款后联系方式，展示在升级弹窗提示里 |
| `WEB_CONCURRENCY` | `2` | `server.py` 启动的 uvicorn worker 数 |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | 信任的反向代理 IP（cloudflared / Nginx 在本机时保持默认） |

---

## 四、API

### `POST /images/process`

`multipart/form-data` 上传一张图片，直接返回处理后的图片二进制（不落盘）。

| 字段 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `file` | 文件 | 必填 | 待处理图片。支持 JPG / PNG / WebP / AVIF / GIF / BMP / TIFF / ICO（不支持动图；安装 `pillow-heif` 后支持 HEIC/HEIF） |
| `target_format` | 字符串 | `AUTO` | `AUTO` 保持原格式；或 `JPEG` / `PNG` / `WEBP` / `AVIF`。GIF / BMP / TIFF 在 `AUTO` 下转 WebP，ICO 在 `AUTO` 下转 PNG；AVIF 仅在 `/health` 显示可用时可选 |
| `quality` | 整数 1-100 | `80` | 仅对 JPEG / WebP / AVIF 生效；PNG 为无损，忽略该参数 |
| `quality_mode` | 字符串 | `fixed` | `fixed` 使用 `quality`；`auto` 自动选择画质（传 `target_kb` 时自动启用） |
| `target_kb` | 整数 1-50000 | 空 | 目标体积（KB）。传入后在 `[AUTO_QUALITY_FLOOR, AUTO_QUALITY_CEIL]` 内二分查找满足体积的最高质量；PNG 无损压不到目标时自动回退 WebP |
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
| `X-Plan` | 当前方案：`free` / `pro` |
| `X-Quota-Limit` / `X-Quota-Used` / `X-Quota-Remaining` | 仅免费用户返回：今日额度上限 / 已用 / 剩余 |
| `X-Quota-Reset` | 仅免费用户返回：距离额度重置的秒数 |
| `Cache-Control` | `no-store` |

**错误码**

| 状态码 | 场景 | 示例 detail |
|---|---|---|
| `400` | 目标格式不支持、文件为空、图片损坏、`quality_mode` 非法 | `不支持的目标格式：BMP（可选 AUTO / AVIF / JPEG / PNG / WEBP）` |
| `402` | 今日免费额度已用完（带 `X-Quota-*` 头） | `今日免费额度已用完（10 张/天），升级 Pro 可无限处理` |
| `413` | 文件超过大小上限，或像素数超过当前方案上限 | `图片像素过大（8000×7000），最多支持 5000 万像素；升级 Pro 可处理最高 1 亿像素的大图` |
| `415` | 不是支持的图片（含动图、未安装 pillow-heif 时的 HEIC 等） | `暂不支持动图（GIF / 动态 WebP / APNG），请上传静态图片` |
| `422` | 参数越界（quality / max_width 非数字或超范围） | FastAPI 校验详情 |
| `429` | 触发 IP 限流（带 `Retry-After` 头） | `请求过于频繁（每分钟最多 60 次），请 23 秒后再试` |
| `503` | 并发处理槽位已满，等待超时 | `当前处理任务较多，请稍后重试` |

### `GET /usage`

返回当前 IP 的免费额度、Pro 状态、方案限制与升级弹窗所需信息（不返回 IP 本身，也不返回激活码）。

```json
{
  "plan": "free",
  "is_pro": false,
  "unlimited": false,
  "free_daily_limit": 10,
  "used_today": 3,
  "remaining_today": 7,
  "quota_date": "2026-12-23",
  "resets_in_seconds": 43200,
  "pro": {
    "active": false,
    "plan": null,
    "plan_label": null,
    "activated_at": null,
    "expires_at": null
  },
  "limits": {
    "max_upload_mb": 25,
    "max_width_limit": 16384,
    "free_max_pixels": 50000000,
    "pro_max_pixels": 100000000,
    "free_batch_files": 3,
    "pro_batch_files": 30,
    "batch_files": 3
  },
  "upgrade": {
    "paypal_link": "https://www.paypal.com/paypalme/yourname",
    "paypal_lifetime_link": "https://www.paypal.com/paypalme/yourname",
    "monthly_price": "$4.99",
    "lifetime_price": "$29",
    "monthly_days": 30,
    "contact": "",
    "benefits": ["无限张数：不再受每日 10 张免费额度限制", "..."]
  }
}
```

Pro 用户的 `remaining_today` 为 `null`、`unlimited` 为 `true`，`limits.batch_files` 变为 30，`api.key_prefix` 为已生成 Key 的前缀。

### `POST /activate`

用激活码解锁当前 IP 的 Pro。请求体 `application/json`：

```json
{"code": "ABCD-EFGH-JKLM"}
```

- 不区分大小写，可省略连字符或带空格；
- 成功返回 `200`：`{"ok": true, "already_active": false, "message": "Pro 已解锁", "usage": { ...同 GET /usage... }}`；
- 错误：格式错误 / 无效 / 已过期 / 已失效返回 `400`，激活码已被其他 IP 使用返回 `409`，尝试过于频繁返回 `429`，数据库异常返回 `503`。

```bash
curl -X POST http://127.0.0.1:8000/activate \
  -H "Content-Type: application/json" \
  -d '{"code": "ABCD-EFGH-JKLM"}'
```

### `GET /health`

健康检查 + 能力探测。每次调用会用内置 8×8 测试图真实编码并解码一次 AVIF，确认当前环境可用后返回 `features.avif`；前端据此隐藏不可用的 AVIF 选项。

```json
{
  "status": "ok",
  "version": "1.2.0",
  "features": {
    "avif": true,
    "smart_quality": true,
    "pro_api": true,
    "ico": true
  },
  "input_formats": ["JPG", "PNG", "WebP", "AVIF", "ICO", "GIF", "BMP", "TIFF"],
  "output_formats": ["AVIF", "JPEG", "PNG", "WEBP"]
}
```

### Pro 开发者 API

仅 Pro 激活的 IP 可以生成 API Key（一 IP 一个）；明文只在生成 / 轮换时返回一次，服务端只保存 SHA-256 哈希与前缀，月付到期后 Key 自动失效。

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/api/keys` | 查看当前 IP 的 Key 状态（前缀、创建时间、最近使用时间；含 `api_key` 明文时仅一次） |
| `POST` | `/api/keys` | 生成 API Key；已存在时返回 `409`，传 `{"rotate": true}` 轮换并使旧 Key 立即失效 |
| `DELETE` | `/api/keys` | 撤销当前 IP 的 API Key |
| `POST` | `/api/v1/compress` | 开发者压缩接口，支持 JSON（Base64）与 `multipart/form-data` |

调用 `POST /api/v1/compress` 时通过 `Authorization: Bearer <key>` 或 `X-API-Key: <key>` 鉴权；请求参数与网页端一致（`target_format` / `quality` / `quality_mode` / `target_kb` / `max_width`），另加 `response_format`（`json` 默认，或 `binary` 直接返回图片）。

```bash
# 用 Base64 JSON 调用
curl -X POST http://127.0.0.1:8000/api/v1/compress \
  -H "Authorization: Bearer ik_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx" \
  -H "Content-Type: application/json" \
  -d '{"image":"'"$(base64 -w0 photo.png)"'","target_format":"WEBP","quality_mode":"auto","target_kb":120}'

# 用 multipart 直接拿二进制结果
curl -X POST http://127.0.0.1:8000/api/v1/compress \
  -H "X-API-Key: ik_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx" \
  -F "file=@photo.png" -F "target_format=AVIF" -F "quality_mode=auto" -F "response_format=binary" \
  -o photo.avif -D -
```

JSON 响应字段：`ok`、`format`、`mime`、`width`、`height`、`quality`、`auto_quality`、`target_met`、`note`、`original_size`、`output_size`、`data`（Base64）、`data_url`。错误码：`401` Key 缺失或无效、`403` 非 Pro 生成 Key、`409` 已存在 Key、`413` 过大、`415` 格式不支持、`422` 参数错误、`429` 超出 `API_RATE_LIMIT_PER_MINUTE`、`503` API 关闭或繁忙。

---

## 五、限制与安全

- **不落盘**：上传内容读入内存后交给 Pillow 处理，结果直接从内存返回；不写临时文件、不保存图片、不记录图片内容。
- **文件校验**：按 Pillow 识别出的真实格式（magic bytes）判断，不信任扩展名和客户端 MIME；拒绝动图与未知格式。
- **压缩炸弹防护**：打开后先检查宽×高，超过当前方案上限（免费 5000 万 / Pro 1 亿）直接拒绝，避免小文件解压出超大位图；Pillow 自带的炸弹阈值也同步抬高到 Pro 上限的 2 倍。
- **内存与 CPU**：上传分块读取、超限立即中止；图片处理放到线程池并限制并发数；`server.py` 默认 2 个 worker。
- **限流**：按 IP 的固定 1 分钟时间窗计数（SQLite UPSERT，多 worker 安全），超限返回 429 + `Retry-After`；激活接口使用独立 key 单独限流。
- **额度**：条件 UPSERT 原子预留名额，避免并发超发；失败自动退还；按本地自然日自动切换，旧日期记录自动清理。
- **激活码**：12 位高熵随机码（`secrets`），一码一用、条件 UPDATE 原子占用、绑定首个兑换 IP；无公开生成接口，只能通过本地脚本生成。
- **代理与真实 IP**：位于 cloudflared / Nginx 之后时，`server.py` 开启了 `proxy_headers`，按 `X-Forwarded-For` 识别真实客户端 IP；限流、每日额度与 Pro 激活都依赖它，请保持 `FORWARDED_ALLOW_IPS` 正确。
- **响应头**：`X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: no-referrer`；首页额外下发 CSP（只允许同源资源、`blob:` 预览图与 `data:` 图标）。
- **EXIF 隐私**：默认剥离 EXIF / XMP 等元数据，避免照片里的 GPS 位置、设备信息随文件外泄；ICC 色彩配置会保留。
- **已知边界**：Pro 按 IP 绑定，同一出口 IP 下的多人共享 Pro，换网络后需要重新激活；API Key 绑定到该 IP 的 Pro 状态，换网络后需重新生成。开发者 API 支持 JSON Base64 与 multipart 两种提交方式，暂不支持批量一次调用多张。

---

## 六、目录结构

```
saas-demo/
├── app/
│   ├── main.py             # 应用入口：路由、安全头、静态页挂载
│   ├── config.py           # 配置（环境变量，无密钥；含额度/Pro/PayPal 配置）
│   ├── database.py         # SQLite 表：限流 / 额度 / 激活码 / Pro 激活（SQLAlchemy Core）
│   ├── ratelimit.py        # 按 IP 的固定时间窗限流（图片接口 + 激活接口）
│   ├── activation.py       # ★ 激活码生成/校验/兑换、每日额度、方案信息
│   ├── image_processor.py  # ★ 图片处理引擎（压缩/转换/缩放，按方案限制像素）
│   └── routers/
│       ├── images.py       # ★ 图片处理接口（额度检查 + Pro 像素上限）
│       └── account.py      # ★ GET /usage、POST /activate
├── static/
│   └── index.html          # ★ 单文件前端（额度显示 / 升级弹窗 / 激活 / 批量处理）
├── tests/
│   ├── conftest.py
│   ├── test_image_processor.py
│   ├── test_api.py
│   ├── test_activation.py  # ★ 商业化闭环测试
│   └── test_p1.py          # ★ P1 测试：智能压缩 / AVIF 探测 / API Key / 开发者 API / ICO
├── scripts/
│   ├── generate_codes.py   # ★ 站长本地生成激活码（CLI）
│   └── e2e_browser.py      # 可选：真实 Chrome 端到端测试（含商业闭环）
├── server.py               # 部署入口（PORT / WEB_CONCURRENCY / proxy_headers）
├── start.bat               # 本地一键启动
├── tunnel.bat              # cloudflared 内网穿透（临时公网演示）
├── requirements.txt        # 运行时依赖
├── requirements-dev.txt    # 测试依赖
├── pytest.ini
└── .env.example
```

---

## 七、测试

```bash
.venv\Scripts\python -m pip install -r requirements-dev.txt   # Windows
.venv\Scripts\python -m pytest                                 # 100 个用例
```

覆盖点：透明通道保留 / JPEG 白底合成、EXIF 方向烘焙与剥离、ICC 保留、`AUTO` 格式解析、AVIF 输出、等比缩放、
CMYK / 调色板模式、动图与非图片拒绝、像素与大小上限、参数校验、限流 429、中文文件名与注入清洗、遗留路由已下线、首页无外部依赖、文档页 CSP；
**免费额度计数与 402、失败退还额度、按 IP 隔离、自然日切换、激活码生成/校验/兑换、错误/过期/已用/已撤销激活码、月付到期回落、Pro 像素上限、激活限流、生成脚本 CLI**；
以及 **智能压缩（目标体积二分 / 无目标用质量上限 / 目标过小标记 / PNG 回退 WebP / 自动模式剥离 EXIF）、AVIF 不可用时 `/health` 隐藏、API Key 生成/轮换/撤销/到期失效、`/api/v1/compress` JSON 与 multipart、API 限流与关闭、ICO 输入**。

**浏览器端到端测试（可选）**：用真实 Chrome 跑完整流程
（免费批量限制 → 压缩 → 对比滑杆 → ZIP 下载 → 额度用尽 402 弹窗 → 错误激活码被拒绝 → 正确激活码解锁 Pro → 自动继续处理 → 批量上限解锁 → 智能压缩显示「自动质量」）。

```bash
.venv\Scripts\python -m pip install playwright
.venv\Scripts\python scripts/e2e_browser.py
```

脚本会自动在空闲端口启动临时服务（独立临时数据库、关闭限流、免费额度设为 4 张、自动生成一个终身激活码），结束后自动清理；本机没有 Chrome 时会回退到 Playwright 自带的 Chromium。

---

## 八、部署

```bash
python server.py     # 监听 0.0.0.0:$PORT，默认 2 个 worker，开启 proxy_headers
```

- 图片处理是 CPU 密集任务，多 worker 可以避免一张大图拖住整个进程；每个 worker 的并发由 `MAX_CONCURRENCY` 控制。
- 在 cloudflared / Nginx 后面时保持 `FORWARDED_ALLOW_IPS=127.0.0.1`（代理在本机），限流、每日额度与 Pro 激活才能拿到真实 IP。
- `tunnel.bat` 会启动本地服务并通过 cloudflared 暴露一个临时公网地址，仅用于演示；公网地址任何人可访问，用完请关闭窗口。
- `data.db` 现在保存限流、每日额度、激活码与已激活的 Pro 记录：**请定期备份**；删除后会自动重建，但已发出的激活码和 Pro 激活状态也会清空。
- 多实例部署时请把 `DATABASE_URL` 换成共享数据库（如 PostgreSQL，代码已兼容 UPSERT 方言），并确保 `PRO_PAYPAL_LINK` 等环境变量在每个实例一致。
- 公网部署后先检查 `GET /usage` 里的 `upgrade.paypal_link` 是否已是你的真实收款链接，再对外分享。

---

## 九、这次优化做了什么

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

**本轮新增（商业闭环）**：
- 免费额度：`usage` 表按 IP + 本地自然日计数，条件 UPSERT 原子预留、失败自动退还；`/usage` 查询、`402` 提示、`X-Quota-*` 响应头
- Pro 权益：无限张数、像素上限提升到 1 亿、批量上限从 3 张提升到 30 张；后端按方案精确校验像素上限
- 激活码：`activation_codes`（码 / 方案 / 状态 / 有效期）+ `activated_ips`（按 IP 保存 Pro 状态）；`generate_codes.py` 本地发码；`POST /activate` 兑换；独立激活限流
- 前端：顶部「今日免费剩余：X 张」；额度用尽自动弹升级 Pro 弹窗（权益 / 定价 / PayPal / 激活码）；激活成功后切换为「Pro 已解锁 · 无限处理」并自动继续处理被中断的图片；免费批量限制 3 张，Pro 30 张
- 测试：新增 `tests/test_activation.py` 与扩展后的浏览器 E2E，覆盖从免费试用到激活 Pro 的完整链路

**P1 增强（竞争力项）**：
- 智能压缩：`quality_mode=auto` + 可选 `target_kb`，有损格式在 `[AUTO_QUALITY_FLOOR, AUTO_QUALITY_CEIL]` 内二分查找满足体积的最高质量；PNG 无损压不到目标时回退 WebP；响应头与前端结果行展示「自动质量 X」与说明
- AVIF 可用性探测：`/health` 用内置测试图真实编码解码一次 AVIF，前端据此隐藏不可用的 AVIF 选项
- Pro 开发者 API：`api_keys` 表 + `app/apikeys.py`（哈希存储、一 IP 一 Key、轮换/撤销、月付到期失效）；`/api/keys` 管理与 `/api/v1/compress` 两种提交方式（JSON Base64 / multipart，可选 `response_format=binary`），独立限流
- 更多输入格式：内置支持 ICO（`AUTO` 下转 PNG）；HEIC/HEIF 通过可选 `pillow-heif` 自动探测；SVG 未开放（安全边界）
- 测试：新增 `tests/test_p1.py`（19 个用例）+ `tests/test_api.py` 扩展，全量 100 个用例通过；E2E 增加智能压缩验证

---

## 十、关于已移除的 SaaS 遗留代码

原项目是「多租户 SaaS 订阅制演示」，后转向纯图片工具。本次已删除以下遗留模块与路由：

`app/models.py`、`security.py`、`deps.py`、`mail.py`、`seed.py`、`paypal.py`、`schemas.py`、
`app/routers/auth.py`、`tenants.py`、`subscriptions.py`、`billing.py`，以及 `PAYPAL_SETUP.md`、`demo_flow.py`。

**影响面**：`/auth/*`、`/tenants/*`、`/subscriptions/*`、`/billing/*` 全部下线；启动时不再建 9 张 SaaS 表、不再写种子数据；
`JWT_SECRET` / PayPal / SMTP 配置与 `PyJWT`、`httpx` 运行时依赖一并移除。
现在的商业化使用更轻量的「免费额度 + 激活码」模式，不重建注册/登录/密码体系。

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
