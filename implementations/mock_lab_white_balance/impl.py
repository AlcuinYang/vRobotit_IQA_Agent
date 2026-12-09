"""示例特色模型卡片（mock）：只统计接近中性灰的像素，看它们偏红还是偏蓝。"""

from PIL import Image


def evaluate(image_path: str) -> dict:
    with Image.open(image_path) as img:
        rgb = img.convert("RGB")
        rgb.thumbnail((256, 256))
        pixels = list(rgb.getdata())

    # 饱和度低的像素才算“应该是灰色”的区域；没有的话退回用全图
    neutral = [p for p in pixels if max(p) - min(p) < 40 and 30 < sum(p) / 3 < 230] or pixels
    red = sum(p[0] for p in neutral) / len(neutral)
    blue = sum(p[2] for p in neutral) / len(neutral)
    cast = (red - blue) / 255                 # 正数偏暖，负数偏冷

    score = max(0.0, 1 - abs(cast) * 4)
    if cast > 0.06:
        direction = "warm"
    elif cast < -0.06:
        direction = "cool"
    else:
        direction = "neutral"
    return {"score": round(score, 4), "direction": direction, "cast": round(cast, 3),
            "neutral_ratio": round(len(neutral) / len(pixels), 3)}
