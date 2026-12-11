#!/bin/bash
# 打包 macOS 客户端：生成 dist/IQAgent.app 和可以发给别人的 dist/IQAgent-<版本>-mac.dmg
# 用法：在仓库根目录运行 scripts/build_mac.sh
set -euo pipefail
cd "$(dirname "$0")/.."

PY=.venv/bin/python
VERSION=$($PY -c "import iqagent; print(iqagent.__version__)")
ARCH=$(uname -m)

echo "== 安装打包依赖"
if $PY -m pip --version >/dev/null 2>&1; then
  $PY -m pip install -q -e ".[build]"
elif command -v uv >/dev/null 2>&1 || [ -x /opt/homebrew/bin/uv ]; then
  UV=$(command -v uv || echo /opt/homebrew/bin/uv)
  "$UV" pip install -q --python "$PY" -e ".[build]"
else
  echo "错误：.venv 中没有 pip，且未找到 uv。" >&2
  exit 1
fi

echo "== 生成图标"
$PY packaging/make_icon.py >/dev/null

echo "== 打包（几分钟）"
$PY -m PyInstaller --noconfirm --clean \
  --distpath dist --workpath packaging/build/pyinstaller \
  packaging/IQAgent.spec

echo "== 制作 dmg"
STAGE=packaging/build/dmg
rm -rf "$STAGE" && mkdir -p "$STAGE"
cp -R dist/IQAgent.app "$STAGE/"
ln -s /Applications "$STAGE/应用程序"
DMG="dist/IQAgent-${VERSION}-mac-${ARCH}.dmg"
rm -f "$DMG"
hdiutil create -quiet -volname "IQAgent" -srcfolder "$STAGE" -ov -format UDZO "$DMG"

echo
echo "完成："
du -sh dist/IQAgent.app "$DMG"
