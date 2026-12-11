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
            group_name="comparison",
        )
        assert compute.call_count == 2
        assert [call.kwargs["sample_name"] for call in compute.call_args_list] == ["H1_hESC", "HFFc6"]
        assert all(call.kwargs["resolution"] == 100_000 for call in compute.call_args_list)
        paths = render.call_args.kwargs["oe_npy_paths"]
        assert len(set(paths)) == 2
        assert all(Path(path).parent == Path(output_dir) / ".compartment_cache" for path in paths)
        assert render.call_args.kwargs["resolution"] == 100_000
