# PyInstaller 打包配置：macOS 上生成 dist/IQAgent.app，Windows 上生成 dist/IQAgent/IQAgent.exe。
# 用 scripts/build_mac.sh 或 scripts/build_windows.bat 调用，不要直接改 dist 里的东西。
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).parent
VERSION = "0.1.0"
ICON = str(ROOT / "packaging/build" / ("IQAgent.ico" if sys.platform.startswith("win") else "IQAgent.icns"))


def folder(src, dest):
    """把一个文件夹原样带进安装包（跳过 __pycache__ 和 .DS_Store）。"""
    items = []
    for path in (ROOT / src).rglob("*"):
        if path.is_file() and "__pycache__" not in path.parts and path.name != ".DS_Store":
            items.append((str(path), str(Path(dest) / path.relative_to(ROOT / src).parent)))
    return items


datas = (
    [(str(ROOT / "iqagent/web/index.html"), "iqagent/web")]
    + folder("iqagent/web/static", "iqagent/web/static")
    + folder("capabilities", "capabilities")
    + folder("implementations", "implementations")   # _template 也带上，运行时会跳过
    + folder("examples/images", "examples/images")
)

# 能力实现（implementations/*/impl.py）是运行时按路径加载的，PyInstaller 看不到它们的 import，这里手动列出
hiddenimports = collect_submodules("iqagent") + [
    "PIL.Image", "PIL.ImageChops", "PIL.ImageFilter", "PIL.ImageStat", "PIL.ImageOps",
]

a = Analysis(
    [str(ROOT / "packaging/desktop_entry.py")],
    pathex=[str(ROOT)],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "pytest", "_pytest", "IPython", "matplotlib", "numpy.tests"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,      # 文件放在 .app 里，不打成单个可执行文件（单文件每次启动都要解压，慢）
    name="IQAgent",
    console=False,
    argv_emulation=False,
    icon=ICON,
)
coll = COLLECT(exe, a.binaries, a.datas, name="IQAgent")

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="IQAgent.app",
        icon=ICON,
        bundle_identifier="org.iqagent.desktop",
        version=VERSION,
        info_plist={
            "CFBundleDisplayName": "IQAgent",
            "CFBundleShortVersionString": VERSION,
            "NSHighResolutionCapable": True,
            "LSApplicationCategoryType": "public.app-category.photography",
            # 窗口里加载的是本机 http://127.0.0.1 上的页面
            "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
        },
    )
