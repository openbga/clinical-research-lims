"""Offline checks for the public Pages build. No browser or network is required."""

import json
import re

import pytest
from PIL import Image

from tools.website import build as site

PUBLIC = "https://openbga.github.io/clinical-research-lims/"
REPOSITORY = "https://github.com/openbga/clinical-research-lims"
DEMO = "https://openbga-clinical-research-lims.onrender.com/"


def test_public_pages_share_the_app_brand_and_link_to_the_demo(tmp_path):
    out = site.build(tmp_path / "pages")
    overview = (out / "index.html").read_text()
    roadmap = (out / "roadmap/index.html").read_text()
    for page, path in ((overview, ""), (roadmap, "roadmap/")):
        assert f'<link rel="canonical" href="{PUBLIC}{path}">' in page
        assert f'<meta property="og:url" content="{PUBLIC}{path}">' in page
        assert "<!-- roadmap:" not in page
        assert page.count("<h1 ") == 1
        assert page.count("https://plausible.io/js/") == 1
        for doc in re.findall(rf'href="{REPOSITORY}/blob/main/([^"#]+)', page):
            assert (site.ROOT / doc).is_file(), doc
    assert f'href="{DEMO}"' in overview
    assert f'href="{REPOSITORY}/blob/main/docs/roadmap.md"' in roadmap
    application = json.loads(
        re.search(r'<script type="application/ld\+json">(.+?)</script>', overview, re.S)[1]
    )
    assert application["name"] == "OpenBGA Clinical Research LIMS"
    assert application["url"] == PUBLIC
    assert application["sameAs"] == REPOSITORY
    assert application["screenshot"].startswith(PUBLIC)
    assert (out / application["screenshot"].removeprefix(PUBLIC)).is_file()
    for original, published in site.SHARED:
        assert (out / published).read_bytes() == (site.ROOT / original).read_bytes()
    with Image.open(out / "assets/og.png") as image:
        assert image.size == (1200, 630)
    for shot in (out / "assets/shots").glob("*.webp"):
        assert f"assets/shots/{shot.name}" in overview
        with Image.open(shot) as image:
            assert image.width == int(shot.stem.rsplit("-", 1)[1])
            image.verify()


def test_public_counter_is_absent_from_the_application():
    sources = [*(site.ROOT / "templates").rglob("*.html"), *(site.ROOT / "static/js").rglob("*.js")]
    assert sources
    for source in sources:
        assert "plausible.io" not in source.read_text(), source


def test_next_links_reach_the_same_brief_and_detailed_roadmap_items():
    markdown = """# Roadmap

See [scope](product.md).

## Built

- **Receipt.** Match a shipment to a visit.

## Next

- **Extra columns.** Describe the `CSV` layout.

### Study closeout

- **Delivers:** review pending items & mark the study closed.

## Later

### Study closeout

A separate process.
"""
    overview = site.render_next("<!-- roadmap:next -->", markdown)
    roadmap = site.render_roadmap((site.SITE / "roadmap/index.html").read_text(), markdown)
    assert re.findall(r'href="roadmap/#([^"]+)"', overview) == ["extra-columns", "study-closeout"]
    for slug in ("receipt", "extra-columns", "study-closeout", "study-closeout-1"):
        assert roadmap.count(f'id="{slug}"') == 1
    assert "<code>CSV</code>" in roadmap
    assert "pending items &amp; mark" in roadmap
    assert f'href="{REPOSITORY}/blob/main/docs/product.md"' in roadmap
    assert 'href="roadmap/#next"' in site.render_next("<!-- roadmap:next -->", "## Next\n- Work")


def test_publish_rejects_an_unrenderable_roadmap_or_broken_local_links(tmp_path):
    with pytest.raises(site.SiteError, match="table"):
        site.parse_roadmap("## Built\n| One | Two |\n| --- | --- |\n| Short |")
    with pytest.raises(site.SiteError, match="not a file"):
        site.link_address("../../outside.md")
    (tmp_path / "index.html").write_text('<a href="#missing">X</a><img srcset="dark.webp 2x">')
    with pytest.raises(site.SiteError) as problem:
        site.check_site(tmp_path)
    assert "#missing" in str(problem.value) and "dark.webp" in str(problem.value)
