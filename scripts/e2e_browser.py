"""浏览器端到端测试（可选）：真实 Chrome 跑完整用户流程与商业闭环。

用法：
    pip install playwright
    python scripts/e2e_browser.py

脚本会自动：
    1. 在空闲端口启动一个临时服务（独立临时数据库、关闭限流、免费额度设为 4 张）
    2. 生成一个终身 Pro 激活码
    3. 用本机 Chrome 完成：
       深色 / 浅色主题切换 → 中英双语切换 → 选图（免费批量限制 3 张）→ 压缩
       → 对比滑杆 → ZIP / 单张下载 → 改宽度重跑 → 额度用尽触发 402 升级弹窗
       → 错误激活码被拒绝 → 正确激活码解锁 Pro → 自动继续处理
       → Pro 状态与批量上限解锁 → 智能压缩 → Pro 水印 / 白底 → 累计节省统计
    4. 检查页面无 JS 报错，最后关闭服务并清理临时文件
"""
from __future__ import annotations

import io
import json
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


def generate_code(env: dict[str, str]) -> str:
    """用本地脚本在同一个临时数据库里生成一个终身激活码。"""
    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "generate_codes.py"),
            "-n",
            "1",
            "--plan",
            "lifetime",
            "--json",
        ],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"生成激活码失败：{proc.stderr or proc.stdout}")
    return json.loads(proc.stdout)["codes"][0]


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

    # 4) 第 4 张：免费版一次最多 3 张，用于验证限制与 Pro 解锁
    img4 = Image.new("RGB", (120, 80), (30, 144, 255))
    p4 = folder / "extra.png"
    img4.save(p4, "PNG")

    return [str(p1), str(p2), str(p3), str(p4)]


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
        "ACTIVATION_RATE_LIMIT_PER_MINUTE": "0",
        "FREE_DAILY_LIMIT": "4",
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
        valid_code = generate_code(env)

        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(channel="chrome", headless=True)
            except Exception:
                browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1280, "height": 1000}, accept_downloads=True)
            page = context.new_page()
            page.set_default_timeout(15000)
            page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))

            def on_console(msg):
                if msg.type != "error":
                    return
                text = msg.text
                # 402 / 400 是流程中预期会出现的业务响应，浏览器会记录一条资源加载错误，忽略即可
                if "Failed to load resource" in text and ("402" in text or "400" in text):
                    return
                errors.append(f"console.error: {text}")

            page.on("console", on_console)

            page.goto(base + "/", wait_until="load")
            assert page.title().startswith("图片压缩工具")
            assert page.locator("#processBtn").is_disabled()

            # 深色 / 浅色主题切换，并写入 localStorage 影响后续访问
            assert page.evaluate("document.documentElement.getAttribute('data-theme')") in ("light", "dark")
            before_theme = page.evaluate("document.documentElement.getAttribute('data-theme')")
            page.click("#themeToggle")
            after_theme = page.evaluate("document.documentElement.getAttribute('data-theme')")
            assert after_theme != before_theme, (before_theme, after_theme)
            assert page.evaluate("localStorage.getItem('imgtool.theme')") == after_theme

            # 中英双语切换：界面、动态生成的额度文案、Pro 工具文案一起切换
            assert "今日免费剩余" in page.locator("#quotaBadge").inner_text()
            page.click("#langToggle")
            assert page.evaluate("document.documentElement.lang") == "en"
            assert "Shrink images" in page.locator("h1").inner_text()
            assert "Free left today" in page.locator("#quotaBadge").inner_text()
            assert "Watermark text" in page.locator("#proTools").inner_text()
            page.click("#langToggle")
            assert page.evaluate("document.documentElement.lang") == "zh-CN"
            assert "今日免费剩余" in page.locator("#quotaBadge").inner_text()
            assert "水印文字" in page.locator("#proTools").inner_text()

            # 未解锁 Pro 时，Pro 电商工具处于锁定态；点击锁定控件会弹出升级弹窗
            assert page.locator("#proLockRow").is_visible()
            assert page.locator("#whiteBgToggle").is_disabled()
            page.click("#proToolsUpgrade")
            page.wait_for_selector("#proModal:not([hidden])")
            assert page.locator("#proUpgrade").is_visible()
            assert "电商主图工具" in page.locator("#proLead").inner_text()
            page.keyboard.press("Escape")
            page.wait_for_selector("#proModal", state="hidden")

            # 顶部额度显示：今日免费剩余 4 张
            page.wait_for_selector("#quotaText:has-text('4')", timeout=10000)
            quota_text = page.locator("#quotaBadge").inner_text()
            assert "今日免费剩余" in quota_text and "4" in quota_text, quota_text
            assert "免费每次最多 3 张" in page.locator("#dropMeta").inner_text()

            # 免费版一次最多选 3 张：传 4 张只接受前 3 张并提示
            page.set_input_files("#fileInput", files)
            page.wait_for_selector(".file-row")
            assert page.locator(".file-row").count() == 3
            page.wait_for_selector("#toast.show")
            assert "免费版一次最多处理 3 张" in page.locator("#toast").inner_text()

            # 选 PNG 时质量滑块禁用
            page.select_option("#formatSelect", "PNG")
            assert page.locator("#qualityRange").is_disabled()
            page.select_option("#formatSelect", "AUTO")
            assert not page.locator("#qualityRange").is_disabled()

            # 第一轮：免费处理 3 张（剩余 4 → 1）
            page.click("#processBtn")
            page.wait_for_selector(".result-row .badge", timeout=30000)
            page.wait_for_selector("#processBtn:not([disabled])", timeout=30000)
            page.wait_for_timeout(200)
            metas = page.locator(".result-row .result-meta").all_inner_texts()
            assert len(metas) == 3 and all("→" in m for m in metas), metas
            assert any("400×600" in m for m in metas), "EXIF 旋转后的尺寸应为 400×600"
            page.wait_for_selector("#quotaText:has-text('1')", timeout=10000)
            assert "今日免费剩余" in page.locator("#quotaBadge").inner_text()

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

            # 批量下载 ZIP 并校验内容（此时 3 张都已完成）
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

            # 改最大宽度 → 提示设置已变更 → 重跑：剩余 1 张，第 2 张触发 402
            page.fill("#maxWidthInput", "200")
            assert page.locator("#staleHint").is_visible()
            page.click("#processBtn")
            page.wait_for_selector("#proModal:not([hidden])", timeout=30000)
            page.wait_for_selector("#processBtn:not([disabled])", timeout=30000)
            assert page.locator("#proTitle").inner_text() == "今日免费额度已用完"
            assert "4" in page.locator("#proLead").inner_text()
            page.wait_for_selector("#quotaText:has-text('0')", timeout=10000)
            assert page.locator(".result-row").count() == 3
            assert page.locator(".result-row .badge").count() == 1, "额度用尽时应保留已完成的那 1 张"
            assert page.locator(".result-row", has_text="等待处理").count() == 2

            # 升级弹窗：权益、定价、PayPal 收款入口、激活码输入框
            assert page.locator("#proBenefits li").count() >= 3
            assert page.locator("#priceMonthly").inner_text() == "$4.99"
            assert page.locator("#priceLifetime").inner_text() == "$29"
            for selector in ("#payMonthly", "#payLifetime"):
                href = page.locator(selector).get_attribute("href") or ""
                assert href.startswith("https://www.paypal.com/"), href
                assert page.locator(selector).get_attribute("target") == "_blank"

            # 错误激活码 → 拒绝并提示，弹窗保持打开
            page.fill("#codeInput", "AAAA-BBBB-CCCC")
            page.click("#activateBtn")
            page.wait_for_selector("#codeMsg:has-text('无效')", timeout=10000)
            assert "激活码" in page.locator("#codeMsg").inner_text()
            assert not page.locator("#proModal").is_hidden()

            # 正确激活码（小写且不带连字符）→ 解锁 Pro → 自动继续处理剩余图片
            page.fill("#codeInput", valid_code.replace("-", "").lower())
            page.click("#activateBtn")
            page.wait_for_selector("#proModal", state="hidden", timeout=15000)
            page.wait_for_selector("#quotaBadge.is-pro", timeout=10000)
            assert "Pro 已解锁" in page.locator("#quotaBadge").inner_text()
            page.locator(".result-row .badge").nth(2).wait_for(timeout=30000)
            page.wait_for_selector("#processBtn:not([disabled])", timeout=30000)
            assert page.locator(".result-row .badge").count() == 3, "激活后应自动继续处理完 3 张"
            assert page.locator(".result-row .result-meta", has_text="200×").count() == 3
            assert "最多 30 张" in page.locator("#dropMeta").inner_text()

            # 点击顶部 Pro 状态可查看当前方案，不显示额度提示
            page.click("#quotaBadge")
            page.wait_for_selector("#proModal:not([hidden])")
            assert page.locator("#proActive").is_visible()
            assert page.locator("#proUpgrade").is_hidden()
            assert "终身 Pro" in page.locator("#proActive").inner_text()
            page.click("#proClose")
            page.wait_for_selector("#proModal", state="hidden")

            # Pro 解锁批量上限：可以一次再选第 4 张（免费版只能 3 张）
            page.set_input_files("#fileInput", files[3])
            page.locator(".file-row").nth(3).wait_for(timeout=10000)
            assert page.locator(".file-row").count() == 4

            # Pro 解锁后：电商主图工具可用，锁定提示消失
            assert page.locator("#proLockRow").is_hidden()
            assert not page.locator("#whiteBgToggle").is_disabled()
            assert not page.locator("#wmTextInput").is_disabled()

            # 智能压缩：开启后自动质量，结果行显示「自动质量」
            page.check("#smartToggle")
            page.fill("#targetKbInput", "30")
            page.click("#processBtn")
            page.wait_for_selector(".result-row .badge:has-text('自动质量')", timeout=30000)
            page.wait_for_selector("#processBtn:not([disabled])", timeout=30000)
            assert page.locator(".result-row .badge:has-text('自动质量')").count() == 4
            assert (page.locator("#quotaBadge").inner_text()).count("Pro") >= 1

            # Pro 电商工具：白底 + 文字水印，结果行标记 + 响应确实改变图片
            page.uncheck("#smartToggle")
            page.check("#whiteBgToggle")
            page.fill("#wmTextInput", "DEMO SHOP")
            page.select_option("#wmPosition", "bottom-right")
            page.select_option("#wmColor", "white")
            page.click("#processBtn")
            page.wait_for_selector(".result-row .badge:has-text('已添加水印')", timeout=30000)
            page.wait_for_selector("#processBtn:not([disabled])", timeout=30000)
            assert page.locator(".result-row .badge:has-text('已添加水印')").count() == 4
            assert page.locator(".result-row .badge:has-text('已垫白底')").count() == 4
            assert page.locator(".result-row .result-meta", has_text="PNG").count() >= 1

            # 累计统计条：服务端按 IP 累计，处理越多张数字越大（并发下精确张数会浮动）
            import re
            page.wait_for_selector("#statsBar:not([hidden])", timeout=10000)
            deadline = time.time() + 10
            stats_text = ""
            while time.time() < deadline:
                stats_text = page.locator("#statsText").inner_text()
                m = re.search(r"累计已压缩\s*(\d+)", stats_text)
                if m and int(m.group(1)) >= 10:
                    break
                page.wait_for_timeout(200)
            assert "累计已压缩" in stats_text and "累计节省" in stats_text, stats_text
            assert int(re.search(r"累计已压缩\s*(\d+)", stats_text).group(1)) >= 10, stats_text

            # 切换到英文后，动态生成的统计文案与结果标签也切换
            page.click("#langToggle")
            assert "images compressed" in page.locator("#statsText").inner_text()
            assert "Watermark applied" in page.locator(".result-row .result-meta").first.inner_text()
            page.click("#langToggle")
            assert "累计已压缩" in page.locator("#statsText").inner_text()

            browser.close()

        assert not errors, f"浏览器报错：{errors}"
        print("E2E OK：免费额度 → 402 升级弹窗 → 错误码拒绝 → 激活 Pro → 自动续处理、批量解锁与智能压缩 全部通过")
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
        tmp.cleanup()


if __name__ == "__main__":
    run()
