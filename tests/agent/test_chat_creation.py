"""New plots must work through the normal user session and chat endpoints."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from cfizz.agent.creation import infer_type
from cfizz.agent.jobs import RenderOutcome
from cfizz.agent.planner import DeepSeekPlanner, RuleFirstPlanner
from cfizz.agent.web import create_app

ROOT = Path(__file__).resolve().parents[2]
DEMO = ROOT / "demo" / "data"
MATRIX = str(DEMO / "hiPSC_nor_chr17.mcool")
TRACKS = [str(DEMO / name) for name in (
    "hiPSC_nor_ATAC-Seq_chr17_mean.bw", "hiPSC_nor_CUTTag-H3K27ac_chr17_mean.bw", "FOXJ1.gtf")]
PLOT = "Plot a triangular Hi-C heatmap of chr17:75.4–76.34 Mb at 10 kb. Export PNG and PDF."


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = create_app(str(ROOT), str(tmp_path))
    with TestClient(app) as client:
        assert client.post("/api/sessions/blank", json={"session_id": "test"}).status_code == 200
        yield client


def send(client, message=PLOT, files=(MATRIX,), **kw):
    body = dict(message=message, language="en", provider="local", render=False,
                dataset_selection=dict(dataset_path=str(DEMO), selected_paths=files))
    response = client.post("/api/sessions/test/chat", json={**body, **kw})
    assert response.status_code == 200, response.text
    return response.json()


def test_confirm_once_and_edit(client):
    svc = client.app.state.workspace
    with patch.object(svc.jobs, "render_function", return_value=RenderOutcome(True, [], None)), \
            patch.object(svc, "submit_render", wraps=svc.submit_render) as submit:
        preview = send(client, render=True)
        assert preview["intent"]["requires_confirmation"] and preview["job"] is None
        assert preview["spec"]["metadata"]["draft"]
        assert send(client, files=TRACKS, confirm_scientific_change=True)["intent"]["action"] == "clarify"
        result = send(client, render=True, confirm_scientific_change=True)
        assert result["job"]["job_id"] == send(client, render=True, confirm_scientific_change=True)["job"]["job_id"]
        assert submit.call_count == 1
    spec = result["spec"]
    assert spec["figure_type"] == "hic_triangle" and not spec["metadata"].get("draft")
    assert spec["viewport"]["start"] == 75400000 and spec["viewport"]["end"] == 76340000
    assert spec["analysis"]["resolution"] == 10000
    assert spec["export"]["formats"] == ["png", "pdf"]
    assert [s["path"] for s in spec["data_sources"]] == [MATRIX]
    assert send(client, "undo")["spec"]["metadata"]["draft"]
    assert send(client, "redo")["spec"]["data_sources"] == spec["data_sources"]
    change = "Change the resolution to 100 kb"
    assert send(client, change)["intent"]["requires_confirmation"]
    edited = send(client, change, confirm_scientific_change=True)
    assert edited["spec"]["analysis"]["resolution"] == 100000
    assert edited["spec"]["viewport"] == spec["viewport"]


def test_selected_tracks(client):
    files = [MATRIX, *TRACKS]
    msg = "画一张 Hi-C 多组学整合图，包括 ATAC、H3K27ac 和基因轨道，chr17:75.4–76.34 Mb，分辨率 10 kb，导出 SVG/PDF"
    preview = send(client, msg, files, language="zh-CN")
    assert preview["intent"]["requires_confirmation"], preview["intent"]
    spec = send(client, msg, files, language="zh-CN", confirm_scientific_change=True)["spec"]
    assert spec["figure_type"] == "tracks_integrated"
    assert {source["path"] for source in spec["data_sources"]} == set(files)
    assert spec["export"]["formats"] == ["svg", "pdf"]


def test_bad_inputs_leave_draft_unchanged(client):
    for msg, files in [(PLOT, []), (PLOT, ["/etc/hosts"]), (PLOT, [str(DEMO)]),
                       (PLOT.replace("10 kb", "17 kb"), [MATRIX]),
                       (PLOT.replace("76.34", "95.34"), [MATRIX]),
                       (PLOT.replace("76.34", "75.4"), [MATRIX]),
                       (PLOT.replace("triangular Hi-C", "compartment"), [MATRIX])]:
        result = send(client, msg, files)
        assert result["intent"]["action"] == "clarify", result["intent"]
        assert result["job"] is None and result["version_id"] == "v0001"
        assert not result["spec"]["data_sources"]


def test_deepseek_receives_only_selected_files(client):
    plan = dict(figure_type="hic_square", chrom="chr17", start=75400000, end=76340000, resolution=10000)
    mock = AsyncMock(return_value=SimpleNamespace(choices=[
        SimpleNamespace(message=SimpleNamespace(content=json.dumps(plan)))]))
    ai = DeepSeekPlanner(client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=mock))))
    client.app.state.workspace.planner_registry.planners["deepseek"] = RuleFirstPlanner(ai)
    msg = PLOT.replace("triangular", "square")
    first = send(client, msg, provider="deepseek", workspace_context={"files": [{"name": "hidden.bw"}]})
    assert first["intent"]["requires_confirmation"], first["intent"]
    result = send(client, msg, provider="deepseek", confirm_scientific_change=True)
    assert result["spec"]["figure_type"] == "hic_square"
    assert mock.await_count == 1
    prompt = mock.call_args.kwargs["messages"][1]["content"]
    assert "hidden.bw" not in prompt and str(DEMO) not in prompt and Path(MATRIX).name in prompt


@pytest.mark.parametrize("phrase,kind", [
    ("triangular Hi-C", "hic_triangle"), ("square Hi-C", "hic_square"),
    ("compare square Hi-C", "hic_multi"), ("compare triangular Hi-C", "hic_triangle_multi"),
    ("compartments", "compartment"), ("TADs", "tad_insulation"),
    ("loop heatmap", "loop_heatmap"), ("integrated loop heatmap", "loop_integrated"),
    ("compare compartments", "compartment_multi"), ("compare TADs", "tad_multi"),
    ("compare loops", "loop_multi"), ("compare integrated loops", "loop_integrated_multi"),
    ("Hi-C and ATAC", "tracks_integrated"), ("signal tracks", "tracks_mixed"),
])
def test_type_inference(phrase, kind):
    assert infer_type(phrase, None) == kind


def test_layout_and_signal_order(client):
    files = [MATRIX, *TRACKS]
    msg = ("Plot an integrated multi-omics Hi-C view at chr17:75.4–76.34 Mb at 10 kb. "
           "Track order: H3K27ac, ATAC; share the y-axis by assay; ATAC blue and H3K27ac orange; total width 180 mm; export PDF and SVG.")
    preview = send(client, msg, files)
    assert preview["intent"]["requires_confirmation"], preview["intent"]
    spec = send(client, msg, files, confirm_scientific_change=True)["spec"]
    assert spec["export"]["preserve_canvas"]
    layout = spec["layout"]
    assert layout["width_cm"] + layout["left_margin_cm"] + layout["right_margin_cm"] == 18
    signals = [layer for panel in spec["panels"] for layer in panel["layers"] if layer["kind"] == "bigwig"]
    assert "H3K27ac" in signals[0]["label"]
    assert "ATAC" in signals[1]["label"]
    assert [s["style"]["color"] for s in signals] == ["#E69F00", "#0072B2"]
    assert signals[0]["style"]["y_scale_group"] != signals[1]["style"]["y_scale_group"]
