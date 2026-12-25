"""A file Dev writes under the wrong path is moved or dropped."""

from pathlib import Path

from flowsmith.plan_gate import code_findings
from flowsmith.policy import find_repo_root
from flowsmith.skeletons import ensure_skeletons
from flowsmith.team import remap_written_path


def test_basename_remap_and_drop() -> None:
    creates = ["warehouse/quality.py", "dq/rules.yaml"]
    prior = ["warehouse/dims.py", "warehouse/staging.py"]
    assert remap_written_path("quality.py", creates, prior) == "warehouse/quality.py"
    assert remap_written_path("warehouse/dims.py", creates, prior) is None
    assert remap_written_path("dq/rules.yaml", creates, prior) == "dq/rules.yaml"


def test_streaming_skeleton_defines_the_missing_names(tmp_path: Path) -> None:
    root = find_repo_root()
    spec_path = root / "specs" / "07_streaming_serving.md"
    text = spec_path.read_text(encoding="utf-8")
    body = text.split("---", 2)[2]
    ensure_skeletons(tmp_path, "streaming_serving")
    problems = code_findings(tmp_path, body, "", "streaming_serving")
    missing = [item for item in problems if item.startswith("missing fn")]
    assert missing == []
    assert "def publish_demo" in (tmp_path / "warehouse" / "streaming.py").read_text(encoding="utf-8")
    assert "return len(events)" in (tmp_path / "warehouse" / "streaming.py").read_text(encoding="utf-8")
