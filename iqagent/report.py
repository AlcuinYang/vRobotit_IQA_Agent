"""导出报告（F11）：分数表 + 大脑写的报告正文，导出为 Markdown 或 HTML。

HTML 是单个文件，图片缩略图直接嵌在里面，可以用浏览器打开后打印成 PDF。
"""

import base64
import html
import io
from datetime import datetime
from pathlib import Path
from typing import List

from PIL import Image

from .hub import OK, Assessment

STATUS_TEXT = {"failed": "本次未取得结果", "not_applicable": "不适用", "no_implementation": "暂无实现"}


def _score_rows(assessment: Assessment) -> List[tuple]:
    rows = []
    for r in assessment.results:
        if r.status == OK:
            value = "" if r.score is None else str(r.score)
            if r.direction:
                value += f"（{r.direction}）"
        else:
            value = STATUS_TEXT.get(r.status, r.status)
        rows.append((r.name, value))
    return rows


def to_markdown(assessment: Assessment, report_text: str) -> str:
    lines = [
        "# 图像质量评估报告",
        "",
        f"- 图片：`{assessment.image_path}`（{assessment.width}×{assessment.height}）",
        f"- 评估时间：{assessment.created_at}",
        f"- 评估编号：{assessment.id}",
        "",
        "| 项目 | 分数（0–100） |",
        "|---|---|",
    ]
    lines += [f"| {name} | {value} |" for name, value in _score_rows(assessment)]
    lines += ["", "## 报告", "", report_text.strip(), ""]
    note = assessment.public_view().get("note")
    if note:
        lines += [f"> 注：{note}", ""]
    return "\n".join(lines)


def _thumbnail_data_uri(path: str, size: int = 640) -> str:
    try:
        with Image.open(path) as img:
            img = img.convert("RGB")
            img.thumbnail((size, size))
            buffer = io.BytesIO()
            img.save(buffer, format="JPEG", quality=85)  # 只用于报告里的预览图，不影响评估
        return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()
    except Exception:
        return ""


def to_html(assessment: Assessment, report_text: str) -> str:
    rows = "\n".join(
        f"<tr><td>{html.escape(name)}</td><td>{html.escape(value)}</td></tr>"
        for name, value in _score_rows(assessment)
    )
    thumb = _thumbnail_data_uri(assessment.image_path)
    image_tag = f'<img src="{thumb}" alt="评估图片">' if thumb else ""
    paragraphs = "".join(f"<p>{html.escape(p)}</p>" for p in report_text.strip().split("\n") if p.strip())
    note = assessment.public_view().get("note")
    note_tag = f'<p class="note">注：{html.escape(note)}</p>' if note else ""
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>图像质量评估报告</title>
<style>
body {{ font-family: -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif; max-width: 760px; margin: 40px auto; color: #222; line-height: 1.7; padding: 0 16px; }}
img {{ max-width: 100%; border-radius: 6px; }}
table {{ border-collapse: collapse; margin: 16px 0; }}
td {{ border: 1px solid #ddd; padding: 6px 16px; }}
.meta {{ color: #666; font-size: 14px; }}
.note {{ color: #8a6d00; font-size: 14px; }}
</style></head><body>
<h1>图像质量评估报告</h1>
<p class="meta">图片：{html.escape(assessment.image_path)}（{assessment.width}×{assessment.height}）<br>
评估时间：{assessment.created_at}　评估编号：{assessment.id}</p>
{image_tag}
<table><tr><td><b>项目</b></td><td><b>分数（0–100）</b></td></tr>
{rows}
</table>
<h2>报告</h2>
{paragraphs}
{note_tag}
</body></html>
"""


def export_report(assessment: Assessment, report_text: str, reports_dir: Path, fmt: str = "html") -> Path:
    if fmt not in ("html", "md"):
        raise ValueError("format 只能是 html 或 md")
    reports_dir.mkdir(parents=True, exist_ok=True)
    content = to_html(assessment, report_text) if fmt == "html" else to_markdown(assessment, report_text)
    path = reports_dir / f"report-{assessment.id}-{datetime.now():%H%M%S}.{fmt}"
    path.write_text(content, encoding="utf-8")
    return path
