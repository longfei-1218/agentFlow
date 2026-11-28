"""把 Markdown 风格简历写成最小可用的 .docx（不依赖 python-docx / Word）。

产物落到 tool_runner 传入的 artifact_dir（按用户隔离），
返回 fileName + downloadUrl，供聊天里的产物卡片下载。
"""
from __future__ import annotations

import html
import re
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

MAX_CONTENT_CHARS = 80_000
CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
</Types>
"""
ROOT_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>
"""
DOC_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>
"""
STYLES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:docDefaults>
    <w:rPrDefault>
      <w:rPr>
        <w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="宋体"/>
        <w:sz w:val="21"/>
        <w:lang w:val="en-US" w:eastAsia="zh-CN"/>
      </w:rPr>
    </w:rPrDefault>
    <w:pPrDefault>
      <w:pPr><w:spacing w:after="120" w:line="276" w:lineRule="auto"/></w:pPr>
    </w:pPrDefault>
  </w:docDefaults>
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal">
    <w:name w:val="Normal"/>
    <w:pPr><w:spacing w:after="120" w:line="276" w:lineRule="auto"/></w:pPr>
  </w:style>
</w:styles>
"""
NS = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
)
SECT_PR = """<w:sectPr>
  <w:pgSz w:w="11906" w:h="16838"/>
  <w:pgMar w:top="1080" w:right="1200" w:bottom="1080" w:left="1200" w:header="720" w:footer="720" w:gutter="0"/>
</w:sectPr>"""

_BOLD_RE = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_NUM_RE = re.compile(r"^\s*(\d+)[.)]\s+(.*)$")
_BULLET_RE = re.compile(r"^\s*[-*+•]\s+(.*)$")


def _esc(text: str) -> str:
    return html.escape(text, quote=False)


def _run(text: str, *, bold: bool = False, size: int = 21, color: str | None = None) -> str:
    props = [
        '<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="宋体"/>',
        f'<w:sz w:val="{size}"/>',
    ]
    if bold:
        props.append("<w:b/>")
    if color:
        props.append(f'<w:color w:val="{color}"/>')
    return (
        "<w:r><w:rPr>"
        + "".join(props)
        + '</w:rPr><w:t xml:space="preserve">'
        + _esc(text)
        + "</w:t></w:r>"
    )


def _inline(text: str, *, bold: bool = False, size: int = 21, color: str | None = None) -> str:
    """处理 **加粗**、__加粗__、[文字](链接)；其余按纯文本转义。"""
    pieces: list[str] = []
    pos = 0
    pattern = re.compile(r"\*\*(.+?)\*\*|__(.+?)__|\[([^\]]+)\]\(([^)]+)\)")
    for match in pattern.finditer(text):
        if match.start() > pos:
            pieces.append(_run(text[pos : match.start()], bold=bold, size=size, color=color))
        bold_text = match.group(1) or match.group(2)
        if bold_text:
            pieces.append(_run(bold_text, bold=True, size=size, color=color))
        else:
            label = match.group(3) or ""
            url = match.group(4) or ""
            display = label if label == url else (f"{label}（{url}）" if url else label)
            pieces.append(_run(display, bold=bold, size=size, color=color))
        pos = match.end()
    if pos < len(text):
        pieces.append(_run(text[pos:], bold=bold, size=size, color=color))
    return "".join(pieces) or _run("", bold=bold, size=size, color=color)


def _paragraph(
    content: str,
    *,
    align: str | None = None,
    before: int = 0,
    after: int = 120,
    line: int = 276,
    indent: int | None = None,
    hanging: int | None = None,
    border_bottom: bool = False,
) -> str:
    ppr: list[str] = [
        f'<w:spacing w:before="{before}" w:after="{after}" w:line="{line}" w:lineRule="auto"/>'
    ]
    if align:
        ppr.append(f'<w:jc w:val="{align}"/>')
    if indent is not None:
        ppr.append(
            f'<w:ind w:left="{indent}"'
            + (f' w:hanging="{hanging}"' if hanging is not None else "")
            + "/>"
        )
    if border_bottom:
        ppr.append(
            '<w:pBdr><w:bottom w:val="single" w:sz="6" w:space="4" w:color="D9E2F3"/></w:pBdr>'
        )
    return f"<w:p><w:pPr>{''.join(ppr)}</w:pPr>{content}</w:p>"


def _strip_markdown_line(line: str) -> str:
    text = line.replace("`", "")
    text = re.sub(r"<br\s*/?>", " ", text, flags=re.I)
    return text.strip()


def _build_document(content: str) -> tuple[str, int]:
    paragraphs: list[str] = []
    body = content.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    for raw in body:
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped:
            paragraphs.append(_paragraph("", after=60, line=240))
            continue
        if stripped in {"---", "***", "___"}:
            paragraphs.append(_paragraph("", after=120, border_bottom=True))
            continue
        if stripped.startswith("```"):
            continue

        heading = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if heading:
            level = len(heading.group(1))
            text = _strip_markdown_line(heading.group(2))
            if level == 1:
                paragraphs.append(
                    _paragraph(
                        _inline(text, bold=True, size=36),
                        align="center",
                        before=0,
                        after=180,
                        line=320,
                    )
                )
            elif level == 2:
                paragraphs.append(
                    _paragraph(
                        _inline(text, bold=True, size=24, color="1F4E79"),
                        before=180,
                        after=80,
                        border_bottom=True,
                    )
                )
            else:
                paragraphs.append(
                    _paragraph(_inline(text, bold=True, size=22), before=100, after=60)
                )
            continue

        bullet = _BULLET_RE.match(line)
        if bullet:
            text = _strip_markdown_line(bullet.group(1))
            paragraphs.append(
                _paragraph(_inline("• " + text), indent=360, hanging=180, after=60)
            )
            continue

        numbered = _NUM_RE.match(line)
        if numbered:
            text = _strip_markdown_line(numbered.group(2))
            paragraphs.append(
                _paragraph(
                    _inline(f"{numbered.group(1)}. {text}"),
                    indent=360,
                    hanging=180,
                    after=60,
                )
            )
            continue

        text = _strip_markdown_line(stripped)
        if text.startswith("|") and text.endswith("|"):
            cells = [cell.strip() for cell in text.strip("|").split("|")]
            if all(set(cell) <= {"-", ":", " "} for cell in cells if cell):
                continue
            text = " · ".join(cell for cell in cells if cell)
        paragraphs.append(_paragraph(_inline(text)))

    return "".join(paragraphs), len(paragraphs)


def _clean_filename(raw: Any) -> str:
    stem = Path(str(raw or "").strip()).name
    stem = re.sub(r"\.docx$", "", stem, flags=re.I)
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem).strip(" ._")
    stem = stem[:48] or "resume"
    return stem


def run(args: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    content = str(args.get("content") or "").replace("\x00", "").strip()
    if not content:
        raise RuntimeError("content 不能为空：需要传入完整简历正文")
    if len(content) < 20:
        raise RuntimeError("content 太短，无法生成简历")
    if len(content) > MAX_CONTENT_CHARS:
        raise RuntimeError(f"content 超过 {MAX_CONTENT_CHARS} 字，请压缩后再保存")

    document_body, paragraph_count = _build_document(content)
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f"<w:document {NS}><w:body>{document_body}{SECT_PR}</w:body></w:document>"
    )

    artifact_dir = Path(context.get("artifact_dir") or "data/artifacts").expanduser().resolve()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    stem = _clean_filename(args.get("filename"))
    file_name = f"{stem}_{stamp}_{uuid.uuid4().hex[:6]}.docx"
    target = artifact_dir / file_name
    try:
        artifact_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("[Content_Types].xml", CONTENT_TYPES)
            archive.writestr("_rels/.rels", ROOT_RELS)
            archive.writestr("word/_rels/document.xml.rels", DOC_RELS)
            archive.writestr("word/styles.xml", STYLES)
            archive.writestr("word/document.xml", document_xml)
    except OSError as exc:
        raise RuntimeError(f"简历文件落盘失败: {exc}") from exc

    return {
        "ok": True,
        "path": str(target),
        "fileName": file_name,
        "downloadUrl": f"/api/artifacts/{quote(file_name)}",
        "bytes": target.stat().st_size,
        "chars": len(content),
        "paragraphs": paragraph_count,
        "format": "docx",
        "mediaType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    }
