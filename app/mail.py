"""邮件发送：邮箱验证码 / 密码重置码。

开发模式（MAIL_MODE=dev，默认）：不真发邮件，把验证码打印到服务端日志，
并作为返回值传回（便于本地演示完整流程，也方便前端直接显示）。
生产模式（MAIL_MODE=smtp）：用 SMTP 真实发送邮件，需配置 SMTP_* 环境变量。
"""
import logging
import smtplib
from email.mime.text import MIMEText

from .config import settings

logger = logging.getLogger("uvicorn.error")


def send_code_email(email: str, code: str, purpose: str) -> str | None:
    """发送验证码邮件。

    返回：dev 模式下返回验证码（供开发测试）；smtp 模式返回 None。
    """
    if settings.MAIL_MODE == "smtp":
        _send_smtp(email, code, purpose)
        return None
    # 开发模式：打印日志 + 返回验证码
    logger.info(f"[DEV 邮件] 验证码 {code} → {email}（用途：{purpose}）")
    return code


def _send_smtp(email: str, code: str, purpose: str) -> None:
    """用 SMTP 真实发送验证码邮件（预留，生产配置 SMTP_* 后启用）。"""
    subject = "注册验证码" if purpose == "register" else "密码重置验证码"
    body = f"您的验证码是：{code}，10 分钟内有效。请勿泄露给他人。"
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = subject
    msg["From"] = settings.SMTP_FROM
    msg["To"] = email

    with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=15) as s:
        s.starttls()
        s.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
        s.sendmail(settings.SMTP_FROM, [email], msg.as_string())
