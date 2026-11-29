"""Minimal, dependency-free PDF writer and text reader.

The writer produces simple text PDFs (Helvetica, uncompressed streams).
The reader extracts per-page text from those PDFs and from many other simple
PDFs (FlateDecode streams, Tj/TJ operators). If `pypdf` is installed it is
preferred for PDFs this reader cannot handle.
"""
from __future__ import annotations

import re
import zlib


def _esc(s: str) -> str:
    s = s.encode("latin-1", "replace").decode("latin-1")
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def write_pdf(path: str, pages: list[list[tuple[str, int, bool]]], title: str = "") -> None:
    """pages: list of pages; each page is a list of (text, font_size, bold) lines."""
    objs: list[bytes] = []

    def add(b: bytes) -> int:
        objs.append(b)
        return len(objs)

    font_reg = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    font_bold = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
    pages_id_placeholder = len(objs) + 1
    add(b"")  # pages object, filled later
    page_ids = []
    for lines in pages:
        y = 740
        parts = []
        for text, size, bold in lines:
            if text == "":
                y -= size
                continue
            font = "/F2" if bold else "/F1"
            parts.append(f"BT {font} {size} Tf 64 {y} Td ({_esc(text)}) Tj ET")
            y -= int(size * 1.45)
        stream = "\n".join(parts).encode("latin-1", "replace")
        content = add(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        page = add(
            (
                f"<< /Type /Page /Parent {pages_id_placeholder} 0 R /MediaBox [0 0 612 792] "
                f"/Resources << /Font << /F1 {font_reg} 0 R /F2 {font_bold} 0 R >> >> "
                f"/Contents {content} 0 R >>"
            ).encode()
        )
        page_ids.append(page)
    kids = " ".join(f"{p} 0 R" for p in page_ids)
    objs[pages_id_placeholder - 1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode()
    info = add(f"<< /Title ({_esc(title)}) /Producer (Frankenstein pdfmini) >>".encode())
    catalog = add(f"<< /Type /Catalog /Pages {pages_id_placeholder} 0 R >>".encode())

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root {catalog} 0 R /Info {info} 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    with open(path, "wb") as f:
        f.write(out)


# ---------------------------------------------------------------- reader

_OBJ_RE = re.compile(rb"(\d+)\s+(\d+)\s+obj\b(.*?)\bendobj", re.S)


def _parse_objects(data: bytes) -> dict[int, bytes]:
    return {int(m.group(1)): m.group(3) for m in _OBJ_RE.finditer(data)}


def _stream_bytes(body: bytes) -> bytes | None:
    m = re.search(rb"stream\r?\n(.*?)\r?\n?endstream", body, re.S)
    if not m:
        return None
    raw = m.group(1)
    if b"/FlateDecode" in body[: m.start()]:
        try:
            return zlib.decompress(raw)
        except zlib.error:
            try:
                return zlib.decompressobj().decompress(raw)
            except zlib.error:
                return None
    return raw


def _unescape(s: bytes) -> str:
    out = bytearray()
    i = 0
    while i < len(s):
        c = s[i]
        if c == 0x5C and i + 1 < len(s):  # backslash
            n = s[i + 1]
            mapping = {ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("b"): 8, ord("f"): 12}
            if n in mapping:
                out.append(mapping[n]); i += 2; continue
            if 0x30 <= n <= 0x37:
                j = i + 1
                oct_digits = b""
                while j < len(s) and len(oct_digits) < 3 and 0x30 <= s[j] <= 0x37:
                    oct_digits += bytes([s[j]]); j += 1
                out.append(int(oct_digits, 8) & 0xFF); i = j; continue
            if n in (10, 13):
                i += 2; continue
            out.append(n); i += 2; continue
        out.append(c); i += 1
    return out.decode("latin-1")


_TOKEN_RE = re.compile(rb"\((?:\\.|[^\\)])*\)|\[(?:\\.|[^\]])*\]|BT|ET|T\*|Td|TD|Tj|TJ|'|\"", re.S)


def _content_text(stream: bytes) -> str:
    lines: list[str] = []
    cur: list[str] = []
    pending: list[str] = []
    for m in _TOKEN_RE.finditer(stream):
        tok = m.group(0)
        if tok.startswith(b"("):
            pending.append(_unescape(tok[1:-1]))
        elif tok.startswith(b"["):
            parts = re.findall(rb"\((?:\\.|[^\\)])*\)", tok)
            pending.append("".join(_unescape(p[1:-1]) for p in parts))
        elif tok in (b"Tj", b"TJ", b"'", b'"'):
            if tok in (b"'", b'"') and cur:
                lines.append("".join(cur)); cur = []
            cur.extend(pending); pending = []
        elif tok in (b"T*", b"Td", b"TD", b"ET", b"BT"):
            if cur:
                lines.append("".join(cur)); cur = []
            pending = []
    if cur:
        lines.append("".join(cur))
    return "\n".join(l.rstrip() for l in lines)


def read_pdf_pages(path: str) -> list[str]:
    data = open(path, "rb").read()
    try:
        objs = _parse_objects(data)
        pages_root = None
        for body in objs.values():
            if re.search(rb"/Type\s*/Catalog", body):
                m = re.search(rb"/Pages\s+(\d+)\s+0\s+R", body)
                if m:
                    pages_root = int(m.group(1))
        order: list[int] = []

        def walk(oid: int, depth: int = 0) -> None:
            body = objs.get(oid, b"")
            if depth > 20:
                return
            if re.search(rb"/Type\s*/Pages\b", body):
                kids = re.search(rb"/Kids\s*\[(.*?)\]", body, re.S)
                if kids:
                    for k in re.findall(rb"(\d+)\s+0\s+R", kids.group(1)):
                        walk(int(k), depth + 1)
            elif re.search(rb"/Type\s*/Page\b", body):
                order.append(oid)

        if pages_root is not None:
            walk(pages_root)
        texts = []
        for pid in order:
            body = objs[pid]
            m = re.search(rb"/Contents\s*(\[(.*?)\]|(\d+)\s+0\s+R)", body, re.S)
            ids = []
            if m and m.group(2):
                ids = [int(x) for x in re.findall(rb"(\d+)\s+0\s+R", m.group(2))]
            elif m and m.group(3):
                ids = [int(m.group(3))]
            text = "\n".join(_content_text(_stream_bytes(objs.get(i, b"")) or b"") for i in ids)
            texts.append(text.strip())
        if texts and any(texts):
            return texts
    except Exception:
        pass
    try:  # optional fallback
        import pypdf  # type: ignore

        return [(p.extract_text() or "").strip() for p in pypdf.PdfReader(path).pages]
    except Exception:
        return []
