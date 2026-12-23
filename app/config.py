"""集中管理配置项。

配置优先级：代码内默认值 < .env 文件 < 系统环境变量。
所有配置项都有合理默认值，零配置即可本地运行；不包含任何密钥。
"""
import os

from dotenv import load_dotenv

# 自动加载项目根目录的 .env 文件（若存在）
load_dotenv()


def _int_env(name: str, default: int, *, minimum: int = 1) -> int:
    """读取整数环境变量；缺失或非法时回退默认值，并保证不小于 minimum。"""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


class Settings:
    # ---- 数据库（仅用于按 IP 的限流计数）----
    DATABASE_URL: str = os.getenv("DATABASE_URL", "sqlite:///./data.db")

    # ---- 上传与处理限制 ----
    # 单个文件大小上限（MB）
    MAX_UPLOAD_MB: int = _int_env("MAX_UPLOAD_MB", 25, minimum=1)
    # 单张图片像素总数上限（防「压缩炸弹」：小文件解压成超大位图）
    MAX_PIXELS: int = _int_env("MAX_PIXELS", 50_000_000, minimum=1_000_000)
    # 允许请求的最大缩放宽度
    MAX_WIDTH_LIMIT: int = 16_384

    # ---- 防滥用 ----
    # 每个 IP 每分钟最多处理的图片数；设为 0 表示关闭限流
    RATE_LIMIT_PER_MINUTE: int = _int_env("RATE_LIMIT_PER_MINUTE", 60, minimum=0)
    # 单个 worker 同时处理的图片数（控制 CPU / 内存峰值）
    MAX_CONCURRENCY: int = _int_env("MAX_CONCURRENCY", 2, minimum=1)

    @property
    def MAX_UPLOAD_BYTES(self) -> int:
        return self.MAX_UPLOAD_MB * 1024 * 1024


settings = Settings()
