"""集中管理配置项。

配置优先级：代码内默认值 < .env 文件 < 系统环境变量。
所有配置项都有合理默认值，零配置即可本地运行；不包含任何密钥。

商业化相关配置（免费额度 / Pro 权益 / PayPal 收款）也在本文件集中管理，
上线前请至少把 PRO_PAYPAL_LINK 改成自己的 PayPal.Me 收款链接。
"""
import os
from urllib.parse import urlparse

from dotenv import load_dotenv

# 自动加载项目根目录的 .env 文件（若存在）
load_dotenv()

# 默认的 PayPal 收款链接是占位地址（yourname），上线前务必替换成自己的 PayPal.Me 用户名
DEFAULT_PAYPAL_LINK = "https://www.paypal.com/paypalme/yourname"


def _int_env(
    name: str,
    default: int,
    *,
    minimum: int = 1,
    maximum: int | None = None,
) -> int:
    """读取整数环境变量；缺失或非法时回退默认值，并限制在 [minimum, maximum] 内。"""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    if value < minimum:
        value = minimum
    if maximum is not None and value > maximum:
        value = maximum
    return value


def _float_env(
    name: str,
    default: float,
    *,
    minimum: float = 0.0,
    maximum: float | None = None,
) -> float:
    """读取浮点环境变量；缺失或非法时回退默认值，并限制在 [minimum, maximum] 内。"""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    if value < minimum:
        value = minimum
    if maximum is not None and value > maximum:
        value = maximum
    return value


def _str_env(name: str, default: str = "") -> str:
    """读取非空字符串环境变量；缺失或空白时回退默认值。"""
    raw = os.getenv(name)
    if raw is None:
        return default
    value = raw.strip()
    return value or default


def _url_env(name: str, default: str) -> str:
    """读取 http/https 链接；非法链接（如 javascript:）回退默认值。"""
    value = _str_env(name, default)
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return default
    return value


class Settings:
    # ---- 数据库（限流 / 每日免费额度 / 激活码 / Pro 激活状态）----
    DATABASE_URL: str = os.getenv("DATABASE_URL", "sqlite:///./data.db")

    # ---- 上传与处理限制 ----
    # 单个文件大小上限（MB）
    MAX_UPLOAD_MB: int = _int_env("MAX_UPLOAD_MB", 25, minimum=1)
    # 免费用户单张图片像素总数上限（防「压缩炸弹」：小文件解压成超大位图）
    MAX_PIXELS: int = _int_env("MAX_PIXELS", 50_000_000, minimum=1_000_000)
    # Pro 用户单张图片像素总数上限（默认 1 亿像素；不会低于免费上限）
    PRO_MAX_PIXELS: int = max(
        _int_env("PRO_MAX_PIXELS", 100_000_000, minimum=1_000_000),
        MAX_PIXELS,
    )
    # 允许请求的最大缩放宽度
    MAX_WIDTH_LIMIT: int = 16_384

    # ---- 防滥用 ----
    # 每个 IP 每分钟最多处理的图片数；设为 0 表示关闭限流
    RATE_LIMIT_PER_MINUTE: int = _int_env("RATE_LIMIT_PER_MINUTE", 60, minimum=0)
    # 每个 IP 每分钟最多尝试激活的次数（防暴力猜码）；设为 0 关闭
    ACTIVATION_RATE_LIMIT_PER_MINUTE: int = _int_env(
        "ACTIVATION_RATE_LIMIT_PER_MINUTE", 20, minimum=0
    )
    # 单个 worker 同时处理的图片数（控制 CPU / 内存峰值）
    MAX_CONCURRENCY: int = _int_env("MAX_CONCURRENCY", 2, minimum=1)

    # ---- 免费额度与 Pro 权益 ----
    # 每个 IP 每天免费处理的图片张数；设为 0 表示没有免费额度（仅 Pro 可用）
    FREE_DAILY_LIMIT: int = _int_env("FREE_DAILY_LIMIT", 10, minimum=0)
    # 免费用户一次最多选择的图片数（前端批量限制；后端由每日额度兜底）
    FREE_BATCH_LIMIT: int = _int_env("FREE_BATCH_LIMIT", 3, minimum=1)
    # Pro 用户一次最多选择的图片数（不会低于免费限制）
    PRO_BATCH_LIMIT: int = max(
        _int_env("PRO_BATCH_LIMIT", 30, minimum=1),
        FREE_BATCH_LIMIT,
    )
    # 每日额度按哪个时区的自然日重置（固定 UTC 偏移，默认 UTC+8，不依赖 tzdata）
    QUOTA_UTC_OFFSET_HOURS: int = _int_env(
        "QUOTA_UTC_OFFSET_HOURS", 8, minimum=-12, maximum=14
    )

    # ---- 智能压缩（自动质量 / 目标大小）----
    # 自动模式（quality_mode=auto）下，无 target_kb 时允许的最低画质（1-100）
    AUTO_QUALITY_FLOOR: int = _int_env("AUTO_QUALITY_FLOOR", 45, minimum=1, maximum=100)
    # 自动模式下，从高质量向低质量二分查找的起始上限（1-100）
    AUTO_QUALITY_CEIL: int = _int_env("AUTO_QUALITY_CEIL", 90, minimum=1, maximum=100)
    # 单张图片目标体积上限（KB）；超过该值时接口返回 422
    MAX_TARGET_KB: int = _int_env("MAX_TARGET_KB", 50_000, minimum=16)

    # ---- Pro 开发者 API ----
    # 每个 API Key 每分钟最多调用次数；设为 0 表示关闭该限流
    API_RATE_LIMIT_PER_MINUTE: int = _int_env("API_RATE_LIMIT_PER_MINUTE", 60, minimum=0)
    # 是否开启 Pro 开发者 API（需要 Pro 激活后生成 API Key 才能调用）
    API_ENABLED: bool = os.getenv("API_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")

    # ---- 输入格式（可选依赖）----
    # 输入格式白名单（逗号分隔），默认内置 ICO 与 AVIF；HEIC 等需要安装可选依赖后开启
    INPUT_FORMATS: str = _str_env(
        "INPUT_FORMATS", "JPEG,MPO,PNG,WEBP,AVIF,GIF,BMP,TIFF,ICO"
    )

    # ---- 水印 / 白底图（Pro 增值能力）----
    # 允许的最大文字水印长度（字符）
    WATERMARK_TEXT_MAX: int = _int_env("WATERMARK_TEXT_MAX", 40, minimum=1, maximum=200)
    # 水印透明度下限（百分比）；越高越不透明
    WATERMARK_OPACITY_MIN: int = _int_env("WATERMARK_OPACITY_MIN", 10, minimum=1, maximum=100)
    # 水印字号相对图片短边的比例下限 / 上限（百分比）
    WATERMARK_SIZE_MIN: int = _int_env("WATERMARK_SIZE_MIN", 2, minimum=1, maximum=50)
    WATERMARK_SIZE_MAX: int = _int_env("WATERMARK_SIZE_MAX", 20, minimum=1, maximum=80)
    # 水印字体文件（TTF/TTC/OTF）。留空时自动探测系统中文字体；都没有时回退 Pillow 内置字体
    WATERMARK_FONT: str = _str_env("WATERMARK_FONT", "")

    # ---- 压缩统计（「累计省了多少 MB」）----
    # 是否启用服务端统计（统计接口不可用时前端仍会降级为浏览器本地累计）
    STATS_ENABLED: bool = os.getenv("STATS_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")

    # ---- Pro 定价与收款 ----
    PRO_MONTHLY_PRICE: str = _str_env("PRO_MONTHLY_PRICE", "$4.99")
    PRO_LIFETIME_PRICE: str = _str_env("PRO_LIFETIME_PRICE", "$29")
    # 月付激活码兑换后解锁 Pro 的天数（到期后自动回到免费额度）
    PRO_MONTHLY_DAYS: int = _int_env("PRO_MONTHLY_DAYS", 30, minimum=1)
    # PayPal 收款链接（月付按钮使用；也是终身按钮的默认回退）
    PRO_PAYPAL_LINK: str = _url_env("PRO_PAYPAL_LINK", DEFAULT_PAYPAL_LINK)
    # 终身方案可单独配置收款链接；不配置则复用 PRO_PAYPAL_LINK
    PRO_PAYPAL_LIFETIME_LINK: str = _url_env(
        "PRO_PAYPAL_LIFETIME_LINK", PRO_PAYPAL_LINK
    )
    # 付款后联系方式（邮箱 / Telegram / 微信号等，展示在升级弹窗里）
    PRO_CONTACT: str = _str_env("PRO_CONTACT", "")

    @property
    def MAX_UPLOAD_BYTES(self) -> int:
        return self.MAX_UPLOAD_MB * 1024 * 1024

    @property
    def input_formats(self) -> set[str]:
        """解析后的输入格式白名单（大写集合）。"""
        return {item.strip().upper() for item in self.INPUT_FORMATS.split(",") if item.strip()}


settings = Settings()
