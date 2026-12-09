"""示例特色模型卡片（mock）：看亮度直方图里有多少像素被压到纯黑或推到纯白，再结合中位亮度打分。"""

from PIL import Image


def evaluate(image_path: str) -> dict:
    with Image.open(image_path) as img:
        gray = img.convert("L")
        gray.thumbnail((512, 512))
        hist = gray.histogram()
    total = sum(hist)
    shadows = sum(hist[:16]) / total          # 接近纯黑的像素比例
    highlights = sum(hist[240:]) / total      # 接近纯白的像素比例
    running, median = 0, 0
    for value, count in enumerate(hist):
        running += count
        if running >= total / 2:
            median = value
            break

    score = max(0.0, 1 - abs(median - 120) / 130 - 1.5 * (shadows + highlights))
    if median < 90 or shadows > 0.25:
        direction = "dark"
    elif median > 160 or highlights > 0.25:
        direction = "bright"
    else:
        direction = "normal"
    return {"score": round(score, 4), "direction": direction,
            "median": median, "shadow_clip": round(shadows, 3), "highlight_clip": round(highlights, 3)}
