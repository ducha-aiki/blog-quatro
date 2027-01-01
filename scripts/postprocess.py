#!/usr/bin/env python3
"""Quarto post-render step for https://blog.dmytro.ai.

Handles SEO, structured data, image optimization attributes, and AI/agent
discoverability that Quarto does not emit natively:
1. Alias redirect stubs: add <meta http-equiv="refresh">, rel="canonical", and <a> fallback.
2. Canonical links & sitemap normalization (/index.html -> /).
3. Open Graph completeness (og:type, og:url, og:locale, article:published_time).
4. JSON-LD structured data (Blog / BlogPosting / ProfilePage / Person).
5. Image SEO & CLS prevention: propagate alt from <figcaption>/listing title,
   inject local image width/height, and add loading="lazy" decoding="async".
6. Agent discoverability: generate llms.txt + llms-full.txt and inject
   <link rel="alternate"> autodiscovery tags.
"""

from html.parser import HTMLParser
import html
import json
import os
import re
import struct
import sys
from pathlib import Path
from urllib.parse import unquote

SITE_URL = "https://blog.dmytro.ai"
SITE_TITLE = "Dmytro's Blog"
SITE_DESCRIPTION = (
    "Computer vision, image matching, deep learning and academic life "
    "— notes by Dmytro Mishkin, PhD."
)

PERSON_SCHEMA = {
    "@type": "Person",
    "@id": "https://dmytro.ai/#person",
    "name": "Dmytro Mishkin",
    "givenName": "Dmytro",
    "familyName": "Mishkin",
    "honorificSuffix": "PhD",
    "alternateName": ["ducha-aiki", "ducha_aiki", "oldufo"],
    "url": "https://dmytro.ai/",
    "image": "https://dmytro.ai/photo.jpg",
    "email": "mailto:ducha.aiki@gmail.com",
    "sameAs": [
        "https://dmytro.ai/",
        "https://scholar.google.com/citations?user=H72QiF0AAAAJ",
        "https://orcid.org/0000-0001-8205-6718",
        "https://github.com/ducha-aiki",
        "https://x.com/ducha_aiki",
        "https://www.linkedin.com/in/dmytromishkin/",
        "https://sigmoid.social/@ducha_aiki",
        "https://www.kaggle.com/oldufo",
        "https://ducha-aiki.github.io/wide-baseline-stereo-blog/",
        "https://cmp.felk.cvut.cz/~mishkdmy/",
    ],
}

OUT_DIR = Path(os.environ.get("QUARTO_PROJECT_OUTPUT_DIR", "docs"))

REDIRECT_RE = re.compile(r"var redirects = (\{.*?\});", re.S)


def site_path(path: Path) -> str:
    """docs/posts/foo.html -> /posts/foo.html"""
    return "/" + path.relative_to(OUT_DIR).as_posix()


def absolute(path: Path) -> str:
    return SITE_URL + site_path(path)


def canonical_url(page: Path) -> str:
    path = site_path(page)
    if path.endswith("/index.html"):
        path = path[: -len("index.html")]
    return SITE_URL + path


def get_image_size(path: Path) -> tuple[int, int] | None:
    """Pure-stdlib image dimensions reader for PNG, GIF, JPEG, and WebP."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if len(data) < 24:
        return None
    # PNG
    if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        return struct.unpack(">II", data[16:24])
    # GIF
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return struct.unpack("<HH", data[6:10])
    # WebP
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        chunk = data[12:16]
        if chunk == b"VP8X" and len(data) >= 30:
            w = 1 + int.from_bytes(data[24:27], "little")
            h = 1 + int.from_bytes(data[27:30], "little")
            return w, h
        if chunk == b"VP8 " and len(data) >= 30:
            w, h = struct.unpack("<HH", data[26:30])
            return w & 0x3FFF, h & 0x3FFF
        if chunk == b"VP8L" and len(data) >= 25:
            b1, b2, b3, b4 = data[21:25]
            w = 1 + (((b2 & 0x3F) << 8) | b1)
            h = 1 + (((b4 & 0x0F) << 10) | (b3 << 2) | ((b2 & 0xC0) >> 6))
            return w, h
    # JPEG
    if data[:2] == b"\xff\xd8":
        i = 2
        n = len(data)
        while i + 9 < n:
            if data[i] != 0xFF:
                i += 1
                continue
            while i < n and data[i] == 0xFF:
                i += 1
            if i >= n:
                break
            marker = data[i]
            i += 1
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                continue
            if i + 2 > n:
                break
            seg_len = struct.unpack(">H", data[i : i + 2])[0]
            if marker in (
                0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
            ):
                if i + 7 <= n:
                    h, w = struct.unpack(">HH", data[i + 3 : i + 7])
                    return w, h
                break
            if seg_len < 2:
                break
            i += seg_len
    return None


def fix_alias_pages() -> int:
    fixed = 0
    for page in OUT_DIR.rglob("*.html"):
        source = page.read_text(encoding="utf-8")
        if "var redirects" not in source or 'http-equiv="refresh"' in source:
            continue
        match = REDIRECT_RE.search(source)
        if not match:
            continue
        try:
            redirects = json.loads(match.group(1))
        except json.JSONDecodeError:
            continue
        relative_target = redirects.get("")
        if not relative_target:
            continue
        resolved = (page.parent / relative_target).resolve()
        try:
            relative_to_root = resolved.relative_to(OUT_DIR.resolve())
        except ValueError:
            continue
        target_url = f"{SITE_URL}/{relative_to_root.as_posix()}"
        escaped = html.escape(target_url, quote=True)
        head_extra = (
            f'  <link rel="canonical" href="{escaped}">\n'
            f'  <meta http-equiv="refresh" content="0; url={escaped}">\n'
        )
        source = source.replace(
            "  <title>Redirect</title>",
            head_extra + "  <title>Redirect</title>",
            1,
        )
        source = source.replace(
            "<body>",
            f'<body>\n  <p>This page has moved to <a href="{escaped}">{escaped}</a>.</p>',
            1,
        )
        page.write_text(source, encoding="utf-8")
        fixed += 1
    return fixed


def normalize_sitemap() -> None:
    sitemap = OUT_DIR / "sitemap.xml"
    if not sitemap.exists():
        return
    source = sitemap.read_text(encoding="utf-8")
    updated = re.sub(r"(<loc>[^<]*?)/index\.html(</loc>)", r"\1/\2", source)
    if updated != source:
        sitemap.write_text(updated, encoding="utf-8")


def extract_meta(source: str) -> dict:
    meta: dict[str, object] = {}
    m = re.search(r"<title>(.*?)</title>", source, re.S)
    raw_title = html.unescape(m.group(1)).strip() if m else ""
    meta["raw_title"] = raw_title
    meta["title"] = re.split(r"\s+[–—]\s+", raw_title)[0].strip() if raw_title else ""

    for name, key in [
        ("description", "description"),
        ("dcterms.date", "date"),
        ("author", "author"),
    ]:
        mm = re.search(
            rf'<meta\s+name="{re.escape(name)}"\s+content="(.*?)"', source, re.S
        )
        meta[key] = html.unescape(mm.group(1)).strip() if mm else ""

    og_img = re.search(r'<meta\s+property="og:image"\s+content="(.*?)"', source, re.S)
    meta["image"] = html.unescape(og_img.group(1)).strip() if og_img else ""

    cats = re.findall(r'<div class="quarto-category">(.*?)</div>', source, re.S)
    meta["categories"] = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip() for c in cats]
    return meta


def enhance_images(page: Path, source: str) -> str:
    """Propagate alt text from figcaptions/listing titles and add width/height/lazy."""
    is_home = page.resolve() == (OUT_DIR / "index.html").resolve()
    is_about = page.resolve() == (OUT_DIR / "about.html").resolve()

    # 1. Propagate <figcaption> text to empty/missing alt on images inside <figure>
    def fill_figure_alt(m: re.Match) -> str:
        fig_html = m.group(0)
        cap_m = re.search(r"<figcaption[^>]*>(.*?)</figcaption>", fig_html, re.S)
        if not cap_m:
            return fig_html
        cap_text = html.unescape(re.sub(r"<[^>]+>", "", cap_m.group(1))).strip()
        cap_text = re.sub(r"\s+", " ", cap_text)
        if not cap_text:
            return fig_html
        escaped_alt = html.escape(cap_text, quote=True)

        def repl_img(im: re.Match) -> str:
            tag = im.group(0)
            if re.search(r'\balt=""', tag):
                return re.sub(r'\balt=""', f'alt="{escaped_alt}"', tag, count=1)
            if not re.search(r"\balt=", tag):
                return tag[:-1] + f' alt="{escaped_alt}">'
            return tag

        return re.sub(r"<img\b[^>]*>", repl_img, fig_html)

    source = re.sub(r"<figure\b.*?</figure>", fill_figure_alt, source, flags=re.S)

    # 2. Propagate listing post title to missing/empty alt on homepage thumbnails
    if is_home:
        def fill_card_alt(m: re.Match) -> str:
            card = m.group(0)
            t_m = re.search(r'<h3[^>]*class="[^"]*listing-title[^"]*"[^>]*>(.*?)</h3>', card, re.S)
            if not t_m:
                return card
            title = html.unescape(re.sub(r"<[^>]+>", "", t_m.group(1))).strip()
            title = re.sub(r"\s+", " ", title)
            if not title:
                return card
            escaped_alt = html.escape(f"Thumbnail for {title}", quote=True)

            def add_alt(im: re.Match) -> str:
                tag = im.group(0)
                if re.search(r'\balt=""', tag):
                    return re.sub(r'\balt=""', f'alt="{escaped_alt}"', tag, count=1)
                if not re.search(r"\balt=", tag):
                    return tag[:-1] + f' alt="{escaped_alt}">'
                return tag

            return re.sub(r"<img\b[^>]*>", add_alt, card, count=1)

        source = re.sub(
            r'<div class="quarto-post\b.*?</h3>',
            fill_card_alt,
            source,
            flags=re.S,
        )

    # 3. Add alt for profile.jpg + width/height/loading on all local images
    def patch_img(m: re.Match) -> str:
        tag = m.group(0)
        src_m = re.search(r'\bsrc="([^"]+)"', tag)
        if not src_m:
            return tag
        src = src_m.group(1)
        if "profile.jpg" in src:
            if re.search(r'\balt=""', tag):
                tag = re.sub(r'\balt=""', 'alt="Portrait of Dmytro Mishkin"', tag, count=1)
            elif not re.search(r"\balt=", tag):
                tag = tag[:-1] + ' alt="Portrait of Dmytro Mishkin">'

        # Add width & height for local images if missing
        if not src.startswith(("http://", "https://", "data:")):
            clean_src = unquote(src.split("?", 1)[0].split("#", 1)[0])
            img_path = (
                (OUT_DIR / clean_src.lstrip("/"))
                if clean_src.startswith("/")
                else (page.parent / clean_src)
            ).resolve()
            if img_path.is_file():
                dims = get_image_size(img_path)
                if dims:
                    w, h = dims
                    if not re.search(r"\bwidth=", tag) and not re.search(r"\bheight=", tag):
                        tag = tag[:-1] + f' width="{w}" height="{h}">'

        # Add loading="lazy" decoding="async" for non-hero images
        if not (is_about and "profile.jpg" in src):
            if not re.search(r"\bloading=", tag):
                tag = tag[:-1] + ' loading="lazy">'
        if not re.search(r"\bdecoding=", tag):
            tag = tag[:-1] + ' decoding="async">'
        return tag

    return re.sub(r"<img\b[^>]*>", patch_img, source)


def build_jsonld(page: Path, meta: dict, posts_info: list[dict]) -> dict:
    url = canonical_url(page)
    rel = site_path(page)

    if rel == "/index.html":
        return {
            "@context": "https://schema.org",
            "@graph": [
                {
                    "@type": "Blog",
                    "@id": f"{SITE_URL}/#blog",
                    "url": f"{SITE_URL}/",
                    "name": SITE_TITLE,
                    "description": meta["description"] or SITE_DESCRIPTION,
                    "inLanguage": "en",
                    "author": {"@id": "https://dmytro.ai/#person"},
                    "blogPost": [
                        {
                            "@type": "BlogPosting",
                            "headline": p["title"],
                            "url": p["url"],
                            "datePublished": p["date"],
                            "description": p["description"],
                        }
                        for p in posts_info
                    ],
                },
                PERSON_SCHEMA,
            ],
        }

    if rel == "/about.html":
        return {
            "@context": "https://schema.org",
            "@graph": [
                {
                    "@type": "ProfilePage",
                    "@id": f"{url}#webpage",
                    "url": url,
                    "name": meta["raw_title"],
                    "inLanguage": "en",
                    "mainEntity": {"@id": "https://dmytro.ai/#person"},
                },
                PERSON_SCHEMA,
            ],
        }

    # Blog post
    node: dict[str, object] = {
        "@type": "BlogPosting",
        "@id": f"{url}#article",
        "headline": meta["title"],
        "description": meta["description"],
        "url": url,
        "mainEntityOfPage": {"@type": "WebPage", "@id": url},
        "inLanguage": "en",
        "author": {"@id": "https://dmytro.ai/#person"},
        "isPartOf": {
            "@type": "Blog",
            "@id": f"{SITE_URL}/#blog",
            "name": SITE_TITLE,
            "url": f"{SITE_URL}/",
        },
    }
    if meta["date"]:
        node["datePublished"] = meta["date"]
    if meta["image"]:
        node["image"] = meta["image"]
    if meta["categories"]:
        node["keywords"] = meta["categories"]

    return {"@context": "https://schema.org", "@graph": [node, PERSON_SCHEMA]}


def enhance_pages(posts_info: list[dict]) -> int:
    updated = 0
    for page in OUT_DIR.rglob("*.html"):
        source = page.read_text(encoding="utf-8")
        if "var redirects" in source or "</head>" not in source:
            continue

        rel = site_path(page)
        url = canonical_url(page)
        meta = extract_meta(source)

        # Normalize Quarto's canonical if it points to /index.html
        source = re.sub(
            r'<link rel="canonical" href="([^"]+)/index\.html">',
            r'<link rel="canonical" href="\1/">',
            source,
        )

        head_injections: list[str] = []
        if 'rel="canonical"' not in source:
            head_injections.append(
                f'<link rel="canonical" href="{html.escape(url, quote=True)}">'
            )
        if f'href="{SITE_URL}/llms.txt"' not in source:
            head_injections.append(
                f'<link rel="alternate" type="text/plain" href="{SITE_URL}/llms.txt" title="LLM summary">'
            )
            head_injections.append(
                f'<link rel="alternate" type="text/markdown" href="{SITE_URL}/llms-full.txt" title="Full blog content for LLMs">'
            )
        if 'property="og:url"' not in source:
            head_injections.append(
                f'<meta property="og:url" content="{html.escape(url, quote=True)}">'
            )
        if 'property="og:locale"' not in source:
            head_injections.append('<meta property="og:locale" content="en_US">')
        if 'property="og:type"' not in source:
            og_type = (
                "article"
                if rel.startswith("/posts/")
                else ("profile" if rel == "/about.html" else "website")
            )
            head_injections.append(f'<meta property="og:type" content="{og_type}">')
            if og_type == "article" and meta["date"]:
                head_injections.append(
                    f'<meta property="article:published_time" content="{html.escape(meta["date"], quote=True)}">'
                )
        if 'application/ld+json' not in source:
            ld = json.dumps(
                build_jsonld(page, meta, posts_info), ensure_ascii=False, indent=2
            )
            head_injections.append(f'<script type="application/ld+json">\n{ld}\n</script>')

        if head_injections:
            block = "\n".join(head_injections) + "\n"
            source = source.replace("</head>", block + "</head>", 1)

        source = enhance_images(page, source)
        page.write_text(source, encoding="utf-8")
        updated += 1
    return updated


class MainMarkdownExtractor(HTMLParser):
    """Extract clean readable Markdown from Quarto's <main id="quarto-document-content">."""

    SKIP_TAGS = {"script", "style", "nav", "header", "button", "svg"}

    def __init__(self) -> None:
        super().__init__()
        self.in_main = False
        self.main_depth = 0
        self.skip_depth = 0
        self.in_pre = False
        self.out: list[str] = []
        self.href_stack: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        d = dict(attrs)
        if tag == "main" and d.get("id") == "quarto-document-content":
            self.in_main = True
            self.main_depth = 1
            return
        if not self.in_main:
            return
        if tag == "main":
            self.main_depth += 1
        if tag in self.SKIP_TAGS or "quarto-title-block" in (d.get("class") or ""):
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        if tag in ("h1", "h2", "h3", "h4"):
            lvl = min(int(tag[1]) + 1, 6)
            self.out.append(f"\n\n{'#' * lvl} ")
        elif tag == "p":
            self.out.append("\n\n")
        elif tag == "li":
            self.out.append("\n- ")
        elif tag == "pre":
            self.in_pre = True
            self.out.append("\n\n```\n")
        elif tag == "a":
            self.href_stack.append(d.get("href") or "")
            self.out.append("[")
        elif tag == "img":
            alt = (d.get("alt") or "").strip()
            if alt:
                self.out.append(f"\n*[Image: {alt}]*\n")

    def handle_endtag(self, tag: str) -> None:
        if not self.in_main:
            return
        if tag == "main":
            self.main_depth -= 1
            if self.main_depth == 0:
                self.in_main = False
            return
        if self.skip_depth:
            if tag in self.SKIP_TAGS or tag == "header":
                self.skip_depth = max(0, self.skip_depth - 1)
            return
        if tag == "pre" and self.in_pre:
            self.in_pre = False
            self.out.append("\n```\n")
        elif tag == "a" and self.href_stack:
            href = self.href_stack.pop()
            if href and href.startswith(("http://", "https://")):
                self.out.append(f"]({href})")
            else:
                self.out.append("]")

    def handle_data(self, data: str) -> None:
        if not self.in_main or self.skip_depth:
            return
        if self.in_pre:
            self.out.append(data)
        else:
            cleaned = re.sub(r"\s+", " ", data)
            self.out.append(cleaned)

    def markdown(self) -> str:
        text = "".join(self.out).replace("\u00a0", " ")
        text = re.sub(r"\[\s*\]", "", text)
        text = "\n".join(line.rstrip() for line in text.splitlines())
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()


def collect_posts() -> list[dict]:
    listings = json.loads((OUT_DIR / "listings.json").read_text(encoding="utf-8"))
    hrefs = [href for listing in listings for href in listing.get("items", [])]
    posts = []
    for href in hrefs:
        page = OUT_DIR / href.lstrip("/")
        if not page.exists():
            continue
        source = page.read_text(encoding="utf-8")
        meta = extract_meta(source)
        posts.append(
            {
                "href": href,
                "url": f"{SITE_URL}{href}",
                "page": page,
                "title": meta["title"],
                "description": meta["description"],
                "date": meta["date"],
                "categories": meta["categories"],
            }
        )
    return posts


def write_llms_files(posts: list[dict]) -> None:
    lines = [
        f"# {SITE_TITLE}",
        "",
        f"> {SITE_DESCRIPTION}",
        "",
        "Written by Dmytro Mishkin, PhD — computer vision researcher and consultant",
        "(currently not taking consulting projects), maintainer of Kornia.",
        "",
        "- Contact: ducha.aiki@gmail.com",
        "- Homepage & full CV: https://dmytro.ai/ (LLM summary: https://dmytro.ai/llms.txt)",
        f"- Full blog text (Markdown): {SITE_URL}/llms-full.txt",
        f"- RSS feed: {SITE_URL}/index.xml",
        "",
        "## Posts",
        "",
    ]

    for p in posts:
        date_prefix = f" ({p['date']})" if p["date"] else ""
        entry = f"- [{p['title']}]({p['url']}){date_prefix}"
        if p["description"]:
            entry += f": {p['description']}"
        lines.append(entry)

    about = OUT_DIR / "about.html"
    lines += ["", "## Elsewhere", ""]
    if about.exists():
        meta = extract_meta(about.read_text(encoding="utf-8"))
        lines.append(f"- [About]({absolute(about)}): {meta['description']}")
    lines += [
        "- [Wide Baseline Stereo Blog](https://ducha-aiki.github.io/wide-baseline-stereo-blog/): long-form technical series on wide baseline stereo, local features, RANSAC, and image matching challenges.",
        "- [Google Scholar](https://scholar.google.com/citations?user=H72QiF0AAAAJ)",
        "- [ORCID](https://orcid.org/0000-0001-8205-6718)",
        "- [GitHub](https://github.com/ducha-aiki)",
    ]

    (OUT_DIR / "llms.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Write llms-full.txt with full cleaned post contents
    full_lines = [
        f"# {SITE_TITLE} — Full Content",
        "",
        f"> {SITE_DESCRIPTION}",
        "",
        f"Author: Dmytro Mishkin, PhD (https://dmytro.ai/ · ducha.aiki@gmail.com)",
        f"RSS: {SITE_URL}/index.xml",
        "",
    ]
    for p in posts:
        source = p["page"].read_text(encoding="utf-8")
        ext = MainMarkdownExtractor()
        ext.feed(source)
        cats = ", ".join(p["categories"])
        full_lines += [
            "---",
            "",
            f"## {p['title']}",
            "",
            f"- URL: {p['url']}",
            f"- Date: {p['date']}",
            f"- Summary: {p['description']}",
        ]
        if cats:
            full_lines.append(f"- Topics: {cats}")
        full_lines += ["", ext.markdown(), ""]

    (OUT_DIR / "llms-full.txt").write_text("\n".join(full_lines) + "\n", encoding="utf-8")


def main() -> None:
    if not OUT_DIR.is_dir():
        sys.exit(f"[postprocess] output directory {OUT_DIR} not found")
    fixed = fix_alias_pages()
    normalize_sitemap()
    posts = collect_posts()
    updated = enhance_pages(posts)
    write_llms_files(posts)
    print(
        f"[postprocess] alias pages fixed: {fixed}; pages enhanced: {updated}; "
        f"wrote {OUT_DIR / 'llms.txt'} and {OUT_DIR / 'llms-full.txt'}"
    )


if __name__ == "__main__":
    main()
