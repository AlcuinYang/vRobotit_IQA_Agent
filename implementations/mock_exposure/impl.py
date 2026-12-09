"""曝光的 mock 实现：按画面平均亮度打分。离 118（中灰附近）越远分越低。"""

from PIL import Image, ImageStat


def evaluate(image_path: str) -> dict:
    with Image.open(image_path) as img:
        gray = img.convert("L")
        gray.thumbnail((512, 512))          # mock 自己缩小以加快速度；框架传进来的是原图
        mean = ImageStat.Stat(gray).mean[0]  # 0–255

    score = max(0.0, 1 - abs(mean - 118) / 118)
    if mean < 95:
        direction = "dark"
    elif mean > 150:
        direction = "bright"
    else:
        direction = "normal"
    return {"score": round(score, 4), "direction": direction, "mean_luminance": round(mean, 1)}
