"""白平衡的 mock 实现：红通道明显高于蓝通道视为偏暖，反之偏冷。"""

from PIL import Image, ImageStat


def evaluate(image_path: str) -> dict:
    with Image.open(image_path) as img:
        rgb = img.convert("RGB")
        rgb.thumbnail((512, 512))
        r, g, b = ImageStat.Stat(rgb).mean

    cast = (r - b) / (r + b + 1e-6)          # 大于 0 偏暖，小于 0 偏冷
    score = 5 - min(abs(cast) * 20, 4)        # 1–5 分
    if cast > 0.06:
        label = "暖"
    elif cast < -0.06:
        label = "冷"
    else:
        label = "中性"
    return {"result": {"score": round(score, 3), "cast": label}, "rb_ratio": round(cast, 4)}
