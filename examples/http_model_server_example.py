"""实验室模型 HTTP 服务端最小参考模板（部署在 GPU 服务器上供 IQAgent 远程调用）。

为什么推荐 HTTP 方式：
- 每个论文模型可以使用各自独立的 Conda / PyTorch / CUDA 环境部署在实验室 GPU 服务器上，
  与 IQAgent 主进程完全解耦，彻底避免依赖冲突与显存争抢。
- 接入者只需在服务器上启动本服务，然后在 IQAgent 里填写 manifest.yaml（连 impl.py 都不用写）。

运行方式（服务器）：
    python examples/http_model_server_example.py --host 0.0.0.0 --port 9000

支持接口：
- POST /predict   接收 multipart/form-data 的 `image` 字段（单图 / 局部裁剪图），返回 JSON
- POST /compare   接收 multipart/form-data 的 `image` 与 `image_b` 字段（原生双图对比），返回 JSON
"""

import argparse
import cgi
import io
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image


# ====================================================================
# 在进程启动时加载一次你的 PyTorch / 深度学习模型权重（示例用亮度计算代替）
# ====================================================================
def predict_single(img: Image.Image) -> dict:
    gray = img.convert("L")
    hist = gray.histogram()
    total = max(1, sum(hist))
    mean_luma = sum(i * c for i, c in enumerate(hist)) / (total * 255.0)

    if mean_luma < 0.35:
        direction = "dark"
    elif mean_luma > 0.72:
        direction = "bright"
    else:
        direction = "normal"

    # 示例原始分数范围 [0, 1]
    score = round(max(0.0, 1.0 - abs(mean_luma - 0.52) * 1.8), 4)
    return {"score": score, "direction": direction}


def predict_pair(img_a: Image.Image, img_b: Image.Image) -> dict:
    res_a = predict_single(img_a)
    res_b = predict_single(img_b)
    diff = res_b["score"] - res_a["score"]
    winner = "tie" if abs(diff) < 0.05 else ("b" if diff > 0 else "a")
    return {
        "score_a": res_a["score"],
        "score_b": res_b["score"],
        "winner": winner,
        "explanation": f"服务端成对比较：A={res_a['score']:.3f}, B={res_b['score']:.3f}",
    }


class ModelServerHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        try:
            form = cgi.FieldStorage(
                fp=self.rfile,
                headers=self.headers,
                environ={"REQUEST_METHOD": "POST", "CONTENT_TYPE": self.headers.get("Content-Type", "")},
            )
            if self.path == "/predict":
                if "image" not in form:
                    return self._reply(400, {"error": "missing file field 'image'"})
                raw_bytes = form["image"].file.read()
                with Image.open(io.BytesIO(raw_bytes)) as img:
                    result = predict_single(img)
                return self._reply(200, result)

            if self.path == "/compare":
                if "image" not in form or "image_b" not in form:
                    return self._reply(400, {"error": "missing 'image' or 'image_b'"})
                with Image.open(io.BytesIO(form["image"].file.read())) as ia, \
                     Image.open(io.BytesIO(form["image_b"].file.read())) as ib:
                    result = predict_pair(ia, ib)
                return self._reply(200, result)

            self._reply(404, {"error": f"unknown endpoint {self.path}"})
        except Exception as err:
            self._reply(500, {"error": f"{type(err).__name__}: {err}"})

    def _reply(self, status: int, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="IQAgent 远程模型 HTTP 服务示例")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9000)
    args = parser.parse_args()
    print(f"Model HTTP Server listening on http://{args.host}:{args.port} (/predict, /compare)")
    ThreadingHTTPServer((args.host, args.port), ModelServerHandler).serve_forever()
