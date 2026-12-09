"""对比度的 mock 实现：按亮度标准差打分，标准差越大层次越丰富。"""

from PIL import Image, ImageStat


def evaluate(image_path: str) -> dict:
    with Image.open(image_path) as img:
        gray = img.convert("L")
        gray.thumbnail((512, 512))
        std = ImageStat.Stat(gray).stddev[0]

    score = min(std / 60, 1.0)
    return {"score": round(score, 4), "luminance_std": round(std, 1)}
