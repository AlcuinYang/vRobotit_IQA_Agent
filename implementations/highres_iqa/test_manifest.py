"""Contract regressions; these examples do not substitute for real inference."""
from pathlib import Path
import subprocess
import sys

from iqagent.implementations import load_implementation


def test_original_score_mapping():
    impl = load_implementation(Path(__file__).parent)
    assert impl.id == "highres-iqa" and impl.capability == "overall.single"
    assert impl.mock is False and impl.kind == "lab_model"
    result = impl.parse({"result": {"overall_quality": 7.129601240158081},
                         "explanation": "整体质量分数：7.1296"})
    assert result.score == 71 and result.direction is None
    assert result.explanation == "整体质量分数：7.1296"


def test_regions_and_sizes_are_rejected():
    impl = load_implementation(Path(__file__).parent)
    assert impl.check_applicable(3840, 2560, "JPEG") is None
    assert impl.check_applicable(640, 480, "PNG", is_region=True)
    assert impl.check_applicable(479, 640, "JPEG")
    assert impl.check_applicable(8193, 480, "JPEG")
    assert impl.check_applicable(640, 480, "GIF")


def test_adapter_installation_preserves_identical_files(tmp_path):
    original = tmp_path / "overall_iqa"
    original.mkdir()
    for name in ["overall_iqa_eval.py", "models.py"]:
        (original / name).write_text("# existing model code\n")
    installer = Path(__file__).parent / "install_model_adapter.py"
    for _ in range(2):
        subprocess.run([sys.executable, str(installer), "--model-root", str(tmp_path)], check=True)
    assert (tmp_path / "iqagent_integration/server.py").read_bytes() == (installer.parent / "model_adapter/server.py").read_bytes()
    assert (original / "models.py").read_text() == "# existing model code\n"


def test_adapter_installation_rejects_conflicts_before_writing(tmp_path):
    original = tmp_path / "overall_iqa"
    original.mkdir()
    for name in ["overall_iqa_eval.py", "models.py"]:
        (original / name).write_text("# existing model code\n")
    destination = tmp_path / "iqagent_integration"
    destination.mkdir()
    (destination / "runtime.py").write_text("# author's existing edit\n")
    result = subprocess.run([sys.executable, str(Path(__file__).parent / "install_model_adapter.py"),
                             "--model-root", str(tmp_path)], capture_output=True, text=True)
    assert result.returncode != 0
    assert (destination / "runtime.py").read_text() == "# author's existing edit\n"
    assert not (destination / "server.py").exists()
