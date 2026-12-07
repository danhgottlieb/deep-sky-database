"""Add the December 2026 (part 2) observing reports and Object of the Week article.

Sources live in data/december_2026_part2_sources/:
  - or-1999-01-09-fiddletown.docx   (text-only observing report)
  - ozsky-2026-part-{1,2,3}.pdf      (observing reports with images)
  - ootw-2026-10-24.docx            (Deep Sky Forum Object of the Week)

Reports clone the newest report template; the OOTW article clones OOTW 76.
The script refuses to run twice.
"""

import html
import json
import re
import sys
import zipfile
from pathlib import Path

import pymupdf
from docx import Document
from lxml import etree

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from convert_docx_reports import build_post_html, extract_objects, make_slug, run_to_html
from rebuild_blog_index import extract_search_text

SOURCES = ROOT / "data" / "december_2026_part2_sources"
BLOG_DIR = ROOT / "src" / "blog"
IMG_DIR = BLOG_DIR / "img"
BLOG_INDEX = BLOG_DIR / "blog_index.json"
REPORT_TEMPLATE = BLOG_DIR / "or-lake-sonoma-on-sep-5-2026.html"
OOTW_DIR = ROOT / "src" / "ootw"
OOTW_TEMPLATE = OOTW_DIR / "ootw-76.html"
OOTW_METADATA = OOTW_DIR / "ootw-metadata.json"
HOME_PAGE = ROOT / "src" / "index.html"
REPORTS_PAGE = ROOT / "src" / "reports" / "index.html"
OOTW_PAGE = OOTW_DIR / "index.html"

REPORTS_BEFORE, REPORTS_AFTER = 136, 140
OOTW_BEFORE, OOTW_AFTER = 76, 77

FIDDLETOWN = ("or-1999-01-09-fiddletown.docx", "OR: January 9, 1999 Fiddletown", "January 9, 1999")
OZSKY_DATE = "November 7-14, 2026"
OZSKY = [
    ("ozsky-2026-part-1.pdf", "OzSky star party Nov. 7-14, 2026 (Part I)"),
    ("ozsky-2026-part-2.pdf", "OzSky star party Nov. 7-14, 2026 (Part II)"),
    ("ozsky-2026-part-3.pdf", "OzSky star party Nov. 7-14, 2026 (Part III)"),
]
OOTW_SOURCE = "ootw-2026-10-24.docx"
OOTW_DATE_ISO = "2026-10-24"
OOTW_DATE_TEXT = "October 24, 2026"

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
R_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
R_EMBED = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"
URL_RE = re.compile(r"https?://[^\s<>\"]+")


def norm_space(text):
    return re.sub(r"\s+", " ", text).strip()


def segments_to_html(segments, autolink=False):
    """Render (text, bold, italic, uri) segments as inline HTML."""
    merged = []
    for seg in segments:
        if merged and merged[-1][1:] == seg[1:]:
            merged[-1] = (merged[-1][0] + seg[0],) + seg[1:]
        else:
            merged.append(seg)
    out = []
    for text, bold, italic, uri in merged:
        if uri:
            piece = f'<a href="{html.escape(uri)}" target="_blank" rel="noopener">{html.escape(text)}</a>'
        elif autolink and URL_RE.search(text):
            parts, last = [], 0
            for m in URL_RE.finditer(text):
                url = m.group(0).rstrip(".,;)")
                end = m.start() + len(url)
                parts.append(html.escape(text[last:m.start()]))
                parts.append(f'<a href="{html.escape(url)}" target="_blank" rel="noopener">{html.escape(url)}</a>')
                last = end
            parts.append(html.escape(text[last:]))
            piece = "".join(parts)
            if italic and not URL_RE.fullmatch(text.strip().rstrip(".,;)")):
                piece = f"<i>{piece}</i>"
            italic = False
        else:
            piece = html.escape(text)
        if italic:
            piece = f"<i>{piece}</i>"
        if bold:
            piece = f"<b>{piece}</b>"
        out.append(piece)
    return "".join(out).strip()


# --- PDF observing reports -------------------------------------------------

def span_segments(span, links):
    segs = []
    bold = bool(span["flags"] & 16) or "Bold" in span["font"]
    italic = bool(span["flags"] & 2) or "Italic" in span["font"] or "Oblique" in span["font"]
    for ch in span["chars"]:
        x0, y0, x1, y1 = ch["bbox"]
        point = pymupdf.Point((x0 + x1) / 2, (y0 + y1) / 2)
        uri = next((u for rect, u in links if rect.contains(point)), None)
        seg = (ch["c"], bold, italic, uri)
        if segs and segs[-1][1:] == seg[1:]:
            segs[-1] = (segs[-1][0] + ch["c"],) + seg[1:]
        else:
            segs.append(seg)
    return segs


def convert_pdf(path, expected_title):
    doc = pymupdf.open(path)
    slug = make_slug(expected_title)
    blocks, paragraphs, title_parts = [], [], []
    current, open_para, seen_images = None, False, set()
    image_count, soft_breaks = 0, []

    def close():
        nonlocal current, open_para
        if current:
            text = segments_to_html(current)
            if text:
                blocks.append(f"<p>{text}</p>")
                paragraphs.append("".join(s[0] for s in current).strip())
        current, open_para = None, False

    for page in doc:
        links = [(pymupdf.Rect(l["from"]), l["uri"]) for l in page.get_links() if l.get("uri")]
        entries = [(b["bbox"][1], "text", b) for b in page.get_text("rawdict")["blocks"] if b["type"] == 0]
        entries += [(i["bbox"][1], "image", i["xref"]) for i in page.get_image_info(xrefs=True)]
        entries.sort(key=lambda e: e[0])
        for position, (_, kind, value) in enumerate(entries):
            if kind == "image":
                if not value:
                    raise ValueError(f"{path.name}: image without xref on page {page.number + 1}")
                if value in seen_images:
                    continue  # one tall image split across two pages
                if open_para:
                    raise ValueError(f"{path.name}: paragraph interrupted by image on page {page.number + 1}")
                seen_images.add(value)
                image = doc.extract_image(value)
                ext = {"jpeg": "jpg"}.get(image["ext"], image["ext"])
                if ext not in ("jpg", "png"):
                    raise ValueError(f"{path.name}: unexpected image type {ext}")
                image_count += 1
                name = f"{slug}_{image_count}.{ext}"
                (IMG_DIR / name).write_bytes(image["image"])
                blocks.append(f'<figure class="blog-figure"><img src="img/{name}" alt="" loading="lazy"></figure>')
                continue

            lines = value["lines"]
            spans = [s for l in lines for s in l["spans"]]
            if spans and min(s["size"] for s in spans) >= 20:
                title_parts.append("".join(c["c"] for s in spans for c in s["chars"]))
                continue
            if open_para and position == 0:
                tail = "".join(s[0] for s in current)[-40:]
                head = "".join(c["c"] for c in lines[0]["spans"][0]["chars"])[:40]
                print(f"  page join p{page.number}->p{page.number + 1}: ...{tail}|{head}...")
            else:
                close()
            for index, line in enumerate(lines):
                segs = [seg for span in line["spans"] for seg in span_segments(span, links)]
                text = "".join(s[0] for s in segs)
                if current is None:
                    current = []
                current.extend(segs)
                wraps = text.endswith(" ") or (text.rstrip()[-1:] in "-/" and line["bbox"][2] > 430)
                last_line = index == len(lines) - 1
                if not wraps:
                    is_bold = all("Bold" in span["font"] for span in line["spans"])
                    if not last_line and len(lines) > 1 and line["bbox"][2] > 430 and not is_bold:
                        soft_breaks.append(text)
                    close()
                elif last_line and line["bbox"][3] > 690:
                    open_para = True  # paragraph flows onto the next page
    close()

    title = norm_space(" ".join(title_parts))
    if title != expected_title:
        raise ValueError(f"{path.name}: title {title!r} != {expected_title!r}")
    if soft_breaks:
        raise ValueError(f"{path.name}: unexpected hard breaks in full-width lines: {soft_breaks}")
    if image_count != len({x[0] for p in doc for x in p.get_images(full=True)}):
        raise ValueError(f"{path.name}: not every embedded image was placed")
    return slug, blocks, paragraphs, image_count


# --- DOCX observing report --------------------------------------------------

def convert_report_docx(path, expected_title):
    doc = Document(path)
    paras = [p for p in doc.paragraphs if p.text.strip()]
    if norm_space(paras[0].text) != expected_title:
        raise ValueError(f"{path.name}: unexpected title {paras[0].text!r}")
    if any(rel.reltype.endswith("/image") for rel in doc.part.rels.values()):
        raise ValueError(f"{path.name}: expected a text-only report")
    blocks, plain = [], []
    for p in paras[1:]:
        text = "".join(run_to_html(run) for run in p.runs)
        text = re.sub(r"</(b|i|u)>(\s*)<\1>", r"\2", text).strip()
        blocks.append(f"<p>{text}</p>")
        plain.append(p.text.strip())
    return make_slug(expected_title), blocks, plain, 0


def write_report(title, date, slug, blocks, plain, images, template):
    content = "\n".join("                " + b for b in blocks)
    page = build_post_html(template, title, date, content)
    filename = f"{slug}.html"
    (BLOG_DIR / filename).write_text(page, encoding="utf-8")
    objects = extract_objects("\n".join(plain))
    entry = {
        "title": title,
        "date": date,
        "slug": slug,
        "filename": filename,
        "images": images,
        "content_length": len(content),
        "search_text": extract_search_text(page, objects),
    }
    if objects:
        entry["objects"] = objects
    print(f"Report: {filename} | {date} | {images} images | {len(blocks) - images} paragraphs")
    return entry


# --- Object of the Week -----------------------------------------------------

def docx_paragraphs(path):
    """Return paragraphs as lists of (text, bold, italic, uri) or ('IMG', rId)."""
    with zipfile.ZipFile(path) as z:
        root = etree.fromstring(z.read("word/document.xml"))
        rels_root = etree.fromstring(z.read("word/_rels/document.xml.rels"))
        media = {n: z.read(n) for n in z.namelist() if n.startswith("word/media/")}
    rels = {r.get("Id"): r.get("Target") for r in rels_root}
    paragraphs = []
    for p in root.iter(W + "p"):
        items, field_uri, instr, in_instr = [], None, "", False
        for run in p.iter(W + "r"):
            parent = run.getparent()
            hl_uri = rels.get(parent.get(R_ID)) if etree.QName(parent).localname == "hyperlink" else None
            rpr = run.find(W + "rPr")

            def on(tag):
                el = rpr.find(W + tag) if rpr is not None else None
                return el is not None and el.get(W + "val") not in ("0", "false")

            for child in run:
                name = etree.QName(child).localname
                if name == "fldChar":
                    kind = child.get(W + "fldCharType")
                    if kind == "begin":
                        instr, in_instr = "", True
                    elif kind == "separate":
                        in_instr = False
                        m = re.search(r'HYPERLINK\s+"([^"]+)"', instr)
                        field_uri = m.group(1) if m else None
                    elif kind == "end":
                        field_uri, in_instr = None, False
                elif name == "instrText":
                    instr += child.text or ""
                elif name == "t" and not in_instr:
                    items.append((child.text or "", on("b"), on("i"), hl_uri or field_uri))
                elif name == "tab":
                    items.append(("\t", on("b"), on("i"), hl_uri or field_uri))
                elif name == "drawing":
                    for blip in child.iter("{http://schemas.openxmlformats.org/drawingml/2006/main}blip"):
                        items.append(("IMG", rels[blip.get(R_EMBED)]))
        paragraphs.append(items)
    return paragraphs, media


def build_ootw(index):
    paragraphs, media = docx_paragraphs(SOURCES / OOTW_SOURCE)
    paragraphs = [p for p in paragraphs if "".join(i[0] for i in p if len(i) == 4).strip() or any(len(i) == 2 for i in p)]
    text = lambda p: "".join(i[0] for i in p if len(i) == 4)

    title = norm_space(text(paragraphs[0]))
    byline = norm_space(text(paragraphs[1]))
    if byline != f"Steve Gottlieb {OOTW_DATE_TEXT}":
        raise ValueError(f"Unexpected OOTW byline {byline!r}")
    source = re.search(r"https?://\S+?(?=\)?$)", text(paragraphs[2]).strip()).group(0)

    info, body_start = [], 3
    for i, p in enumerate(paragraphs[3:], start=3):
        m = re.match(r"(Name|RA|Dec|Constellation|Type|Size)\s*:\s*(.*)$", norm_space(text(p)))
        if not m:
            body_start = i
            break
        value = re.sub(r"\s*=\s*", " = ", m.group(2))
        info.append((m.group(1), value))
    if [k for k, _ in info] != ["Name", "RA", "Dec", "Constellation", "Type", "Size"]:
        raise ValueError(f"Unexpected OOTW info fields {info}")

    body, image_no = [], 0
    for p in paragraphs[body_start:]:
        images = [i for i in p if len(i) == 2]
        if images:
            for _, target in images:
                image_no += 1
                ext = Path(target).suffix.lower().replace(".jpeg", ".jpg")
                name = f"ootw-{index:02d}-img{image_no}{ext}"
                (OOTW_DIR / "images" / name).write_bytes(media["word/" + target])
                alt = html.escape(f"{title} image {image_no}")
                body.append(f'<figure class="blog-figure ootw-figure"><img src="images/{name}" alt="{alt}" loading="lazy"></figure>')
            continue
        html_text = segments_to_html([i for i in p if len(i) == 4], autolink=True)
        body.append(f"<p>{html_text}</p>")

    info_html = "\n".join(
        f"                    <li><strong>{k}:</strong> {html.escape(v)}</li>" for k, v in info)
    content = (
        '                <section class="ootw-info">\n                    <ul>\n'
        f"{info_html}\n                    </ul>\n                </section>\n"
        + "\n".join("                " + b for b in body)
    )

    page = OOTW_TEMPLATE.read_text(encoding="utf-8")
    t = html.escape(title, quote=False)
    replacements = [
        (r"<title>.*?</title>", f"<title>{t} — Object of the Week — Steve Gottlieb's Deep Sky</title>"),
        (r'(<meta name="description" content=")[^"]*(">)', rf"\g<1>Object of the Week article by Steve Gottlieb: {html.escape(title)}\g<2>"),
        (r'(<h1 class="blog-title">).*?(</h1>)', rf"\g<1>{t}\g<2>"),
        (r'(<span class="blog-date">).*?(</span>)', rf"\g<1>{OOTW_DATE_TEXT}\g<2>"),
        (r'(<a href=")[^"]*(" class="blog-source-thread")', rf"\g<1>{html.escape(source)}\g<2>"),
    ]
    for pattern, repl in replacements:
        page, n = re.subn(pattern, lambda m, r=repl: m.expand(r), page, count=1, flags=re.S)
        if n != 1:
            raise ValueError(f"OOTW template pattern not found: {pattern}")
    page, n = re.subn(
        r'(<div class="blog-content">\n).*?(\n            </div>\n        </div>\n    </article>)',
        lambda m: m.group(1) + content + m.group(2), page, count=1, flags=re.S)
    if n != 1:
        raise ValueError("OOTW content block not found")
    (OOTW_DIR / f"ootw-{index:02d}.html").write_text(page, encoding="utf-8")
    print(f"OOTW: ootw-{index:02d}.html | {title} | {image_no} images | source {source}")
    return title


# --- Count updates ----------------------------------------------------------

def replace_once(path, old, new, count=1):
    data = path.read_bytes()
    found = data.count(old.encode("utf-8"))
    if found != count:
        raise ValueError(f"{path}: expected {count} of {old!r}, found {found}")
    path.write_bytes(data.replace(old.encode("utf-8"), new.encode("utf-8")))


def main():
    entries = json.loads(BLOG_INDEX.read_text(encoding="utf-8"))
    metadata = json.loads(OOTW_METADATA.read_text(encoding="utf-8"))
    if len(entries) != REPORTS_BEFORE or len(metadata) != OOTW_BEFORE:
        raise SystemExit(f"Refusing to run: found {len(entries)} reports and {len(metadata)} OOTW articles")

    template = REPORT_TEMPLATE.read_text(encoding="utf-8")
    new_entries = []
    name, title, date = FIDDLETOWN
    new_entries.append(write_report(title, date, *convert_report_docx(SOURCES / name, title), template))
    for name, title in OZSKY:
        slug, blocks, plain, images = convert_pdf(SOURCES / name, title)
        new_entries.append(write_report(title, OZSKY_DATE, slug, blocks, plain, images, template))
    existing = {e["slug"] for e in entries}
    if any(e["slug"] in existing for e in new_entries):
        raise SystemExit("A new report slug already exists")
    entries.extend(new_entries)
    BLOG_INDEX.write_text(json.dumps(entries, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    index = OOTW_AFTER
    ootw_title = build_ootw(index)
    metadata.append({"index": index, "title": ootw_title, "date": OOTW_DATE_ISO, "month": "October"})
    raw = OOTW_METADATA.read_text(encoding="utf-8")
    OOTW_METADATA.write_text(json.dumps(metadata, indent=2, ensure_ascii=False) + ("\n" if raw.endswith("\n") else ""), encoding="utf-8")

    replace_once(HOME_PAGE, f'id="stat-reports">{REPORTS_BEFORE}<', f'id="stat-reports">{REPORTS_AFTER}<')
    replace_once(REPORTS_PAGE, f'id="blog-report-count">{REPORTS_BEFORE} reports<', f'id="blog-report-count">{REPORTS_AFTER} reports<')
    replace_once(OOTW_PAGE, f"authored {OOTW_BEFORE} ", f"authored {OOTW_AFTER} ", count=2)
    print(f"Reports: {REPORTS_BEFORE} -> {len(entries)}; OOTW: {OOTW_BEFORE} -> {len(metadata)}")


if __name__ == "__main__":
    main()
