"""Baut die englische Anleitung und das Heft zum Falten: python bauen.py  (braucht pymupdf, die Schrift Inter und Edge oder Chrome)"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pymupdf

HERE = Path(__file__).resolve().parent
BROWSER = os.environ.get("BROWSER_EXE", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
FONTS = Path(os.environ.get("INTER", "C:/texlive/2025/texmf-dist/fonts/opentype/public/inter"))


def render(html, pdf):
    tmp = HERE / "_tmp.html"
    tmp.write_text(html, encoding="utf-8")
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
            subprocess.run([BROWSER, "--headless", "--disable-gpu", f"--user-data-dir={profile}", "--no-pdf-header-footer",
                            f"--print-to-pdf={pdf}", tmp.as_uri()], check=True, timeout=120, capture_output=True)
    finally:
        tmp.unlink()


def main():
    out = HERE.parent / "Arx-Manual.pdf"
    html = (HERE / "manual-en.html").read_text(encoding="utf-8")
    faces = "".join(f"@font-face{{font-family:Inter;font-weight:{w};src:url('{(FONTS / f'Inter-{n}.otf').as_uri()}')}}"
                    for w, n in ((400, "Regular"), (600, "SemiBold"), (700, "Bold")))
    html = html.replace("<style>", "<style>" + faces).replace("<!--ROWS-->", ("<tr>" + "<td></td>" * 5 + "</tr>") * 14)
    titles = [t.split("</h1>")[0] for t in html.split("<h1>")[1:] if t[0].isdigit()]
    pages = {}
    for _ in range(2):  # zuerst die Seitenzahlen ermitteln, dann mit Inhaltsverzeichnis
        toc = "".join(f"<div>{t}<i></i><b>{pages.get(t, 0)}</b></div>" for t in titles)
        raw = str(out) + ".roh"
        render(html.replace("<!--TOC-->", toc), raw)
        d = pymupdf.open("pdf", Path(raw).read_bytes())  # aus dem Speicher, sonst kann der Browser die Datei nicht ersetzen
        for t in titles:
            pages[t] = next(i + 1 for i, p in enumerate(d) if i > 1 and any(t == ln.strip() for ln in p.get_text().splitlines()))
    while len(d) % 4:  # ein Heft braucht ein Vielfaches von vier, die Rueckseite bleibt hinten
        d.new_page(len(d) - 1, d[0].rect.width, d[0].rect.height)
    n, font = len(d), pymupdf.Font(fontfile=str(FONTS / "Inter-Regular.otf"))
    for i in range(1, n - 1):
        p = d[i]
        if p.get_text().strip():
            p.wrap_contents()
            w = pymupdf.TextWriter(p.rect)
            w.append((p.rect.width / 2 - font.text_length(str(i + 1), 7.5) / 2, p.rect.height - 16), str(i + 1), font=font, fontsize=7.5)
            w.write_text(p, color=(.32, .38, .42))
    d.set_metadata({"title": "Arx Manual"})
    d.subset_fonts()
    d.save(out, garbage=4, deflate=True)
    book, w, h = pymupdf.open(), d[0].rect.width, d[0].rect.height
    d.close()
    os.remove(raw)
    d = pymupdf.open(out)
    for s in range(n // 2):
        left, right = (n - 1 - s, s) if s % 2 == 0 else (s, n - 1 - s)
        p = book.new_page(width=w * 2, height=h)
        for k, i in enumerate((left, right)):
            if d[i].get_contents():
                p.show_pdf_page(pymupdf.Rect(k * w, 0, k * w + w, h), d, i)
    book.set_metadata({"title": "Arx Manual, booklet"})
    book.save(HERE.parent / "Arx-Manual-Booklet.pdf", garbage=4, deflate=True)
    print(n, "Seiten", pages)


if __name__ == "__main__":
    sys.exit(main())
