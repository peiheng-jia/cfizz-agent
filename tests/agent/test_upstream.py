"""Backend selection must not change the requested export or display options."""
from pathlib import Path
import sys

import pytest

from cfizz.agent import upstream


def test_explicit_source_must_match_pin(tmp_path, monkeypatch):
    monkeypatch.setenv("CFIZZ_CANONICAL_ROOT", str(tmp_path))
    with pytest.raises(ValueError, match=upstream.COMMIT):
        upstream.configured_root()


def test_offline_install_is_verified_and_idempotent(tmp_path, monkeypatch):
    src = tmp_path / "source"
    package = src / "src" / "cfizz"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("version = 1\n")
    target = tmp_path / "installed"
    monkeypatch.setattr(upstream, "SOURCE_DIGEST", upstream.digest(src))
    backup = package / "simple_bak_0702.py"
    backup.write_text("unused = True\n")
    assert upstream.verify(src) == src
    monkeypatch.setattr(upstream, "default_root", lambda: target)
    monkeypatch.setattr(sys, "argv", ["install", "--from-checkout", str(src)])
    monkeypatch.delenv("CFIZZ_CANONICAL_ROOT", raising=False)
    monkeypatch.setattr(upstream.sysconfig, "get_path", lambda key: str(tmp_path / "empty"))
    assert upstream.configured_root() is None
    upstream.install()
    upstream.install()
    assert upstream.configured_root() == target
    assert not (target / "src/cfizz" / backup.name).exists()
    (package / "unexpected.py").write_text("extra = True\n")
    with pytest.raises(ValueError):
        upstream.verify(src)
    (target / "src/cfizz/__init__.py").write_text("version = 2\n")
    with pytest.raises(ValueError):
        upstream.configured_root()


def test_upgrade_help_works_without_an_installed_entry_point(monkeypatch, capsys):
    from cfizz.agent import cli

    monkeypatch.setattr(upstream, "configured_root", lambda: None)
    monkeypatch.setattr(cli.shutil, "which", lambda cmd: None)
    monkeypatch.setenv("CFIZZ_CANONICAL_ROOT", "/old/checkout")
    assert not cli.check_installation()
    error = capsys.readouterr().err
    assert "unset CFIZZ_CANONICAL_ROOT" in error
    assert 'python -m pip install --upgrade -e ".[agent]"' in error
    assert "python -m cfizz.agent.upstream --from-checkout" in error


def test_all_profiles_require_the_same_verified_source(monkeypatch):
    from cfizz.agent.figure_types import READY_FIGURE_TYPE_IDS

    root = Path("reference")
    monkeypatch.setattr(upstream, "configured_root", lambda: root)
    assert upstream.SUPPORTED_TYPES == READY_FIGURE_TYPE_IDS
    spec = {"analysis": {"shared_color_scale": False}, "layout": {"font_size": 7},
            "export": {"formats": ["svg", "png", "pdf"]}}
    for kind in READY_FIGURE_TYPE_IDS:
        assert upstream.select_backend(kind, spec) == root
    with pytest.raises(ValueError, match="Unsupported"):
        upstream.select_backend("unknown", spec)
    assert upstream.callable_name("loop_heatmap") == "cfizz.viz.heatmap.plot_multi_heatmap"
    monkeypatch.setattr(upstream, "configured_root", lambda: None)
    with pytest.raises(RuntimeError, match="cfizz-install-renderer"):
        upstream.select_backend("loop_heatmap", spec)


@pytest.mark.parametrize("mask", [None, False, True])
def test_loop_diagonal_is_only_masked_on_request(monkeypatch, mask):
    import numpy as np
    from types import SimpleNamespace
    from cfizz.agent import _upstream_worker as worker
    from cfizz.viz import heatmap

    matrix = np.arange(1, 65).reshape((8, 8))
    expected = matrix.copy()
    captured = []
    monkeypatch.setattr(heatmap, "read_matrix_from_cooler", lambda *args: matrix)
    def plot(matrices, *args):
        captured.extend(matrices)
        return SimpleNamespace(axes=[])
    monkeypatch.setattr(worker, "plot_heatmaps", plot)
    monkeypatch.setattr(worker, "export_figure", lambda *args: None)
    args = dict(mcool_paths=["fake"], loops_paths=[None], sample_names=["a"],
                start=0, end=800, chrom="chr1", resolution=100, output_path="ignored")
    if mask is not None:
        args["mask_diagonal"] = mask
    worker.render_loops(args)
    np.testing.assert_array_equal(matrix, expected)
    if mask:
        row, col = np.indices(expected.shape)
        expected[abs(row - col) <= 2] = 0
    np.testing.assert_array_equal(captured[0], expected)


@pytest.mark.parametrize("formats", [
    ["pdf"], ["png"], ["svg"], ["png", "pdf"], ["svg", "pdf"], ["png", "svg"], ["png", "svg", "pdf"],
])
def test_loop_exports_only_requested_formats(tmp_path, formats):
    root = upstream.configured_root()
    if root is None:
        pytest.skip("Install the pinned renderer for export checks")
    demo = Path(__file__).resolve().parents[2] / "demo/data/hiPSC_nor_chr17.mcool"
    upstream.render(root, "loop_multi", mcool_paths=[str(demo)], loops_paths=[None],
                    sample_names=["Control"], chrom="chr17", start=75400000, end=76340000,
                    resolution=10000, dpi=100, output_path=str(tmp_path / "sample.v1"), formats=formats)
    assert {p.name for p in tmp_path.iterdir()} == {"sample.v1." + fmt for fmt in formats}
    for fmt in formats:
        data = (tmp_path / ("sample.v1." + fmt)).read_bytes()
        assert data.startswith({"png": b"\x89PNG", "svg": b"<?xml", "pdf": b"%PDF-"}[fmt])


def test_single_loop_upstream_title_and_marker(tmp_path):
    root = upstream.configured_root()
    if root is None:
        pytest.skip("Install the pinned renderer for export checks")
    demo = Path(__file__).resolve().parents[2] / "demo/data/hiPSC_nor_chr17.mcool"
    loops = tmp_path / "event.bedpe"
    loops.write_text("chr17\t75500000\t75530000\tchr17\t75900000\t75930000\n")
    upstream.render(root, "loop_heatmap", source_path=str(demo), companion_path=str(loops),
                    sample_name="Control A", chrom="chr17", start=75400000, end=76340000,
                    resolution=10000, dpi=100, output=str(tmp_path / "single"), formats=["svg", "pdf"],
                    plot_size=5, loop_color="#008877", loop_size=12, loop_alpha=0.7, window=5)
    svg = (tmp_path / "single.svg").read_text()
    assert "Control A" in svg and "#008877" in svg
    assert (tmp_path / "single.pdf").read_bytes().startswith(b"%PDF-")
    assert not (tmp_path / "single.png").exists()


def test_custom_integrated_and_compartment_options_keep_the_pin(monkeypatch):
    root = Path("reference")
    monkeypatch.setattr(upstream, "configured_root", lambda: root)
    spec = {"analysis": {}, "layout": {}, "export": {"formats": ["pdf"]}}
    for kind in upstream.INTEGRATED_TYPES:
        assert upstream.select_backend(kind, spec, args={"tracks": []}) == root
        assert upstream.select_backend(kind, spec, args={"tracks": [{"file": "gene.gtf"}]}) == root
    args = dict(start=100, resolution=100, oe_companion_path="sample.npy",
                positive_color="red", negative_color="blue")
    assert upstream.select_backend("compartment", spec, args=args) == root
    for overrides in (dict(start=101), dict(oe_companion_path=None), dict(positive_color="green")):
        assert upstream.select_backend("compartment", spec, args={**args, **overrides}) == root


def test_measurement_after_backend_disposes_canvas():
    from matplotlib.backend_bases import FigureCanvasBase
    from matplotlib.figure import Figure
    from cfizz_bridge import measurement_canvas

    fig = Figure()
    fig.subplots().set_title("After close")
    FigureCanvasBase(fig)
    canvas = measurement_canvas(fig)
    canvas.draw()
    assert fig.get_tightbbox(canvas.get_renderer()).width > 0
    assert measurement_canvas(fig) is canvas


@pytest.mark.parametrize("kind", ["hic_triangle", "loop_integrated", "loop_integrated_multi"])
def test_integrated_export_preserves_title_and_requested_files(tmp_path, kind, monkeypatch):
    from cfizz.agent.adapter import GenomeRange
    monkeypatch.setenv("MPLBACKEND", "svg")
    root = upstream.configured_root()
    if root is None:
        pytest.skip("Install the pinned renderer for export checks")
    demo = Path(__file__).resolve().parents[2] / "demo/data/hiPSC_nor_chr17.mcool"
    hics = [dict(file=str(demo), name="Control A")]
    if kind.startswith("loop"):
        loops = tmp_path / "event.bedpe"
        loops.write_text("chr17\t75500000\t75510000\tchr17\t75600000\t75610000\n")
        hics[0].update(loops_path=str(loops), loop_color="#008877")
        if kind.endswith("multi"):
            hics.append(dict(hics[0], name="Control B", flip_vertical=True))
    upstream.render(root, kind, hics=hics,
                    tracks=[], n_tracks=0, region=GenomeRange("chr17", 75400000, 76340000),
                    output=str(tmp_path / "triangle"), formats=["svg"], resolution=10000, dpi=100)
    assert list(tmp_path.glob("triangle.*")) == [tmp_path / "triangle.svg"]
    svg = (tmp_path / "triangle.svg").read_text()
    for hic in hics:
        assert hic["name"] in svg
    if kind.startswith("loop"):
        assert "#008877" in svg


def test_compartment_requires_matching_e1_grid_and_preserves_labels(tmp_path):
    import numpy as np
    root = upstream.configured_root()
    if root is None:
        pytest.skip("Install the pinned renderer for export checks")
    matrix = tmp_path / "matrix.npy"
    np.save(matrix, np.ones((4, 4)))
    table = tmp_path / "e1.tsv"
    table.write_text("chrom\tstart\tend\tE1\nchr1\t0\t100\t0.5\nchr1\t100\t200\t-0.5\n")
    args = dict(output=str(tmp_path / "comp"), formats=["svg"], dpi=100, chrom="chr1",
                resolution=100, start_pos=0, end_pos=200, sample_names=["Control A"],
                eig_tsv_paths=[str(table)], oe_npy_paths=[str(matrix)], plot_size=4, bar_height_ratio=0.4)
    upstream.render(root, "compartment_multi", **args)
    assert "Control A" in (tmp_path / "comp.svg").read_text()
    assert not (tmp_path / "comp.png").exists()
    # The same two enclosing bins must be drawn for a non-aligned viewport.
    upstream.render(root, "compartment_multi", **dict(args, start_pos=25, end_pos=175,
                    positive_color="#124477", negative_color="#857112", font_size=7))
    svg = (tmp_path / "comp.svg").read_text()
    assert "#124477" in svg and "#857112" in svg
    args["end_pos"] = 300
    with pytest.raises(RuntimeError, match="E1 bins"):
        upstream.render(root, "compartment_multi", **args)


@pytest.mark.parametrize("kind", ["tracks_mixed", "tracks_integrated", "hic_triangle_multi"])
def test_gene_and_grouped_tracks_keep_the_pin(kind, monkeypatch):
    root = Path("reference")
    monkeypatch.setattr(upstream, "configured_root", lambda: root)
    spec = {"analysis": {}, "layout": {}, "export": {"formats": ["pdf"]}}
    tracks = [{"file": "sites.bed"}, {"file": "sample.bw", "max_value": 10}]
    assert upstream.select_backend(kind, spec, args={"tracks": tracks}) == root
    tracks[1]["y_scale_group"] = "ATAC"
    assert upstream.select_backend(kind, spec, args={"tracks": tracks}) == root
    assert upstream.select_backend(kind, spec, args={"tracks": [{"file": "gene.gtf"}]}) == root


@pytest.mark.parametrize("kind", ["tracks_mixed", "tracks_integrated"])
def test_track_exports_with_gene_rows_and_grouped_axes(kind, tmp_path, monkeypatch):
    monkeypatch.setenv("MPLBACKEND", "svg")
    import json
    from cfizz.agent.adapter import CfizzRenderAdapter
    from cfizz.agent.figure_spec import FigureSpecValidator
    from cfizz.agent.inspection import DataInspector

    if upstream.configured_root() is None:
        pytest.skip("Install the pinned renderer for export checks")
    root = Path(__file__).resolve().parents[2]
    spec = json.loads((root / "docs/examples/figure-spec.integrated-demo.json").read_text())
    spec["figure_type"] = kind
    spec["analysis"]["resolution"] = 10000
    for source in spec["data_sources"]:
        source["path"] = str(root / source["path"])
    for panel in spec["panels"]:
        for layer in panel["layers"]:
            if layer["kind"] == "bigwig":
                layer["style"]["y_scale_group"] = "test"
    spec["layout"]["font_size"] = 7
    spec["export"].update(formats=["png", "svg"], output_basename="tracks", dpi=150)
    adapter = CfizzRenderAdapter(FigureSpecValidator(DataInspector([str(root)])), tmp_path)
    result = adapter.render(spec, inspect_files=False)
    assert result.success, result.error
    assert adapter.backend["name"] == "canonical"
    assert adapter.backend["commit"] == upstream.COMMIT
    assert result.axis_ranges["test"]["max"] == 10
    assert not (tmp_path / "tracks.pdf").exists()
    assert (tmp_path / "tracks.png").read_bytes().startswith(b"\x89PNG")
    svg = (tmp_path / "tracks.svg").read_text()
    assert "Enhancers" in svg and "hiPSC_nor ATAC" in svg and "FOXJ1" in svg


def test_insulation_uses_canonical_boundary_overlay_and_layout(tmp_path):
    import json
    from cfizz.agent.adapter import CfizzRenderAdapter
    from cfizz.agent.figure_spec import FigureSpecValidator
    from cfizz.agent.inspection import DataInspector

    if upstream.configured_root() is None:
        pytest.skip("Install the pinned renderer for export checks")
    root = Path(__file__).resolve().parents[2]
    spec = json.loads((root / "docs/examples/figure-spec.integrated-demo.json").read_text())
    spec["figure_type"] = "tad_insulation"
    spec["analysis"]["resolution"] = 10000
    spec["data_sources"] = spec["data_sources"][:1]
    spec["data_sources"][0]["path"] = str(root / spec["data_sources"][0]["path"])
    spec["panels"] = spec["panels"][:1]
    spec["panels"][0]["layers"] = spec["panels"][0]["layers"][:1]
    spec["panels"][0]["layers"][0]["style"].update(
        boundary_cmap="Greys", boundary_alpha=0.7, window_size=50000,
    )
    table = tmp_path / "sample.insulation.tsv"
    table.write_text("chrom\tstart\tend\tlog2_insulation_score_50000\tis_boundary_50000\n" +
                     "".join(f"chr17\t{x}\t{x+10000}\t0.3\t{x == 75500000}\n"
                             for x in range(75400000, 76340000, 10000)))
    spec["data_sources"].append(dict(id="scores", type="insulation_tsv", path=str(table)))
    spec["export"].update(formats=["svg"], output_basename="joint", dpi=100)
    adapter = CfizzRenderAdapter(FigureSpecValidator(DataInspector([str(root), str(tmp_path)])), tmp_path)
    result = adapter.render(spec, inspect_files=False)
    assert result.success, result.error
    assert adapter.backend["name"] == "canonical"
    assert adapter.backend["commit"] == upstream.COMMIT
    assert adapter.backend["callable"] == result.request.entrypoint == "cfizz.api.integrated.quick_plot.quick_plot_integrated"
    args = result.request.kwargs
    hic, = args["hics"]
    assert hic["insulation_path"] == str(table)
    assert (hic["window_size"], hic["boundary_cmap"], hic["boundary_alpha"]) == (50000, "Greys", 0.7)
    for key in ("width_cm", "gap_cm", "left_margin_cm", "right_margin_cm", "font_size"):
        assert args[key] == spec["layout"][key]
    svg = (tmp_path / "joint.svg").read_text()
    assert hic["name"] in svg and "chr17" in svg and "Insulation score" not in svg


def test_multi_tad_exports_visible_genes_with_the_correct_samples(tmp_path):
    import json
    from cfizz.agent.adapter import CfizzRenderAdapter
    from cfizz.agent.figure_spec import FigureSpecValidator
    from cfizz.agent.inspection import DataInspector

    if upstream.configured_root() is None:
        pytest.skip("Install the pinned renderer for export checks")
    root = Path(__file__).resolve().parents[2]
    spec = json.loads((root / "docs/examples/figure-spec.integrated-demo.json").read_text())
    spec["figure_type"] = "tad_multi"
    spec["analysis"]["resolution"] = 10000
    for panel in spec["panels"]:
        for layer in panel["layers"]:
            layer["visible"] = layer["kind"] in {"hic", "genes"}
    tables = root / "demo/output/5_1_primary_analysis_template/1_computation/tad"
    for sample in ("hiPSC_var", "hiPSC_nor"):
        table = next((tables / sample).glob("*.10000.insulation.tsv"))
        spec["data_sources"].append(dict(id=sample, type="insulation_tsv", sample=sample, path=str(table)))
    spec["export"].update(formats=["svg"], output_basename="tads", dpi=100)
    adapter = CfizzRenderAdapter(FigureSpecValidator(DataInspector([str(root)])), tmp_path)
    result = adapter.render(spec, inspect_files=False)
    assert result.success, result.error
    args = result.request.kwargs
    assert [Path(hic["insulation_path"]).parent.name for hic in args["hics"]] == ["hiPSC_nor", "hiPSC_var"]
    assert args["n_tracks"] == len(args["track_heights_cm"]) == 1
    assert Path(args["tracks"][0]["file"]).name == "FOXJ1.gtf"
    assert "FOXJ1" in (tmp_path / "tads.svg").read_text()


def test_independent_heatmaps_keep_sample_scales_and_titles(tmp_path):
    root = upstream.configured_root()
    if root is None:
        pytest.skip("Install the pinned renderer for export checks")
    demo = Path(__file__).resolve().parents[2] / "demo/data"
    output = tmp_path / "independent"
    upstream.render(root, "hic_multi", shared_color_scale=False, font_size=7,
                    file_paths=[str(demo / f"hiPSC_{suffix}_chr17.mcool") for suffix in ("nor", "var")],
                    sample_names=["Sample A", "Sample B"], chrom="chr17", balance=True,
                    start_pos=75400000, end_pos=76340000, resolution=10000, dpi=100,
                    output_prefix=str(output), formats=["svg"])
    svg = output.with_suffix(".svg").read_text()
    for label in ("Sample A", "Sample B", "normalized contacts"):
        assert svg.count(label) == 2, label
