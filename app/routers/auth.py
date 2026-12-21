"""认证路由：发送验证码 / 注册 / 登录 / 找回密码 / 重置密码 / 获取当前用户。"""
import random
import re
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from ..database import get_db
from ..deps import get_current_user
from ..mail import send_code_email
from ..models import User, VerificationCode, utcnow
from ..schemas import (
    ForgotPasswordIn,
    LoginIn,
    RegisterIn,
    ResetPasswordIn,
    SendCodeIn,
    TokenOut,
    UserOut,
)
from ..security import create_access_token, hash_password, verify_password

router = APIRouter(prefix="/auth", tags=["认证"])

# 邮箱格式校验（主流格式；真实性靠验证码发到邮箱来确认）
EMAIL_RE = re.compile(r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$")
CODE_TTL = timedelta(minutes=10)


def normalize_email(email: str) -> str:
    """统一小写、去首尾空格，避免同一邮箱因大小写/空格被重复注册。"""
    return email.strip().lower()


def _check_email_format(email: str) -> None:
    if not EMAIL_RE.match(email):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="邮箱格式不正确")


def _new_code(db: Session, email: str, purpose: str) -> str:
    """生成 6 位验证码，作废该邮箱同用途的旧码，写入新码。"""
    db.query(VerificationCode).filter(
        VerificationCode.email == email, VerificationCode.purpose == purpose
    ).delete()
    code = f"{random.randint(0, 999999):06d}"
    vc = VerificationCode(
        email=email,
        code=code,
        purpose=purpose,
        expires_at=utcnow() + CODE_TTL,
        used=False,
    )
    db.add(vc)
    db.commit()
    return code


def _verify_code(db: Session, email: str, code: str, purpose: str) -> None:
    """校验验证码（匹配 + 未过期 + 未使用），通过则标记已使用。"""
    vc = (
        db.query(VerificationCode)
        .filter(
            VerificationCode.email == email,
            VerificationCode.purpose == purpose,
            VerificationCode.used == False,  # noqa: E712
        )
        .order_by(VerificationCode.id.desc())
        .first()
    )
    if vc is None or vc.code != code:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="验证码错误")
    if vc.expires_at < utcnow():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="验证码已过期，请重新获取")
    vc.used = True
    db.commit()


@router.post("/send-code")
def send_code(data: SendCodeIn, db: Session = Depends(get_db)):
    """发送验证码（注册 / 找回密码共用）。"""
    email = normalize_email(data.email)
    _check_email_format(email)

    if data.purpose == "register":
        if db.query(User).filter(User.email == email).first():
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="该邮箱已注册")
    elif data.purpose == "reset_password":
        if not db.query(User).filter(User.email == email).first():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="该邮箱尚未注册")
    else:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="无效的用途")

    code = _new_code(db, email, data.purpose)
    dev_code = send_code_email(email, code, data.purpose)
    resp = {"message": "验证码已发送", "email": email}
    if dev_code:
        resp["dev_code"] = dev_code  # 仅开发模式返回，便于测试
    return resp


@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def register(data: RegisterIn, db: Session = Depends(get_db)):
    """注册：校验邮箱格式 + 验证码 + 去重，通过后创建用户。"""
    email = normalize_email(data.email)
    _check_email_format(email)

    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="该邮箱已注册")

    _verify_code(db, email, data.code, "register")

    user = User(email=email, password_hash=hash_password(data.password))
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@router.post("/login", response_model=TokenOut)
def login(data: LoginIn, db: Session = Depends(get_db)):
    """登录：邮箱归一化后校验密码，签发 JWT。"""
    email = normalize_email(data.email)
    user = db.query(User).filter(User.email == email).first()
    # 不区分「用户不存在」与「密码错误」，避免泄露用户是否存在
    if user is None or not verify_password(data.password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="邮箱或密码错误")
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="账号已禁用")
    return TokenOut(access_token=create_access_token(user.id))


@router.post("/forgot-password")
def forgot_password(data: ForgotPasswordIn, db: Session = Depends(get_db)):
    """找回密码：发送重置验证码。"""
    email = normalize_email(data.email)
    _check_email_format(email)
    if not db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="该邮箱尚未注册")
    code = _new_code(db, email, "reset_password")
    dev_code = send_code_email(email, code, "reset_password")
    resp = {"message": "重置验证码已发送", "email": email}
    if dev_code:
        resp["dev_code"] = dev_code
    return resp


@router.post("/reset-password")
def reset_password(data: ResetPasswordIn, db: Session = Depends(get_db)):
    """重置密码：校验验证码后更新密码。"""
    email = normalize_email(data.email)
    _check_email_format(email)
    user = db.query(User).filter(User.email == email).first()
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="该邮箱尚未注册")
    _verify_code(db, email, data.code, "reset_password")
    user.password_hash = hash_password(data.new_password)
    db.commit()
    return {"message": "密码已重置，请用新密码登录"}


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)):
    """受保护接口：验证 token 有效后返回当前用户。"""
    return user
