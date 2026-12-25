#!/bin/zsh
set -eu
cd "${0:A:h:h}"
url=http://127.0.0.1:18766
if curl -fsS --noproxy 127.0.0.1 --max-time 2 "$url/api/info" 2>/dev/null | grep -q '"scenarios"'; then
  echo "IQAgent 已运行 $url"
  open "$url"
  exit 0
fi
export IQAGENT_DATA_DIR="${IQAGENT_DATA_DIR:-$PWD/data/preview}"
echo "IQAgent 离线演示 $url"
echo "演示期间请保持此窗口打开，按 Control+C 停止。"
if [[ -t 1 ]]; then
  (for i in {1..30}; do
    if curl -fsS --noproxy 127.0.0.1 --max-time 1 "$url/api/info" >/dev/null 2>&1; then open "$url"; break; fi
    sleep 0.4
  done) &
fi
exec .venv/bin/python -u -m iqagent web --offline --host 127.0.0.1 --port 18766
