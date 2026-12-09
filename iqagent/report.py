"""导出报告（F11）：分数表 + 大脑写的报告正文。格式由用户选：PDF、Word、HTML、Markdown。

四种格式内容相同：标题、图片信息、缩略图、分数表、报告正文、说明。
先用 _report_data() 把内容整理好，再由各格式的函数排版。

- HTML：单个文件，缩略图嵌在里面，浏览器打开即可，也能打印
- PDF：用 reportlab 生成，中文字体优先嵌入系统自带的黑体
- Word：用 python-docx 生成 .docx
- Markdown：纯文本，不含图片
"""

import base64
import html
import io
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from PIL import Image

from .hub import OK, Assessment

FORMATS = {"pdf": "PDF", "docx": "Word", "html": "HTML", "md": "Markdown"}
FORMAT_ALIASES = {"word": "docx", "doc": "docx", "markdown": "md", "htm": "html"}

STATUS_TEXT = {"failed": "本次未取得结果", "not_applicable": "不适用", "no_implementation": "暂无实现",
               "not_mounted": "未挂载"}

TITLE = "图像质量评估报告"
ACCENT = "#4f6584"     # 分数条的颜色
MUTED = "#7a7770"


def normalize_format(fmt: Optional[str]) -> str:
    fmt = (fmt or "pdf").lower().lstrip(".")
    fmt = FORMAT_ALIASES.get(fmt, fmt)
    if fmt not in FORMATS:
        raise ValueError(f"不支持的格式 {fmt}，可选：{'、'.join(FORMATS.values())}")
    return fmt


def export_report(assessment: Assessment, report_text: str, reports_dir: Path, fmt: str = "pdf") -> Path:
    fmt = normalize_format(fmt)
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / f"report-{assessment.id}-{datetime.now():%H%M%S}.{fmt}"
    data = _report_data(assessment, report_text)
    if fmt == "md":
        path.write_text(to_markdown(data), encoding="utf-8")
    elif fmt == "html":
        path.write_text(to_html(data), encoding="utf-8")
    elif fmt == "docx":
        to_docx(data, path)
    else:
        to_pdf(data, path)
    return path


# ---------------------------------------------------------------- 整理内容

def _report_data(assessment: Assessment, report_text: str) -> Dict[str, Any]:
    rows = []
    for r in assessment.results:
        if r.status == OK:
            rows.append({"name": r.name, "score": r.score, "detail": r.direction or ""})
        else:
            rows.append({"name": r.name, "score": None, "detail": STATUS_TEXT.get(r.status, r.status)})
    return {
        "image_path": assessment.image_path,
        "image_name": Path(assessment.image_path).name,
        "size": f"{assessment.width}×{assessment.height}",
        "created_at": assessment.created_at.replace("T", " "),
        "id": assessment.id,
        "rows": rows,
        "paragraphs": _paragraphs(report_text),
        "note": assessment.public_view().get("note"),
        "thumbnail": _thumbnail_jpeg(assessment.image_path),
    }


def _paragraphs(text: str) -> List[str]:
    """报告正文按行分段。去掉大脑可能写进来的 Markdown 记号和分数表（分数表会单独排版）。"""
    paragraphs = []
    for line in text.strip().splitlines():
        line = line.strip()
        if not line or line.startswith("|"):
            continue
        line = re.sub(r"^#+\s*", "", line)
        line = re.sub(r"^[-*]\s+", "· ", line)
        paragraphs.append(line.replace("**", "").replace("`", ""))
    return paragraphs


def _thumbnail_jpeg(path: str, size: int = 900) -> Optional[bytes]:
    """报告里的预览图（缩小后的 JPEG），不影响评估本身。读不了图就不放。"""
    try:
        with Image.open(path) as img:
            img = img.convert("RGB")
            img.thumbnail((size, size))
            buffer = io.BytesIO()
            img.save(buffer, format="JPEG", quality=85)
        return buffer.getvalue()
    except Exception:
        return None


def _meta_line(data: Dict[str, Any]) -> str:
    return f"{data['image_name']} · {data['size']} · {data['created_at']} · 评估编号 {data['id']}"


# ---------------------------------------------------------------- Markdown

def to_markdown(data: Dict[str, Any]) -> str:
    lines = [f"# {TITLE}", "", f"- 图片：`{data['image_path']}`（{data['size']}）",
             f"- 评估时间：{data['created_at']}", f"- 评估编号：{data['id']}", "",
             "| 项目 | 分数（0–100） | 说明 |", "|---|---|---|"]
    for row in data["rows"]:
        score = "—" if row["score"] is None else str(row["score"])
        lines.append(f"| {row['name']} | {score} | {row['detail']} |")
    lines += ["", "## 报告", ""] + [p + "\n" for p in data["paragraphs"]]
    if data["note"]:
        lines += [f"> 注：{data['note']}", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------- HTML

def to_html(data: Dict[str, Any]) -> str:
    esc = html.escape
    rows = []
    for row in data["rows"]:
        if row["score"] is None:
            bar, score = "", "—"
        else:
            bar = f'<div class="bar"><span style="width:{row["score"]}%"></span></div>'
            score = str(row["score"])
        rows.append(f'<tr><td class="name">{esc(row["name"])}</td><td class="score">{score}</td>'
                    f'<td>{bar}</td><td class="detail">{esc(row["detail"])}</td></tr>')
    image = ""
    if data["thumbnail"]:
        uri = "data:image/jpeg;base64," + base64.b64encode(data["thumbnail"]).decode()
        image = f'<figure><img src="{uri}" alt="评估图片"></figure>'
    paragraphs = "".join(f"<p>{esc(p)}</p>" for p in data["paragraphs"])
    note = f'<p class="note">注：{esc(data["note"])}</p>' if data["note"] else ""
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>{TITLE}</title>
<style>
  body {{ margin: 0; background: #f4f3f0; color: #24231f; line-height: 1.75;
         font-family: -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif; }}
  .page {{ max-width: 780px; margin: 40px auto; background: #fdfdfc; border-radius: 18px; padding: 48px 56px;
           box-shadow: 0 1px 2px rgba(0,0,0,.04), 0 10px 30px rgba(0,0,0,.05); }}
  h1 {{ font-size: 26px; margin: 0 0 6px; font-weight: 600; }}
  .meta {{ color: {MUTED}; font-size: 13px; margin: 0 0 28px; }}
  figure {{ margin: 0 0 28px; }}
  img {{ width: 100%; border-radius: 12px; display: block; }}
  h2 {{ font-size: 15px; color: {MUTED}; font-weight: 500; margin: 32px 0 10px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 14px; }}
  td {{ padding: 10px 6px; border-top: 1px solid rgba(0,0,0,.06); }}
  tr:first-child td {{ border-top: none; }}
  .name {{ width: 22%; }} .score {{ width: 10%; font-weight: 600; font-variant-numeric: tabular-nums; }}
  .detail {{ width: 22%; color: {MUTED}; }}
  .bar {{ height: 6px; background: rgba(0,0,0,.06); border-radius: 3px; overflow: hidden; }}
  .bar span {{ display: block; height: 100%; background: {ACCENT}; border-radius: 3px; }}
  p {{ margin: 0 0 10px; font-size: 15px; }}
  .note {{ margin-top: 24px; font-size: 13px; color: #8a6a3a; background: #f6efe3; padding: 10px 14px; border-radius: 10px; }}
  footer {{ margin-top: 36px; font-size: 12px; color: #a9a59c; }}
  @media print {{ body {{ background: none; }} .page {{ box-shadow: none; margin: 0; padding: 0; }} }}
</style></head><body><div class="page">
<h1>{TITLE}</h1>
<p class="meta">{esc(_meta_line(data))}</p>
{image}
<h2>分数（0–100）</h2>
<table>{"".join(rows)}</table>
<h2>报告</h2>
{paragraphs}
{note}
<footer>由 IQAgent 生成 · {esc(data["image_path"])}</footer>
</div></body></html>
"""


# ---------------------------------------------------------------- Word

def to_docx(data: Dict[str, Any], path: Path) -> None:
    from docx import Document
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor, Cm

    doc = Document()
    for section in doc.sections:
        section.left_margin = section.right_margin = Cm(2.2)

    # 中文字体：Word 里中文要单独设置 eastAsia 字体，否则会用默认的西文字体显示
    normal = doc.styles["Normal"]
    normal.font.size = Pt(10.5)
    normal.font.name = "Microsoft YaHei"
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")

    def paragraph(text, size=None, bold=False, color=None, space_after=6):
        p = doc.add_paragraph()
        run = p.add_run(text)
        run.bold = bold
        if size:
            run.font.size = Pt(size)
        if color:
            run.font.color.rgb = RGBColor.from_string(color.lstrip("#"))
        p.paragraph_format.space_after = Pt(space_after)
        return p

    paragraph(TITLE, size=20, bold=True, space_after=2)
    paragraph(_meta_line(data), size=9, color=MUTED, space_after=12)
    if data["thumbnail"]:
        doc.add_picture(io.BytesIO(data["thumbnail"]), width=Cm(15))
        doc.paragraphs[-1].paragraph_format.space_after = Pt(14)

    paragraph("分数（0–100）", size=11, bold=True, color=MUTED, space_after=4)
    table = doc.add_table(rows=1, cols=3)
    table.style = "Light List"
    widths = [Cm(4), Cm(2.5), Cm(9.5)]
    table.autofit = False
    for column, width in zip(table.columns, widths):
        column.width = width

    def fill(cells, texts, bold=False, color=None):
        for cell, text, width in zip(cells, texts, widths):
            cell.width = width
            run = cell.paragraphs[0].add_run(text)
            run.bold = bold
            if color:
                run.font.color.rgb = RGBColor.from_string(color.lstrip("#"))
            cell.paragraphs[0].paragraph_format.space_before = Pt(3)
            cell.paragraphs[0].paragraph_format.space_after = Pt(3)

    fill(table.rows[0].cells, ["项目", "分数", "说明"], bold=True, color=MUTED)
    for row in data["rows"]:
        score = "—" if row["score"] is None else str(row["score"])
        fill(table.add_row().cells, [row["name"], score, row["detail"]])

    paragraph("", space_after=2)
    paragraph("报告", size=11, bold=True, color=MUTED, space_after=4)
    for text in data["paragraphs"]:
        paragraph(text, space_after=6)
    if data["note"]:
        paragraph("注：" + data["note"], size=9, color="#8a6a3a")
    doc.save(str(path))


# ---------------------------------------------------------------- PDF

# 依次尝试嵌入这些系统字体（macOS、Windows）；都没有时用 reportlab 自带的中文字体（不嵌入）
PDF_FONT_CANDIDATES = [
    ("/System/Library/Fonts/STHeiti Light.ttc", 0),
    ("/System/Library/Fonts/Supplemental/Arial Unicode.ttf", 0),
    ("C:/Windows/Fonts/msyh.ttc", 0),
    ("C:/Windows/Fonts/simhei.ttf", 0),
]


def _pdf_font() -> str:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfbase.ttfonts import TTFont

    if "IQAgentCJK" in pdfmetrics.getRegisteredFontNames():
        return "IQAgentCJK"
    for font_path, index in PDF_FONT_CANDIDATES:
        if Path(font_path).exists():
            try:
                pdfmetrics.registerFont(TTFont("IQAgentCJK", font_path, subfontIndex=index))
                return "IQAgentCJK"
            except Exception:
                continue
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    return "STSong-Light"


def to_pdf(data: Dict[str, Any], path: Path) -> None:
    from reportlab.graphics.shapes import Drawing, Rect
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Image as PdfImage, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    font = _pdf_font()
    text_color, muted, accent = colors.HexColor("#24231f"), colors.HexColor(MUTED), colors.HexColor(ACCENT)
    title = ParagraphStyle("title", fontName=font, fontSize=20, leading=26, textColor=text_color)
    meta = ParagraphStyle("meta", fontName=font, fontSize=8.5, leading=12, textColor=muted)
    heading = ParagraphStyle("heading", fontName=font, fontSize=10.5, leading=14, textColor=muted,
                             spaceBefore=14, spaceAfter=6)
    body = ParagraphStyle("body", fontName=font, fontSize=10.5, leading=18, textColor=text_color,
                          spaceAfter=6, wordWrap="CJK")
    note = ParagraphStyle("note", parent=body, fontSize=9, textColor=colors.HexColor("#8a6a3a"),
                          backColor=colors.HexColor("#f6efe3"), borderPadding=6, spaceBefore=10)
    width = A4[0] - 40 * mm

    def bar(score):
        drawing = Drawing(70 * mm, 6)
        drawing.add(Rect(0, 0, 70 * mm, 4, rx=2, ry=2, fillColor=colors.HexColor("#ebeae6"), strokeColor=None))
        if score:
            drawing.add(Rect(0, 0, 70 * mm * score / 100, 4, rx=2, ry=2, fillColor=accent, strokeColor=None))
        return drawing

    story = [Paragraph(TITLE, title), Spacer(1, 2), Paragraph(html.escape(_meta_line(data)), meta), Spacer(1, 10)]
    if data["thumbnail"]:
        with Image.open(io.BytesIO(data["thumbnail"])) as img:
            ratio = img.height / img.width
        image_width = min(width, 110 * mm / ratio)        # 图片最高约 110mm，避免竖图占满一页
        story.append(PdfImage(io.BytesIO(data["thumbnail"]), width=image_width, height=image_width * ratio))

    story.append(Paragraph("分数（0–100）", heading))
    cell = ParagraphStyle("cell", parent=body, spaceAfter=0)
    rows = []
    for row in data["rows"]:
        score = "—" if row["score"] is None else str(row["score"])
        rows.append([Paragraph(html.escape(row["name"]), cell), Paragraph(f"<b>{score}</b>", cell),
                     bar(row["score"]), Paragraph(html.escape(row["detail"]), ParagraphStyle("d", parent=cell, textColor=muted))])
    table = Table(rows, colWidths=[30 * mm, 16 * mm, 76 * mm, width - 122 * mm])
    table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LINEBELOW", (0, 0), (-1, -2), 0.4, colors.HexColor("#e6e4df")),
        ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(table)

    story.append(Paragraph("报告", heading))
    story += [Paragraph(html.escape(p), body) for p in data["paragraphs"]]
    if data["note"]:
        story.append(Paragraph("注：" + html.escape(data["note"]), note))

    SimpleDocTemplate(str(path), pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm,
                      topMargin=18 * mm, bottomMargin=18 * mm, title=TITLE).build(story)
