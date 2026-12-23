"""浏览器端到端测试（可选）：真实 Chrome 跑完整用户流程。

用法：
    pip install playwright
    python scripts/e2e_browser.py

脚本会自动：
    1. 在空闲端口启动一个临时服务（独立临时数据库、关闭限流）
    2. 用本机 Chrome 完成：选图 → 压缩 → 对比滑杆 → 改宽度重跑 → ZIP 下载校验
    3. 检查页面无 JS 报错，最后关闭服务并清理临时文件
"""
from __future__ import annotations

import io
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for_server(base: str, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(base + "/health", timeout=1) as res:
                if res.status == 200:
                    return
        except OSError:
            time.sleep(0.25)
    raise RuntimeError("服务启动超时")


def make_test_images(folder: Path) -> list[str]:
    # 1) 透明 PNG：圆形渐变，透明区域用于验证 alpha 保留
    w, h = 480, 320
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    px = img.load()
    for x in range(w):
        for y in range(h):
            if (x - w // 2) ** 2 + (y - h // 2) ** 2 < 140 ** 2:
                px[x, y] = (255 - x // 2, 80 + y // 3, 180, 255)
    p1 = folder / "透明圆.png"
    img.save(p1, "PNG")

    # 2) 带 EXIF Orientation=6 的 JPG（应被旋转成 400×600）
    w, h = 600, 400
    img2 = Image.new("RGB", (w, h))
    px = img2.load()
    for x in range(w):
        for y in range(h):
            px[x, y] = ((x * 255) // w, (y * 255) // h, (x + y) % 256)
    exif = Image.Exif()
    exif[274] = 6
    p2 = folder / "exif-rotated.jpg"
    img2.save(p2, "JPEG", quality=92, exif=exif)

    # 3) 普通 PNG（用于批量与 ZIP）
    img3 = Image.new("RGB", (300, 200))
    px = img3.load()
    for x in range(300):
        for y in range(200):
            px[x, y] = (x % 256, y % 256, (x * y) % 256)
    p3 = folder / "gradient.png"
    img3.save(p3, "PNG")

    return [str(p1), str(p2), str(p3)]


def run() -> None:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("需要先安装 playwright：python -m pip install playwright")
        raise SystemExit(1)

    port = free_port()
    base = f"http://127.0.0.1:{port}"
    tmp = tempfile.TemporaryDirectory(prefix="image-tool-e2e-")
    tmp_path = Path(tmp.name)
    env = {
        **os.environ,
        "DATABASE_URL": f"sqlite:///{(tmp_path / 'e2e.db').as_posix()}",
        "RATE_LIMIT_PER_MINUTE": "0",
    }
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    errors: list[str] = []
    try:
        wait_for_server(base)
        files = make_test_images(tmp_path)

        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(channel="chrome", headless=True)
            except Exception:
                browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1280, "height": 1000}, accept_downloads=True)
            page = context.new_page()
            page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
            page.on("console", lambda m: errors.append(f"console.error: {m.text}") if m.type == "error" else None)

            page.goto(base + "/", wait_until="load")
            assert page.title().startswith("图片压缩工具")
            assert page.locator("#processBtn").is_disabled()

            # 选文件
            page.set_input_files("#fileInput", files)
            page.wait_for_selector(".file-row")
            assert page.locator(".file-row").count() == 3

            # 选 PNG 时质量滑块禁用
            page.select_option("#formatSelect", "PNG")
            assert page.locator("#qualityRange").is_disabled()
            page.select_option("#formatSelect", "AUTO")
            assert not page.locator("#qualityRange").is_disabled()

            # 开始压缩
            page.click("#processBtn")
            page.wait_for_selector(".result-row .badge", timeout=30000)
            page.wait_for_selector("#processBtn:not([disabled])", timeout=30000)
            page.wait_for_timeout(200)
            metas = page.locator(".result-row .result-meta").all_inner_texts()
            assert len(metas) == 3 and all("→" in m for m in metas), metas
            assert any("400×600" in m for m in metas), "EXIF 旋转后的尺寸应为 400×600"

            # 对比弹窗：打开 → 拖动滑杆 → Esc 关闭
            page.locator(".result-row button:has-text('对比')").first.click()
            page.wait_for_selector("#compareModal:not([hidden])")
            page.wait_for_timeout(300)
            box = page.locator("#compareStage").bounding_box()
            assert box and box["width"] > 100 and box["height"] > 100, box
            page.mouse.move(box["x"] + box["width"] * 0.5, box["y"] + box["height"] * 0.5)
            page.mouse.down()
            page.mouse.move(box["x"] + box["width"] * 0.2, box["y"] + box["height"] * 0.5, steps=6)
            page.mouse.up()
            assert 5 < float(page.locator("#compareSlider").input_value()) < 45
            page.keyboard.press("Escape")
            assert page.locator("#compareModal").is_hidden()

            # 改最大宽度 → 提示设置已变更 → 重新处理
            page.fill("#maxWidthInput", "200")
            assert page.locator("#staleHint").is_visible()
            page.click("#processBtn")
            page.wait_for_selector("#processBtn:not([disabled])", timeout=30000)
            page.locator(".result-row .result-meta", has_text="200×").first.wait_for(timeout=30000)
            page.wait_for_timeout(200)

            # 批量下载 ZIP 并校验内容
            with page.expect_download(timeout=15000) as download_info:
                page.click("#zipBtn")
            zip_path = tmp_path / "download.zip"
            download_info.value.save_as(str(zip_path))
            with zipfile.ZipFile(zip_path) as zf:
                assert zf.testzip() is None
                names = zf.namelist()
                assert len(names) == 3, names
                for name in names:
                    Image.open(io.BytesIO(zf.read(name))).verify()

            # 单张下载
            with page.expect_download(timeout=10000) as single:
                page.locator(".result-row a:has-text('下载')").first.click()
            assert single.value.suggested_filename == "透明圆.png"

            browser.close()

        assert not errors, f"浏览器报错：{errors}"
        print("E2E OK：选图 → 压缩 → 对比 → 缩放重跑 → ZIP 下载校验 全部通过")
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
        tmp.cleanup()


if __name__ == "__main__":
    run()
