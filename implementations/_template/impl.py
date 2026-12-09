"""能力实现模板。

只需要实现 evaluate：输入一张图片的路径（原始文件，未经缩放或重新压缩），
返回一个 dict，字段名和 manifest.yaml 的 output 段对应即可。

可以在这里加载模型、调用已部署的接口，或者跑任何算法。
写完后运行  iqagent check 你的实现名  自查。
"""


def evaluate(image_path: str) -> dict:
    # TODO: 换成你的模型
    score = 0.5
    return {"score": score}
