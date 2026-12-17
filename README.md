# SaaS 订阅制 MVP 演示（最小可运行闭环）

从零搭建一个「多租户 + RBAC 权限 + 订阅计费 + 配额」的 SaaS 后端，**零数据库安装、零真实支付**即可端到端跑通，用来理解每一步的搭建方法、配置项与衔接关系。

技术栈：FastAPI + SQLAlchemy 2.0 + SQLite + JWT(PyJWT)。

---

## 一、快速开始

```bash
# 1) 进入项目目录
cd saas-demo

# 2) 创建虚拟环境（隔离依赖）
python -m venv .venv

# 3) 安装依赖
#    Windows:  .venv\Scripts\python -m pip install -r requirements.txt
#    Mac/Linux: .venv/bin/python -m pip install -r requirements.txt

# 4) 启动服务
#    Windows:  .venv\Scripts\python -m uvicorn app.main:app --reload
#    Mac/Linux: .venv/bin/python -m uvicorn app.main:app --reload

# 5) 另开一个终端，运行端到端验证脚本（可选，纯接口版）
#    Windows:  .venv\Scripts\python demo_flow.py
```

启动后浏览器打开 **<http://127.0.0.1:8000/> 就是网站首页**——可以注册、登录、创建租户、订阅套餐、点击消耗配额，全程可视化，页面底部有每一步的请求日志。

- 交互式 API 文档（后端接口）：<http://127.0.0.1:8000/docs>
- 纯接口版端到端验证：`demo_flow.py`（网页版与接口版走的是同一套后端）

---

## 二、目录结构与每一步的作用

```
saas-demo/
├── requirements.txt       # 依赖清单
├── .env.example           # 环境变量模板（复制为 .env 可覆盖默认值）
├── start.bat              # 一键启动（双击即可，见「快速开始」）
├── demo_flow.py           # 端到端验证脚本（纯接口版，跑通全流程）
├── PAYPAL_SETUP.md        # 接入 PayPal 沙盒真实支付的步骤（进阶）
├── static/
│   └── index.html         # 网站前端（单文件：HTML + CSS + 原生 JS，零构建）
├── app/
│   ├── main.py            # 应用入口：启动时建表+种子数据，注册所有路由
│   ├── config.py          # 配置项（读环境变量，自动加载 .env）
│   ├── database.py        # 数据库引擎、会话、Base 基类
│   ├── models.py          # 数据模型（9 张表：多租户/RBAC/订阅/配额）
│   ├── schemas.py         # 请求/响应契约（Pydantic）
│   ├── security.py        # 密码哈希 + JWT 签发/校验（认证）
│   ├── deps.py            # 依赖注入：当前用户、成员校验、权限点（授权）
│   ├── paypal.py          # PayPal Orders API v2 封装（沙盒真实支付）
│   ├── seed.py            # 种子数据：角色/权限点/套餐
│   └── routers/
│       ├── auth.py        # 注册 / 登录 / me
│       ├── tenants.py     # 建租户 / 列租户
│       ├── subscriptions.py # 下单 / 支付(mock+PayPal) / 回调验签 / 发额
│       └── billing.py     # 查配额 / 消耗配额（核心功能）
└── saas.db                # 运行时自动生成的 SQLite 文件（删掉可重置）
```

---

## 三、配置项说明（config.py / .env.example）

| 配置项 | 默认值 | 作用 | 生产建议 |
|---|---|---|---|
| `JWT_SECRET` | dev 占位 | JWT 签名密钥 | 改成随机长字符串，放密钥管理 |
| `JWT_ALGORITHM` | HS256 | 签名算法 | 换非对称 RS256（公钥验签） |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | 30 | Token 有效期 | 15–30 分钟 |
| `DATABASE_URL` | sqlite:///./saas.db | 数据库连接串 | 换 PostgreSQL |
| `WEBHOOK_SECRET` | 演示占位 | webhook 验签密钥 | 随机化，只存在服务端与网关 |

配置三态优先级：**代码默认值 < .env < 系统环境变量**。

---

## 四、数据模型与衔接关系（9 张表）

```
users ──┐
        ├─ tenant_users(tenant_id,user_id,role_id) ── roles ── role_permissions ── permissions
tenants─┘
   │
   ├─ subscriptions(tenant_id, plan_id, status, expires_at) ── plans
   ├─ orders(tenant_id, plan_id, status, provider_order_id) ── plans
   └─ usages(tenant_id, limit_count, used_count)
```

- **认证层**：`users`（账号）+ JWT。密码只存哈希，`sub` 只放 user_id。
- **多租户层**：`tenants` + `tenant_users`，所有业务表挂 `tenant_id` 行级隔离。
- **RBAC 层**：`roles` / `permissions` / `role_permissions` / `tenant_users.role_id`，权限点用 `resource:action` 编码（如 `billing:consume`）。
- **计费层**：`plans`（套餐）→ `orders`（订单，幂等依据）→ `subscriptions`（订阅）+ `usages`（配额）。

---

## 五、一次完整请求的衔接时序

```
用户                后端                     模拟支付网关
 │  POST /auth/register                            
 │──────────────────>│ 存 users
 │  POST /auth/login                               
 │──────────────────>│ 校验密码 → 签发 JWT
 │<──────────────────│ access_token
 │  POST /tenants (Bearer token)                   
 │──────────────────>│ 建 tenants + tenant_users(owner)
 │  POST /subscriptions/orders                     
 │──────────────────>│ 建 orders(status=pending)，返回 pay_url
 │  POST /mock-pay/{id}                            
 │──────────────────>│ 模拟网关：签名 → 走 webhook 逻辑
 │                   │ 验签 → 订单置 paid → 写 subscriptions + usages
 │  GET /billing/usage                             
 │──────────────────>│ 读 usages，返回剩余配额
 │  POST /billing/consume                          
 │──────────────────>│ 校验权限点 billing:consume → 配额-1；耗尽返回 403
```

---

## 六、四条铁律在代码里的落点

| 铁律 | 落点 | 验证方式 |
|---|---|---|
| webhook 必须验签 | `subscriptions.py` 的 `/webhook` 用 HMAC-SHA256 + `compare_digest` | demo_flow 第 11 步错误签名 → 401 |
| 金额/套餐不读请求体 | `/webhook` 只认 `provider_order_id`，plan/amount 从 `orders.plan` 映射取 | 改 body 里的字段不影响发额 |
| 幂等发额 | `_handle_webhook` 判断 `order.status == "paid"` 直接返回 | 同一订单重复回调不重复发额 |
| 配额服务端强制 | `billing.py` 的 `/consume` 在服务端校验 `used >= limit` | demo_flow 第 8 步耗尽 → 403 |

另外：下单 `/orders` 有 IDOR 防护（校验是否是租户成员）；登录失败不区分「用户不存在 / 密码错误」。

---

## 七、验证结果长什么样

跑通后，`demo_flow.py` 关键输出应包含：

- 第 5 步：`{'status': 'activated', 'plan': 'free', 'quota': 3}`
- 第 6 步：`{'plan_code': 'free', 'limit_count': 3, 'used_count': 0, 'remaining': 3}`
- 第 7.1–7.3 步：`remaining` 依次 2 → 1 → 0
- 第 8 步：`HTTP 403`，detail `配额已用完，请升级套餐`
- 第 11 步：`HTTP 401`，detail `签名校验失败`
- 第 12 步：`{'status': 'activated', 'plan': 'pro', 'quota': 100}`

---

## 八、生产化的下一步（从「跑通」到「能上线」）

当前是「能跑通」的最小闭环，距离上线还差这些（按优先级）：

1. **数据库**：SQLite → PostgreSQL（改 `DATABASE_URL` 即可，模型不用动），加 Alembic 迁移。
2. **密码**：pbkdf2 → bcrypt / argon2id；**JWT**：HS256 → RS256（公钥验签、私钥签名）。
3. **真实支付**：把 `/mock-pay` 换成 PayPal/Stripe（出海）或微信/支付宝（国内）的 capture + webhook，验签换成官方 SDK 的验签。
4. **Redis**：会话、限流、配额并发原子自增（当前 `used_count += 1` 在并发下需用 `UPDATE ... SET used_count = used_count + 1 WHERE used_count < limit` 保证原子性）。
5. **多登录方式**：在 `users` 旁加 `user_identity` 表，接入 Google OAuth / 微信 code2Session。
6. **安全头 / 审计日志 / 备份**：CSP、审计谁在何时做了什么、3-2-1 备份。
7. **前端**：Web（Next.js/React）+ 小程序（uni-app），统一调这套后端 API。

---

## 九、常见问题

- **改了代码不生效？** 确认 `--reload` 开着；删掉 `saas.db` 可重置所有数据。
- **端口被占用？** 用 `--port 8001` 换端口，同时改 `demo_flow.py` 里的 `BASE`。
- **重复运行 demo_flow？** 邮箱已存在会提示 409，脚本会自动跳过注册直接登录，但 `slug` 已占用会 409——可换 slug 或删 `saas.db` 重置。
