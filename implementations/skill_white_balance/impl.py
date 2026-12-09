from iqagent.vlm_skill import evaluate_attribute


def evaluate(image_path: str) -> dict:
    return evaluate_attribute(image_path, "white_balance")
