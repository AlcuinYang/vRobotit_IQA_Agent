"""整体质量的 mock 实现：用几个简单统计量拼出一个 1–5 分和一段文字解释。"""

from PIL import Image, ImageFilter, ImageStat


def evaluate(image_path: str) -> dict:
    with Image.open(image_path) as img:
        gray = img.convert("L")
        gray.thumbnail((512, 512))

    mean = ImageStat.Stat(gray).mean[0]
    std = ImageStat.Stat(gray).stddev[0]
    sharpness = ImageStat.Stat(gray.filter(ImageFilter.FIND_EDGES)).mean[0]

    exposure_part = max(0.0, 1 - abs(mean - 118) / 118)
    contrast_part = min(std / 60, 1.0)
    detail_part = min(sharpness / 25, 1.0)
    mos = 1 + 4 * (0.4 * exposure_part + 0.3 * contrast_part + 0.3 * detail_part)

    notes = []
    if mean < 95:
        notes.append("画面偏暗，暗部细节保留一般")
    elif mean > 150:
        notes.append("画面偏亮，高光区域细节有损失")
    if std < 35:
        notes.append("明暗层次偏平")
    if detail_part < 0.4:
        notes.append("细节和纹理不够清楚")
    if not notes:
        notes.append("亮度、层次和细节都比较均衡")

    return {"mos": round(mos, 3), "explanation": "；".join(notes) + "。"}
