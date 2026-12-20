"""Compare saved IQAgent outputs to the original run.py outputs."""

import argparse
import base64
import gzip
import io
import json
from pathlib import Path

import numpy as np


def decode_array(data):
    return np.load(io.BytesIO(gzip.decompress(base64.b64decode(data, validate=True))), allow_pickle=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("record", type=Path)
    parser.add_argument("baseline", type=Path)
    args = parser.parse_args()

    record = json.loads(args.record.read_text())
    [result] = record["results"]
    for key, expected in {
        "status": "ok",
        "mock": False,
        "capability": "exposure-pixel.single",
        "implementation": "pieanet2",
        "implementation_version": "k8-j2-iid-v1",
        "score": None,
        "direction": None,
    }.items():
        if result[key] != expected:
            raise ValueError(f"{key}: expected {expected!r}, got {result[key]!r}")
    raw = result["raw_output"]
    if raw["encoding"] != "base64+gzip+npy":
        raise ValueError("Unexpected array encoding")

    residual = decode_array(raw["residual_rgb"])
    original = np.load(args.baseline / "residual.npy", allow_pickle=False)
    if residual.shape != (256, 256, 3) or residual.dtype != np.float32:
        raise ValueError("Unexpected residual shape or dtype")
    np.testing.assert_array_equal(raw["residual_shape"], list(residual.shape))
    np.testing.assert_allclose(residual, original, rtol=1e-5, atol=1e-6)
    np.testing.assert_allclose(raw["residual_rgb_mean"], residual.mean(dtype=np.float64))

    masks = decode_array(raw["zep_optimized_masks"])
    if raw["zep_zone_order"] != ["shadow", "mid_tone", "highlight"]:
        raise ValueError("Unexpected zone order")
    with np.load(args.baseline / "zep.npz", allow_pickle=False) as zones:
        np.testing.assert_array_equal(masks, zones["optimized_masks"])
    np.testing.assert_array_equal(raw["zep_zone_pixel_counts"], masks.sum(axis=(1, 2)))
    print(
        f"{record['id']} {record['width']}x{record['height']} "
        f"{result['elapsed_ms']}ms max_abs_error={np.max(np.abs(residual - original)):.8g} "
        f"mean={raw['residual_rgb_mean']:.6f} zones={raw['zep_zone_pixel_counts']}"
    )


if __name__ == "__main__":
    main()
