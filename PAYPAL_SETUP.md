# 接入 PayPal 沙盒（真实支付）· 分步指南

> 目标：把现在的「模拟支付」升级为「PayPal 沙盒真实支付流程」。沙盒用**测试账号 + 测试钱**，一分真钱不花，但走的是真实的 PayPal API 完整链路（下单 → approve → capture → webhook 验签 → 发额）。

---

## 一、我已经帮您做好的（代码层）

代码已经改造成「双模式」，您无需再写代码，只需配好凭证切到沙盒：

| 文件 | 做了什么 |
|---|---|
| `app/paypal.py` | 封装 PayPal 四个能力：拿 token、创建订单、捕获、webhook 验签 |
| `app/routers/subscriptions.py` | 支付路由双模式：`mock`（默认本地）/ `sandbox`（真实 PayPal） |
| `app/config.py` | 新增 PayPal 配置项，并自动读取 `.env` |
| `static/index.html` | 订阅按钮自动识别：mock 走本地、PayPal 跳转收银台 |
| `.env.example` | 加了 PayPal 配置模板 |

**核心逻辑不变**：无论 mock 还是 PayPal，验签/定位订单后都收敛到同一个「发额」函数，幂等逻辑只有一套。所以您学到的是**通用的支付接入模式**。

---

## 二、您需要自己做的 6 步

### 第 1 步：注册 PayPal 开发者账号

1. 打开 <https://developer.paypal.com/>（已确认国内可访问）。
2. 点右上角 Log in → Sign Up，用邮箱注册（真实邮箱即可，无需企业资质）。
3. 登录后进入 Developer Dashboard。

### 第 2 步：创建沙盒 App，拿凭证

1. 左侧 **Apps & Credentials** → 上方切到 **Sandbox**。
2. 点 **Create App**，起个名字（如 `saas-demo`）。
3. 创建后页面会显示 **Client ID** 和 **Secret**，先记下来（Secret 只显示一次，务必复制保存）。
4. 同页面下方的 **SANDBOX TEST ACCOUNTS** 会自动生成「买家」和「卖家」测试账号，付款测试时用**买家账号**登录。

### 第 3 步：解决公网回调地址（最关键的一步）

PayPal 要回调您的服务器（付款成功后主动通知 + 重定向回来），您的 `127.0.0.1` 它访问不到，必须有一个**公网 HTTPS 地址**。本地开发用「内网穿透」把本地 8000 端口映射出去：

| 方案 | 说明 | 备注 |
|---|---|---|
| **ngrok** | 注册后一条命令 `ngrok http 8000`，得到 `https://xxx.ngrok-free.app` | 最通用；国内访问 ngrok 官网可能慢 |
| **Cloudflare Tunnel** | `cloudflared tunnel`，免费 | 需要 Cloudflare 账号 + 一个域名 |
| **cpolar / natapp** | 国内内网穿透服务，国内访问更稳 | 需注册，有免费档 |

拿到公网地址后记下来，例如 `https://abc123.ngrok-free.app`。

> 如果这些内网穿透在您网络下都不好用，告诉我，我们换用「先部署到公网再配 webhook」的路线。

### 第 4 步：创建 .env 并填写

在项目目录把 `.env.example` 复制一份改名为 `.env`，填这几项：

```ini
PAYPAL_MODE=sandbox
PAYPAL_CLIENT_ID=你第2步拿到的ClientID
PAYPAL_CLIENT_SECRET=你第2步拿到的Secret
PUBLIC_BASE_URL=https://你的穿透地址
# PAYPAL_WEBHOOK_ID 先留空，第5步拿到后再填
PAYPAL_WEBHOOK_ID=
```

### 第 5 步：添加 Webhook 并拿 Webhook ID

1. 保持**内网穿透开着**、**服务跑着**（这样 PayPal 才能验证到您的回调地址）。
2. 回到 Developer Dashboard → 您的 App → **Webhooks** → **Add Webhook**。
3. Webhook URL 填：`https://你的穿透地址/subscriptions/paypal/webhook`
4. 勾选事件 **PAYMENT.CAPTURE.COMPLETED**，保存。
5. 保存后页面显示 **Webhook ID**，复制填回 `.env` 的 `PAYPAL_WEBHOOK_ID`。

### 第 6 步：重启服务并测试

```bash
cd saas-demo
# 双击 start.bat（或下面命令），会自动读取 .env
.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

浏览器打开网站 → 登录 → **订阅「专业版」（$99）**：

> 注意：沙盒测试请选「专业版」。免费版是 ¥0，PayPal 不接受 0 元订单。

然后会跳转到 PayPal 沙盒收银台 → 用**买家测试账号**登录并点付款 → 自动跳回您的网站显示「支付成功」→ 配额到账。

---

## 三、验证清单（做完逐项确认）

- [ ] 订阅时不再走本地 mock，而是跳转到 `www.sandbox.paypal.com` 收银台
- [ ] 用买家测试账号付款成功，跳回网站显示「支付成功，配额已发放」
- [ ] 网站「当前套餐与配额」显示 pro 套餐、配额 100
- [ ] PayPal Dashboard → Webhooks 事件记录里能看到 `PAYMENT.CAPTURE.COMPLETED`（且验证状态 SUCCESS）
- [ ] 同一订单重复回调不会重复发额（幂等）

---

## 四、常见问题

**Q：忘了切 `.env`，还是走 mock？**
A：确认 `.env` 里 `PAYPAL_MODE=sandbox` 且已保存，重启服务后再试。可在日志里看到下单返回的是 PayPal 链接。

**Q：创建订单报 502「PayPal 创建订单失败」？**
A：多半是 Client ID/Secret 填错，或用了免费版（0 元）套餐。检查 `.env` 凭证、改用专业版。

**Q：webhook 验签失败（401）？**
A：`PAYPAL_WEBHOOK_ID` 没填对，或 webhook 是另一个 App 的。核对第 5 步的 ID。

**Q：不想用内网穿透？**
A：可以。那就先「部署到公网」（把网站放到云上），拿到正式域名后，把 `PUBLIC_BASE_URL` 换成正式域名，webhook URL 也换成正式域名。这条路更接近真实上线，我们可以下一步做。
