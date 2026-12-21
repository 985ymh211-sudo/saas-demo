"""集中管理配置项。

配置三态（来自「SaaS 全栈平台架构师」技能）：
    代码内默认值  <  .env 文件  <  系统环境变量

本演示只读环境变量（可配合 .env），未设置时用默认值，保证零配置即可跑通。
"""
import os

from dotenv import load_dotenv

# 自动加载项目根目录的 .env 文件（若存在），便于本地配置 PayPal 等敏感项
load_dotenv()


class Settings:
    # ---- JWT（认证） ----
    # 演示项目固定密钥：多实例部署时，各实例的环境变量可能不一致，
    # 会导致「A 实例签发的 token 到 B 实例验不过」。固定成同一个值即可规避。
    # 生产环境务必改回环境变量/密钥管理，并换非对称 RS256。
    JWT_SECRET: str = "saas-demo-fixed-jwt-secret-7f3e9c2b8a"
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "30"))

    # ---- 数据库 ----
    # 本地演示用 SQLite（零安装）；生产改 PostgreSQL，模型代码无需改动
    DATABASE_URL: str = os.getenv("DATABASE_URL", "sqlite:///./saas.db")

    # ---- webhook 验签密钥（mock 模式用） ----
    # 模拟支付网关与后端共用，用于 HMAC-SHA256 签名校验
    WEBHOOK_SECRET: str = os.getenv("WEBHOOK_SECRET", "webhook-secret-for-demo")

    # ---- PayPal 真实支付（沙盒可免费测试） ----
    # 模式：mock=本地模拟；sandbox=PayPal 沙盒（默认）；live=生产
    # 沙盒凭证作为默认值兜底（确保云端部署后无需 .env 也能用）；生产换环境变量
    PAYPAL_MODE: str = os.getenv("PAYPAL_MODE", "sandbox")
    PAYPAL_CLIENT_ID: str = os.getenv(
        "PAYPAL_CLIENT_ID", "BAAHlkL3acR9OjFKRe7cJKNna4CpWH3MUHpG-pOYCgUP-bvyOzDApw-rWdAmV-9a4PpMd7CtBA5PVQT1jg"
    )
    PAYPAL_CLIENT_SECRET: str = os.getenv(
        "PAYPAL_CLIENT_SECRET",
        "ED_jIuFRyNAZq8ou0q_DtCMQ1qqjupceYX-lyGdQmiv1erl8tUpjxxMtfR9FUuJfBkiHGkL7stfmebTq",
    )
    # 在 PayPal 开发者后台添加 Webhook 后拿到的 ID（用于验签）
    PAYPAL_WEBHOOK_ID: str = os.getenv("PAYPAL_WEBHOOK_ID", "")
    # 公网回调地址（沙盒模式下 PayPal 回调/webhook 用它），例如 https://xxx.ngrok-free.app
    PUBLIC_BASE_URL: str = os.getenv("PUBLIC_BASE_URL", "http://127.0.0.1:8000")

    # ---- 邮件（邮箱验证码 / 找回密码） ----
    # 模式：dev=开发模式（验证码打印日志并返回，不真发邮件，默认）；smtp=真实发邮件
    MAIL_MODE: str = os.getenv("MAIL_MODE", "dev")
    SMTP_HOST: str = os.getenv("SMTP_HOST", "")
    SMTP_PORT: int = int(os.getenv("SMTP_PORT", "587"))
    SMTP_USER: str = os.getenv("SMTP_USER", "")
    SMTP_PASSWORD: str = os.getenv("SMTP_PASSWORD", "")
    SMTP_FROM: str = os.getenv("SMTP_FROM", "")


settings = Settings()
