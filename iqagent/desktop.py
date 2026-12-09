"""桌面客户端：在后台启动本地网页服务，再用一个独立窗口打开它。

打包成 IQAgent.app 后双击运行的就是这里的 main()。源码里也可以直接试：iqagent desktop

- 服务只监听本机 127.0.0.1，端口固定用 8766（被占用时换一个空闲端口）。
  端口固定是因为会话列表存在页面的本地存储里，端口一变，页面就当成另一个网站，之前的会话列表就看不到了。
- 窗口用 pywebview（macOS 上就是系统自带的 WebKit）。没装 pywebview 时退回到用默认浏览器打开。
- 打包后的程序没有终端，运行日志写到用户目录下的 iqagent.log，出问题时看这个文件。
"""

import socket
import sys
import threading
import webbrowser
from http.server import ThreadingHTTPServer

from .config import FROZEN, user_dir

PREFERRED_PORT = 8766


def _redirect_output_to_log() -> None:
    """打包后的程序没有终端，把 print 和报错写进日志文件。"""
    folder = user_dir()
    folder.mkdir(parents=True, exist_ok=True)
    log = open(folder / "iqagent.log", "a", encoding="utf-8", buffering=1)
    sys.stdout = log
    sys.stderr = log


def _make_server():
    from .web.server import WebApp, allowed_hosts_for, make_handler

    app = WebApp(offline=False, desktop=True)  # 有 key 就连大模型，没有就先离线，设置页填了再切换
    handler = make_handler(app, allowed_hosts_for("127.0.0.1"))
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PREFERRED_PORT), handler)
    except OSError:
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)  # 0 = 让系统挑一个空闲端口
    return app, server


def _wait_until_listening(port: int) -> None:
    for _ in range(50):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            threading.Event().wait(0.1)


def main() -> int:
    if FROZEN:
        _redirect_output_to_log()

    app, server = _make_server()
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    _wait_until_listening(port)
    print(f"IQAgent 客户端已启动：{url}（{'离线演示模式' if app.offline else app.hub.settings.llm_model}）")

    try:
        import webview
    except ImportError:
        print("没有安装 pywebview，改用默认浏览器打开。关闭本程序请按 Ctrl+C。")
        webbrowser.open(url)
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass
        server.shutdown()
        return 0

    webview.settings["ALLOW_DOWNLOADS"] = True
    webview.create_window(
        "IQAgent",
        url,
        width=1280,
        height=840,
        min_size=(960, 640),
        text_select=True,            # 报告里的文字要能选中复制
        background_color="#FAF9F6",  # 和页面底色一致，打开时不闪白
    )
    # private_mode=False：保留页面的本地存储（会话列表、明暗主题），下次打开还在
    webview.start(private_mode=False, storage_path=str(user_dir() / "webview"))
    server.shutdown()  # 关掉窗口就退出
    return 0


if __name__ == "__main__":
    sys.exit(main())
