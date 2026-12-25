#!/bin/zsh
set -eu
cd "${0:A:h:h}"
url=http://127.0.0.1:8765
if /usr/sbin/lsof -nP -iTCP@127.0.0.1:8765 -sTCP:LISTEN >/dev/null; then
  if curl -fsS --noproxy 127.0.0.1 -m 3 "$url/api/info" | .venv/bin/python -c 'import sys,json; d=json.load(sys.stdin); sys.exit(not (d.get("mode")=="llm" and any(s.get("label")=="批量画质质检" for s in d.get("scenarios",[]))))'; then
    echo "已运行在线场景版 $url"
    open "$url"
    exit 0
  fi
  echo "本机 8765 仍被占用，请在旧版 IQAgent 的终端按 Control+C 停止旧版后重试。"
  exit 1
fi
if [[ -n "${HTTPS_PROXY:-${https_proxy:-}}" ]] && ! .venv/bin/python -c 'import socksio' 2>/dev/null; then
  [[ "${ALL_PROXY:-}" != socks* ]] || unset ALL_PROXY
  [[ "${all_proxy:-}" != socks* ]] || unset all_proxy
fi
.venv/bin/python -c 'from iqagent.web.server import WebApp; app=WebApp(offline=False); assert not app.offline, "未加载在线模型配置"; print("在线模型", app.hub.settings.llm_model)'
echo "IQAgent 在线场景版 $url  请保留本窗口，按 Control+C 退出。"
(
  for i in {1..30}; do
    if curl -fsS --noproxy 127.0.0.1 -m 1 "$url/api/info" 2>/dev/null | grep -q '"scenarios"'; then open "$url"; break; fi
    sleep 0.4
  done
) &
exec .venv/bin/python -u -m iqagent web --host 127.0.0.1 --port 8765
