"""Install public adapter sources beside the author's existing model code.

Existing different files cause an error before any file is written.
No model source, checkpoint, credentials or environment is installed here.
"""
import argparse
from pathlib import Path
import shutil


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model-root", type=Path, required=True)
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    root = args.model_root.expanduser().resolve(strict=True)
    required = [root / "overall_iqa/overall_iqa_eval.py", root / "overall_iqa/models.py"]
    if not all(path.is_file() for path in required):
        parser.error("model root must contain the author's existing overall_iqa inference package")
    source = Path(__file__).resolve().parent / "model_adapter"
    destination = root / "iqagent_integration"
    files = sorted(path for path in source.iterdir() if path.is_file())
    conflicts = [path.name for path in files if (destination / path.name).exists()
                 and (destination / path.name).read_bytes() != path.read_bytes()]
    if conflicts:
        parser.error("existing adapter files differ; preserve and review them before installation: " + ", ".join(conflicts))
    if not args.check_only:
        destination.mkdir(exist_ok=True)
        for path in files:
            if not (destination / path.name).exists():
                shutil.copyfile(path, destination / path.name)
    print("Adapter files verified" if args.check_only else "Adapter files installed; existing files preserved")


if __name__ == "__main__":
    main()
