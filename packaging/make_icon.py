"""从 packaging/icon.png 生成客户端图标：macOS 用 IQAgent.icns，Windows 用 IQAgent.ico。只在打包时运行。

换图标：替换 packaging/icon.png（正方形、透明背景的 PNG，建议 1024 像素以上），重新打包即可。
"""

import shutil
import subprocess
import sys
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "icon.png"
BUILD = HERE / "build"


def artwork() -> Image.Image:
    """裁掉四周的透明边，放在正方形画布中央。"""
    image = Image.open(SOURCE).convert("RGBA")
    box = image.getchannel("A").getbbox() or (0, 0, image.width, image.height)
    image = image.crop(box)
    side = max(image.size)
    square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    square.paste(image, ((side - image.width) // 2, (side - image.height) // 2))
    return square


def framed(art: Image.Image, size: int, fill: float) -> Image.Image:
    """把图标缩放到画布的 fill 比例，四周留透明边。"""
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    inner = max(1, round(size * fill))
    canvas.paste(art.resize((inner, inner), Image.LANCZOS), ((size - inner) // 2, (size - inner) // 2))
    return canvas


def main() -> int:
    BUILD.mkdir(parents=True, exist_ok=True)
    art = artwork()

    # Windows 图标基本铺满
    framed(art, 256, 0.96).save(BUILD / "IQAgent.ico",
                                sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    if sys.platform != "darwin":
        print(BUILD / "IQAgent.ico")
        return 0

    # macOS 图标按系统规范四周留白（图形约占 1024 画布中的 824），和程序坞里其他图标一样大
    iconset = BUILD / "IQAgent.iconset"
    shutil.rmtree(iconset, ignore_errors=True)
    iconset.mkdir(parents=True)
    for base in (16, 32, 128, 256, 512):
        framed(art, base, 0.805).save(iconset / f"icon_{base}x{base}.png")
        framed(art, base * 2, 0.805).save(iconset / f"icon_{base}x{base}@2x.png")
    target = BUILD / "IQAgent.icns"
    subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(target)], check=True)
    print(target)
    return 0


if __name__ == "__main__":
    sys.exit(main())
