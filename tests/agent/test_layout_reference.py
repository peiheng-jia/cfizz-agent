"""Physical export checks against direct calls to the pinned library."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

from cfizz.agent import upstream
from cfizz.agent.adapter import CfizzRenderAdapter
from cfizz.agent.figure_spec import FigureSpecValidator
from cfizz.agent.inspection import DataInspector
from scripts.compare_figure_layout import measure


ROOT = Path(__file__).resolve().parents[2]
REFERENCE = "8b2ca00b7fe630bdca2fc81091827a4ec4b5c619"


def test_square_geometry_and_sample_title(tmp_path):
    spec = json.loads((ROOT / "docs/examples/figure-spec.integrated-demo.json").read_text())
    spec["figure_type"] = "hic_square"
    spec["analysis"]["resolution"] = 10000
    spec["data_sources"] = spec["data_sources"][:1]
    spec["data_sources"][0]["path"] = str(ROOT / spec["data_sources"][0]["path"])
    spec["panels"] = spec["panels"][:1]
    spec["panels"][0]["layers"] = spec["panels"][0]["layers"][:1]
    spec["panels"][0]["layers"][0]["label"] = "Control A"
    spec["export"].update(formats=["png", "svg"], output_basename="agent", dpi=300)
    adapter = CfizzRenderAdapter(FigureSpecValidator(DataInspector([str(ROOT)])), tmp_path)
    result = adapter.render(spec, inspect_files=False)
    assert result.success, result.error
    assert "Control A" in (tmp_path / "agent.svg").read_text()
    actual = measure(tmp_path / "agent.png")
    assert min(actual[side] for side in ("left", "top", "bottom", "right")) >= 0.2

    source = upstream.source_path(upstream.configured_root())
    assert adapter.backend["name"] == "canonical"
    assert adapter.backend["commit"] == REFERENCE
    # Resolve the upstream library in a clean interpreter, away from the Agent's imports.
    subprocess.run([sys.executable, "-I", "-B", "-c", """
import json, sys
sys.path.insert(0, sys.argv[1])
import cfizz
from pathlib import Path
from cfizz.viz.heatmap import generate_heatmap
assert Path(cfizz.__file__).resolve().is_relative_to(Path(sys.argv[1]))
a = json.loads(sys.argv[2])
generate_heatmap(a['source_path'], '.', a['chrom'], a['resolution'], a['start'], a['end'],
                 sample_name=a['sample_name'], balance=a['balance'], cmap=a['cmap'],
                 color_scale=a['color_scale'], plot_size=a['plot_size'], output_prefix='reference',
                 formats=('png',), dpi=a['dpi'])
""", str(source), json.dumps(result.request.kwargs)], cwd=tmp_path, check=True)
    reference = measure(tmp_path / "reference.png")
    for key, value in actual.items():
        assert value == pytest.approx(reference[key], abs=0.05), key


def test_original_loop_canvas_matches_pinned_export(tmp_path):
    from cfizz.agent.adapter import GenomeRange

    root = upstream.configured_root()
    if root is None:
        pytest.skip("Install the pinned renderer for a native canvas comparison")
    demo = ROOT / "demo/data/hiPSC_nor_chr17.mcool"
    loops = tmp_path / "one.bedpe"
    loops.write_text("chr17\t75500000\t75530000\tchr17\t75900000\t75930000\n")
    args = dict(hics=[dict(file=str(demo), name="Control A", loops_path=str(loops))],
                n_tracks=0, tracks=[], resolution=10000, width_cm=8, dpi=150)
    region = GenomeRange("chr17", 75400000, 76340000)
    upstream.render(root, "loop_integrated", **args, region=region, output=str(tmp_path / "original"),
                    formats=["png"], preserve_canvas=True)
    subprocess.run([sys.executable, "-I", "-B", "-c", """
import sys, json
sys.path.insert(0, sys.argv[1])
from cfizz.api.integrated.quick_plot import quick_plot_integrated, GenomeRange
quick_plot_integrated(**json.loads(sys.argv[2]), region=GenomeRange("chr17", 75400000, 76340000),
                      output="direct")
""", str(upstream.source_path(root)), json.dumps(args)], cwd=tmp_path, check=True)
    actual = measure(tmp_path / "original.png")
    reference = measure(tmp_path / "direct.png")
    for key, value in actual.items():
        assert value == pytest.approx(reference[key], abs=0.05), key
    assert not (tmp_path / "original.svg").exists()


def test_two_sample_layout_matches_direct_heatmap(tmp_path):
    """ISSUE-011 requires a 4 cm panel and six measurements within 0.05 cm."""
    spec = json.loads((ROOT / "docs/examples/figure-spec.integrated-demo.json").read_text())
    spec.update(figure_type="hic_multi", workflow_options={"plot_size": 4.0})
    spec["data_sources"] = spec["data_sources"][:2]
    spec["panels"] = spec["panels"][:1]
    for item in spec["data_sources"]:
        item["path"] = str(ROOT / item["path"])
    spec["workflow_source_ids"] = [item["id"] for item in spec["data_sources"]]
    spec["export"].update(formats=["png"], output_basename="pair", dpi=300)
    adapter = CfizzRenderAdapter(FigureSpecValidator(DataInspector([str(ROOT)])), tmp_path)
    result = adapter.render(spec, inspect_files=False)
    assert result.success, result.error
    source = upstream.source_path(upstream.configured_root())
    subprocess.run([sys.executable, "-I", "-B", "-c", """
import json, sys
sys.path.insert(0, sys.argv[1])
from cfizz.viz.heatmap import read_matrix_from_cooler, plot_multi_heatmap
args = json.loads(sys.argv[2])
start, end = args['start_pos'], args['end_pos']
matrices = [read_matrix_from_cooler(path, args['resolution'], args['chrom'], start, end, args['balance'])
            for path in args['file_paths']]
fig = plot_multi_heatmap(matrices, sample_names=args['sample_names'], chrom=args['chrom'],
                         start_pos=start, end_pos=end, balance=args['balance'], plot_size=4.)
fig.savefig('direct.png', dpi=300, bbox_inches='tight')
""", str(source), json.dumps(result.request.kwargs)], cwd=tmp_path, check=True)
    reference = measure(tmp_path / "direct.png")
    for key, value in measure(tmp_path / "pair.png").items():
        assert value == pytest.approx(reference[key], abs=0.05), key
