"""Regression checks using the small bundled chr17 example inputs."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from cfizz.agent.adapter import CfizzRenderAdapter
from cfizz.agent.figure_spec import FigureSpecValidator
from cfizz.agent.web import create_app


ROOT = Path(__file__).resolve().parents[2]


def _inputs(role: str):
    hics = [ROOT / f"demo/data/{sample}_chr17.mcool" for sample in ("hiPSC_nor", "hiPSC_var")]
    base = ROOT / "demo/output/5_1_primary_analysis_template/1_computation"
    if role == "compartment":
        companions = [base / f"compartment/{sample}/eigenvector.100k.tsv" for sample in ("hiPSC_nor", "hiPSC_var")]
    else:
        companions = [base / f"loop/{sample}/{sample}_chr17.10k.loops.txt" for sample in ("hiPSC_nor", "hiPSC_var")]
    return hics, companions


async def _preview(figure_type: str, role: str, resolution: int):
    hics, companions = _inputs(role)
    assert all(path.exists() for path in hics + companions)
    with TemporaryDirectory() as runtime:
        app = create_app(str(ROOT), runtime)
        body = {
            "session_id": f"preview_{figure_type}", "path": str(ROOT / "demo/data"),
            "source_paths": [str(path) for path in hics + companions],
            "selected_paths": [str(path) for path in hics + companions],
            "figure_type": figure_type, "resolution": resolution,
            "workflow_bindings": [
                {"anchor_path": str(hic), "sample": sample, "companions": {role: str(companion)}}
                for hic, companion, sample in zip(hics, companions, ("hiPSC_nor", "hiPSC_var"))
            ],
            "pairings_confirmed": True, "preview_only": True, "render": False,
        }
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                response = await client.post("/api/sessions/from-dataset", json=body)
            assert response.status_code == 200, response.text
            spec = response.json()["spec"]
            request = CfizzRenderAdapter(app.state.workspace.validator, runtime).build_request(spec)
            return spec, request
        finally:
            app.state.workspace.jobs.shutdown()


def test_compartment_preview_uses_e1_grid_and_parent_sample_names():
    spec, request = asyncio.run(_preview("compartment_multi", "compartment", 10_000))
    assert spec["analysis"]["resolution"] == 100_000
    e1_sources = [item for item in spec["data_sources"] if item["type"] == "compartment_tsv"]
    assert [item["sample"] for item in e1_sources] == ["hiPSC_nor", "hiPSC_var"]
    assert all(item["sample"] in item["label"] for item in e1_sources)
    assert request.entrypoint == "cfizz.api.generate_multi_compartment_from_mcool"
    assert request.kwargs["resolution"] == 100_000
    assert len(request.kwargs["eig_tsv_paths"]) == 2


def test_loop_integrated_multi_binds_each_sample_and_flips_second():
    spec, request = asyncio.run(_preview("loop_integrated_multi", "loops", 10_000))
    assert request.entrypoint == "cfizz.api.quick_plot_integrated"
    assert "vmin" not in request.kwargs and "vmax" not in request.kwargs
    assert request.kwargs["n_tracks"] == 0
    assert request.kwargs["tracks"] == []
    hics = request.kwargs["hics"]
    assert [item["flip_vertical"] for item in hics] == [False, True]
    assert [Path(item["loops_path"]).name for item in hics] == [
        "hiPSC_nor_chr17.10k.loops.txt", "hiPSC_var_chr17.10k.loops.txt",
    ]
    spec["workflow_options"] = {"triangle_ratio": 0.8, "vmin": 0, "vmax": 0.003}
    with TemporaryDirectory() as runtime:
        edited = CfizzRenderAdapter(FigureSpecValidator(), runtime).build_request(spec, inspect_files=False)
    assert edited.kwargs["vmin"] == 0 and edited.kwargs["vmax"] == 0.003
    assert [item["triangle_ratio"] for item in edited.kwargs["hics"]] == [0.8, 0.8]
    assert [item["flip_vertical"] for item in edited.kwargs["hics"]] == [False, True]
    for panel in spec["panels"]:
        for layer in panel["layers"]:
            if layer["kind"] == "hic":
                layer.setdefault("style", {})["flip_vertical"] = False
    with TemporaryDirectory() as runtime:
        edited = CfizzRenderAdapter(FigureSpecValidator(), runtime).build_request(spec, inspect_files=False)
    assert [item["flip_vertical"] for item in edited.kwargs["hics"]] == [False, False]
