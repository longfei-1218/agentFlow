"""上传文档的文本抽取：PDF / Word / Markdown / TXT。

- 不执行文档内容，只抽取纯文本；
- 单个文件限制 20 MB，抽取后最多保留 60k 字符，避免把超长 PDF 全量塞进 prompt；
- 旧版二进制 .doc（OLE）读取 WordDocument / 1Table 的 piece table；不依赖 Word 或外部转换器；
- 扫描版 PDF 没有文本层时直接报错，不假装解析成功。
"""
from __future__ import annotations

import html
import io
import re
import struct
import zipfile

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_TEXT_CHARS = 60_000

TEXT_EXTENSIONS = {".md", ".markdown", ".txt"}


class DocumentParseError(ValueError):
    def __init__(self, message: str, code: str = "DOC_PARSE_FAILED") -> None:
        super().__init__(message)
        self.code = code


def _decode_text(data: bytes) -> str:
    for encoding in ("utf-8", "utf-8-sig", "gb18030", "big5", "latin-1"):
        try:
            return data.decode(encoding).lstrip("\ufeff")
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace").lstrip("\ufeff")


def _extract_docx(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            xml = archive.read("word/document.xml").decode("utf-8", errors="ignore")
    except (zipfile.BadZipFile, KeyError) as exc:
        raise DocumentParseError(
            "Word 文件不是有效的 .docx（也可能是旧版 .doc 结构损坏）",
            "DOC_FORMAT_UNSUPPORTED",
        ) from exc

    paragraphs = re.findall(r"<w:p(?:\s[^>]*)?>.*?</w:p>", xml, flags=re.S)
    if not paragraphs:
        paragraphs = [xml]
    lines: list[str] = []
    for paragraph in paragraphs:
        texts = re.findall(r"<w:t(?:\s[^>]*)?>(.*?)</w:t>", paragraph, flags=re.S)
        if texts:
            # 表格里的单元格也会落在 w:t 文本节点里，保留为一行
            lines.append(html.unescape("".join(texts)))
        else:
            lines.append("")
    return "\n".join(lines)


def _clean_doc_text(text: str) -> str:
    # Word 用 0x0D 表示段落，0x07 表示单元格/行结束，0x0B/0x0C 是换行/分页
    text = text.replace("\r", "\n").replace("\x0b", "\n").replace("\x0c", "\n")
    text = text.replace("\x07", "\t")
    text = "".join(ch for ch in text if ch in "\n\t" or ord(ch) >= 32)
    text = re.sub(r"[ \t]+\n", "\n", text)
    return text


def _doc_piece_text(word_stream: bytes, table_stream: bytes, fc_clx: int, lcb_clx: int) -> str:
    """Word 97-2003：从 CLX 的 PlcPcd piece table 拼出正文。"""
    if lcb_clx <= 0 or fc_clx <= 0 or fc_clx + lcb_clx > len(table_stream):
        raise DocumentParseError("旧版 .doc 的 piece table 越界", "DOC_PARSE_FAILED")

    pos = fc_clx
    end = fc_clx + lcb_clx
    # CLX 可以以若干 Prc(0x01) 开头，真正的 Pcdt 以 0x02 开始
    while pos < end and table_stream[pos] == 0x01:
        if pos + 3 > end:
            raise DocumentParseError("旧版 .doc 的 CLX 结构不完整", "DOC_PARSE_FAILED")
        cb = struct.unpack_from("<H", table_stream, pos + 1)[0]
        pos += 3 + cb
    if pos >= end or table_stream[pos] != 0x02 or pos + 5 > end:
        raise DocumentParseError("旧版 .doc 缺少 piece table", "DOC_PARSE_FAILED")

    lcb_pcdt = struct.unpack_from("<I", table_stream, pos + 1)[0]
    pos += 5
    if lcb_pcdt < 4 or pos + lcb_pcdt > len(table_stream):
        raise DocumentParseError("旧版 .doc 的 piece table 长度非法", "DOC_PARSE_FAILED")

    plc = table_stream[pos : pos + lcb_pcdt]
    piece_count = (lcb_pcdt - 4) // 12
    if piece_count <= 0:
        raise DocumentParseError("旧版 .doc 没有可读取的文本片段", "DOC_EMPTY_TEXT")

    cps = [struct.unpack_from("<I", plc, index * 4)[0] for index in range(piece_count + 1)]
    pcd_offset = (piece_count + 1) * 4
    chunks: list[str] = []

    for index in range(piece_count):
        cch = cps[index + 1] - cps[index]
        if cch <= 0:
            continue
        pcd = plc[pcd_offset + index * 8 : pcd_offset + index * 8 + 8]
        if len(pcd) < 8:
            break
        raw_fc = struct.unpack_from("<I", pcd, 2)[0]
        compressed = bool(raw_fc & 0x40000000)
        offset = raw_fc & 0x3FFFFFFF
        length = cch if compressed else cch * 2
        if offset >= len(word_stream):
            continue
        raw = word_stream[offset : offset + length]
        if compressed:
            chunks.append(raw.decode("cp1252", errors="replace"))
        else:
            chunks.append(raw.decode("utf-16le", errors="replace"))

    text = _clean_doc_text("".join(chunks)).strip()
    if not text:
        raise DocumentParseError("旧版 .doc 没有可提取的文本", "DOC_EMPTY_TEXT")
    return text


def _extract_legacy_doc(data: bytes) -> str:
    # 有些系统把 docx 存成 .doc；先按 zip/docx 试一次
    if data[:2] == b"PK":
        return _extract_docx(data)

    try:
        import olefile  # type: ignore
    except ImportError as exc:
        raise DocumentParseError(
            "解析旧版 .doc 需要 olefile，请在后端安装 requirements.txt 依赖",
            "DOC_DEPENDENCY_MISSING",
        ) from exc

    try:
        ole = olefile.OleFileIO(io.BytesIO(data))
    except Exception as exc:  # noqa: BLE001 - olefile 抛出的异常类型很杂
        raise DocumentParseError("不是有效的 Word 97-2003 .doc 文件", "DOC_FORMAT_UNSUPPORTED") from exc

    try:
        if not ole.exists("WordDocument"):
            raise DocumentParseError("旧版 .doc 缺少 WordDocument 流", "DOC_PARSE_FAILED")
        word = ole.openstream("WordDocument").read()
        if len(word) < 0x01AA:
            raise DocumentParseError("旧版 .doc 的 FIB 不完整", "DOC_PARSE_FAILED")

        table_name = "1Table" if ole.exists("1Table") else ("0Table" if ole.exists("0Table") else "")
        if not table_name:
            raise DocumentParseError("旧版 .doc 缺少 table stream", "DOC_PARSE_FAILED")
        table = ole.openstream(table_name).read()
        fc_clx, lcb_clx = struct.unpack_from("<II", word, 0x01A2)
        return _doc_piece_text(word, table, fc_clx, lcb_clx)
    except DocumentParseError:
        raise
    except (struct.error, IndexError, OSError, ValueError) as exc:
        raise DocumentParseError("旧版 .doc 结构损坏，无法解析", "DOC_PARSE_FAILED") from exc
    finally:
        ole.close()


def _extract_pdf(data: bytes) -> str:
    try:
        from pypdf import PdfReader  # type: ignore
    except ImportError as exc:
        raise DocumentParseError(
            "解析 PDF 需要 pypdf，请在后端安装 requirements.txt 依赖",
            "DOC_DEPENDENCY_MISSING",
        ) from exc

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise DocumentParseError("PDF 已加密，无法解析", "DOC_PARSE_FAILED")
        pages = [(page.extract_text() or "").strip() for page in reader.pages]
    except DocumentParseError:
        raise
    except Exception as exc:  # noqa: BLE001 - pypdf 抛出的异常类型很杂
        raise DocumentParseError(f"PDF 解析失败: {exc}", "DOC_PARSE_FAILED") from exc

    text = "\n\n".join(
        f"[第 {index} 页]\n{page}" for index, page in enumerate(pages, 1) if page
    )
    if not text.strip():
        raise DocumentParseError(
            "PDF 没有可提取的文本层，可能是扫描件，需要 OCR 后再上传",
            "DOC_EMPTY_TEXT",
        )
    return text


def extract_text(filename: str, data: bytes) -> tuple[str, bool]:
    """返回 (截断后的文本, 是否因长度上限被截断)。"""
    if not data:
        raise DocumentParseError("文件为空", "DOC_EMPTY_FILE")
    if len(data) > MAX_UPLOAD_BYTES:
        raise DocumentParseError(
            f"文件超过 {MAX_UPLOAD_BYTES // 1024 // 1024} MB 上限",
            "DOC_TOO_LARGE",
        )

    suffix = ("." + filename.rsplit(".", 1)[-1].lower()) if "." in filename else ""
    if suffix in TEXT_EXTENSIONS:
        text = _decode_text(data)
    elif suffix == ".pdf":
        text = _extract_pdf(data)
    elif suffix == ".docx":
        text = _extract_docx(data)
    elif suffix == ".doc":
        text = _extract_legacy_doc(data)
    else:
        raise DocumentParseError(
            f"不支持的文件类型 {suffix or '(无扩展名)'}；只支持 PDF / Word(.docx) / Markdown / TXT",
            "DOC_FORMAT_UNSUPPORTED",
        )

    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n{4,}", "\n\n\n", text).strip()
    if not text:
        raise DocumentParseError("文件没有可提取的文本内容", "DOC_EMPTY_TEXT")

    truncated = len(text) > MAX_TEXT_CHARS
    return text[:MAX_TEXT_CHARS], truncated
