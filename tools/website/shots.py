"""Capture the presentation screens from an isolated local demonstration.

    uv run --group e2e python -I tools/website/shots.py http://127.0.0.1:PORT

Start the server on a fresh database populated by manage.py seed_demo without
--announce-accounts. Pass its generated DEMO_PASSWORD in the environment. This tool
requires Playwright Chromium and cwebp from libwebp. The example IDs refer to the
fresh seed, and the visible study codes and records must match before capture.
Review each WebP against the overview's captions and alt text before publishing.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "website" / "assets" / "shots"
DESKTOP = {"width": 1440, "height": 960}
PHONE = {"width": 390, "height": 844}

# Account, path, viewport and the records expected on the fresh seed.
SHOTS = {
    "reconciliation": (
        "demo_client_services",
        "/specimens/visit/6/",
        DESKTOP,
        ("AURORA-01", "MAN-AUR-006", "AUR-006-A", "AUR-006-B", "AUR-006-X", "Within visit window"),
    ),
    "dispatch": (
        "demo_client_site",
        "/portal/research/visits/9/",
        PHONE,
        ("AURORA-01", "Record dispatch", "A-005", "Expected containers"),
    ),
    "review": (
        "demo_reviewer",
        "/results/7/",
        DESKTOP,
        ("AURORA-01", "AUR-004-A", "Awaiting review"),
    ),
    "transfer": (
        "demo_data_manager",
        "/transfers/2/",
        DESKTOP,
        ("ORBIT-02", "TR-000002.csv", "ORB-011-A", "Handoff recorded"),
    ),
}


def capture(browser, base, password, scratch, name, account, path, viewport, records):
    scale = 2 if name in {"reconciliation", "dispatch"} else 1
    context = browser.new_context(
        viewport=viewport,
        device_scale_factor=scale,
        reduced_motion="reduce",
        locale="en-US",
    )
    context.route(
        "**/*",
        lambda route: (
            route.continue_() if route.request.url.startswith(base + "/") else route.abort()
        ),
    )
    page = context.new_page()
    page.goto(base + "/accounts/login/")
    page.locator('input[name="login"]').fill(account)
    page.locator('input[name="password"]').fill(password)
    page.get_by_role("button", name="Sign in", exact=True).click()
    page.wait_for_load_state("networkidle")
    if "/accounts/login/" in page.url:
        sys.exit(f"Could not sign in as {account}. Check the local demo and DEMO_PASSWORD.")
    for scheme in ("light", "dark"):
        page.emulate_media(color_scheme=scheme)
        response = page.goto(base + path, wait_until="networkidle")
        page.evaluate("document.fonts.ready")
        body = page.locator("body").inner_text()
        if (
            not response.ok
            or page.url != base + path
            or not all(label in body for label in records)
            or password in body
        ):
            sys.exit(f"{path} does not match the expected demonstration screen. Check the seed.")
        suffix = "-dark" if scheme == "dark" else ""
        for size in [1, 2] if name == "reconciliation" else [scale]:
            stem = f"{name}{suffix}-{viewport['width'] * size}"
            png, webp = scratch / f"{stem}.png", scratch / f"{stem}.webp"
            page.screenshot(path=png, scale="css" if size == 1 else "device")
            subprocess.run(
                ["cwebp", "-quiet", "-q", "85", "-m", "6", str(png), "-o", str(webp)],
                check=True,
            )
    context.close()


def main():
    base = sys.argv[1].rstrip("/") if len(sys.argv) == 2 else ""
    if not re.fullmatch(r"http://(127\.0\.0\.1|localhost):[0-9]+", base) or not os.getenv(
        "DEMO_PASSWORD"
    ):
        sys.exit(__doc__)
    if not shutil.which("cwebp"):
        sys.exit("Install cwebp from libwebp to write the presentation screenshots.")
    with sync_playwright() as playwright, tempfile.TemporaryDirectory() as temp:
        scratch = Path(temp)
        browser = playwright.chromium.launch()
        for name, options in SHOTS.items():
            capture(browser, base, os.environ["DEMO_PASSWORD"], scratch, name, *options)
        browser.close()
        # Only replace the public files after all screens pass the seed checks.
        OUT.mkdir(parents=True, exist_ok=True)
        for webp in sorted(scratch.glob("*.webp")):
            shutil.copyfile(webp, OUT / webp.name)
            print((OUT / webp.name).relative_to(ROOT))


if __name__ == "__main__":
    main()
