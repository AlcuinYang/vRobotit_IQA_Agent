"""色彩的 mock 实现：Hasler–Süsstrunk 色彩丰富度，数值越大色彩越鲜明。"""

from PIL import Image, ImageChops, ImageStat


def evaluate(image_path: str) -> dict:
    with Image.open(image_path) as img:
        rgb = img.convert("RGB")
        rgb.thumbnail((256, 256))
    r, g, b = rgb.split()

    rg = ImageChops.subtract(r, g, offset=128)                       # R - G，平移 128 防止负数被截断
    yb = ImageChops.subtract(ImageChops.add(r, g, scale=2), b, offset=128)  # (R + G) / 2 - B
    rg_stat, yb_stat = ImageStat.Stat(rg), ImageStat.Stat(yb)

    std = (rg_stat.stddev[0] ** 2 + yb_stat.stddev[0] ** 2) ** 0.5
    mean = ((rg_stat.mean[0] - 128) ** 2 + (yb_stat.mean[0] - 128) ** 2) ** 0.5
    colorfulness = std + 0.3 * mean
    return {"colorfulness": round(colorfulness, 2)}
