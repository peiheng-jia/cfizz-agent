"""O/E orchestration for the two regional multi-sample compartment views."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from cfizz.api.visualization import generate_multi_compartment_from_mcool


def test_multi_compartment_computes_per_sample_oe_at_e1_grid():
    with TemporaryDirectory() as output_dir, patch(
        "cfizz.analyze.oe.load_or_compute_oe_matrix"
    ) as compute, patch(
        "cfizz.api.workflows.generate_multi_compartment"
    ) as render:
        generate_multi_compartment_from_mcool(
            mcool_paths=["/data/H1_hESC.mcool", "/data/HFFc6.mcool"],
            eig_tsv_paths=["/data/H1_hESC/eigenvector.100k.tsv", "/data/HFFc6/eigenvector.100k.tsv"],
            sample_names=["H1_hESC", "HFFc6"], chrom="chr2", resolution=100_000,
            start_pos=10_000_000, end_pos=30_000_000, output_dir=output_dir,
            group_name="comparison", vmin=-3, vmax=4, plot_size=5, bar_height_ratio=0.5,
        )
        assert compute.call_count == 2
        for key, value in dict(vmin=-3, vmax=4, plot_size=5, bar_height_ratio=0.5).items():
            assert render.call_args.kwargs[key] == value
        assert [call.kwargs["sample_name"] for call in compute.call_args_list] == ["H1_hESC", "HFFc6"]
        assert all(call.kwargs["resolution"] == 100_000 for call in compute.call_args_list)
        paths = render.call_args.kwargs["oe_npy_paths"]
        assert len(set(paths)) == 2
        assert all(Path(path).parent == Path(output_dir) / ".compartment_cache" for path in paths)
        assert render.call_args.kwargs["resolution"] == 100_000


def test_oe_requires_matching_source_grid_and_shape(tmp_path):
    import json
    import numpy as np
    from cfizz.agent.companions import valid_oe_matrix

    path = tmp_path / "sample.oe.npy"
    source = tmp_path / "sample.mcool"
    meta = dict(mcool_path=str(source), chrom="chr17", resolution=100000,
                balance=True, shape=[2, 2], start_pos=0, end_pos=180000)
    sidecar = tmp_path / "sample.oe_meta.json"
    np.save(path, np.ones((2, 2)))
    with patch("cooler.Cooler") as cooler:
        cooler.return_value.chromsizes = {"chr17": 180000}
        cooler.return_value.binsize = 100000
        def valid():
            return valid_oe_matrix(path, source, "chr17", 100000, True)
        assert not valid()
        sidecar.write_text(json.dumps(meta))
        assert valid()
        for change in (dict(chrom="chr8"), dict(balance=False), dict(resolution=5000),
                       dict(mcool_path="other.mcool"), dict(shape=[3, 3])):
            sidecar.write_text(json.dumps({**meta, **change}))
            assert not valid()
        sidecar.write_text(json.dumps(meta))
        np.save(path, np.ones((3, 3)))
        assert not valid()


def test_late_loop_chromosome(tmp_path):
    from cfizz.agent.inspection import DataInspector
    path = tmp_path / "sample.loops.tsv"
    path.write_text("chr1\t0\t10\tchr1\t20\t30\n" * 10001 + "chr17\t0\t10\tchr17\t20\t30\n")
    report = DataInspector([str(tmp_path)]).inspect(str(path), "loop_tsv")
    assert "chr17" in report.metadata["chromosomes"]
    assert report.metadata["inspection_level"] == "full"
