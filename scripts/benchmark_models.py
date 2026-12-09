"""多模态基础评估模型对比测试脚本。

用法（配置好 IQAgent/.env 后运行）：
    .venv/bin/python scripts/benchmark_models.py
    .venv/bin/python scripts/benchmark_models.py --models gemini-2.5-flash claude-sonnet-5-5
"""

import argparse
import json
import sys
from pathlib import Path

from iqagent.config import REPO_ROOT, load_settings
from iqagent.vlm_skill import evaluate_all_attributes

DEFAULT_MODELS = [
    "gemini-2.5-flash",
    "gemini-3.1-pro-preview",
    "gpt-6.2-sol",
    "claude-opus-5-5",
    "claude-sonnet-5-5",
    "deepseek-v4.1-flash",
]

TEST_CASES = [
    ("dark.jpg", {"exposure": "dark"}),
    ("warm.jpg", {"white_balance": "warm"}),
    ("normal.jpg", {"exposure": "normal", "white_balance": "neutral"}),
]


def run_benchmark(models):
    settings = load_settings()
    api_key = settings.vlm_api_key or settings.llm_api_key
    base_url = settings.vlm_base_url or settings.llm_base_url
    if not api_key:
        print("错误：未找到 API Key。请先复制 .env.example 为 .env 并填入 IQAGENT_LLM_API_KEY。")
        sys.exit(1)

    img_dir = REPO_ROOT / "examples" / "images"
    print(f"Base URL: {base_url}")
    print(f"测试图片: {', '.join(name for name, _ in TEST_CASES)}\n")

    summary_rows = []
    full_report = {}

    for model in models:
        print(f"==> 测试模型: {model} ...", flush=True)
        model_results = {}
        latencies = []
        prompt_toks = 0
        comp_toks = 0
        checks_total = 0
        checks_ok = 0
        error_msg = ""

        for fname, expected_dirs in TEST_CASES:
            path = img_dir / fname
            try:
                res = evaluate_all_attributes(
                    str(path),
                    api_key=api_key,
                    base_url=base_url,
                    model=model,
                    use_cache=False,
                    timeout=90.0,
                )
                meta = res["_meta"]
                latencies.append(meta["elapsed_ms"] / 1000.0)
                usage = meta.get("usage") or {}
                prompt_toks += usage.get("prompt_tokens") or 0
                comp_toks += usage.get("completion_tokens") or 0

                for attr, exp_dir in expected_dirs.items():
                    checks_total += 1
                    if res[attr].get("direction") == exp_dir:
                        checks_ok += 1

                model_results[fname] = res
                print(
                    f"    {fname:<10} {meta['elapsed_ms']/1000:.2f}s | "
                    f"整体={res['overall']['score']} 曝光={res['exposure']['score']}({res['exposure']['direction']}) "
                    f"对比={res['contrast']['score']} 白平衡={res['white_balance']['score']}({res['white_balance']['direction']}) "
                    f"色彩={res['color']['score']}",
                    flush=True,
                )
            except Exception as err:
                error_msg = f"{type(err).__name__}: {str(err).splitlines()[0][:100]}"
                model_results[fname] = {"error": error_msg}
                print(f"    {fname:<10} 失败 -> {error_msg}", flush=True)
                break

        full_report[model] = model_results
        if latencies and not error_msg:
            avg_s = sum(latencies) / len(latencies)
            scores_str = " / ".join(
                str(model_results[fn]["overall"]["score"]) for fn, _ in TEST_CASES
            )
            summary_rows.append((
                model,
                "通过",
                f"{avg_s:.2f}s",
                f"{prompt_toks} / {comp_toks}",
                f"{checks_ok}/{checks_total}",
                scores_str,
            ))
        else:
            summary_rows.append((model, "失败", "—", "—", "—", error_msg or "未知错误"))

    print("\n### 对比汇总（overall 分数顺序：dark / warm / normal）\n")
    print("| 模型 | 状态 | 平均耗时 | 总 Tokens (入/出) | 偏向命中 | 整体分 (暗/暖/常) |")
    print("|---|---|---|---|---|---|")
    for row in summary_rows:
        print("| " + " | ".join(row) + " |")

    out_path = settings.data_dir / "benchmark_models.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(full_report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n完整原始结果已保存到：{out_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="对比测试多个多模态模型在 IQA 基础属性上的表现")
    parser.add_argument("--models", nargs="+", default=DEFAULT_MODELS, help="要测试的模型名列表")
    args = parser.parse_args()
    run_benchmark(args.models)
