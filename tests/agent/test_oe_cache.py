from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from unittest.mock import patch

import numpy as np

from cfizz.agent.oe_cache import cached_matrix


def test_cache_serializes_recomputes_and_rejects_stale_inputs(tmp_path):
    from cfizz.analyze.oe import get_npy_cache_path

    source = tmp_path / "sample.mcool"
    source.touch()
    events = []

    def compute(*, output_dir, sample_name, force_recompute, mcool_path, chrom, resolution, balance):
        path = Path(get_npy_cache_path(output_dir, sample_name, chrom, resolution))
        bins = 200000 // resolution
        np.save(path, np.ones((bins, bins)))
        path.with_name(path.stem + "_meta.json").write_text(json.dumps(dict(
            mcool_path=mcool_path, chrom=chrom, resolution=resolution, balance=balance,
            start_pos=0, end_pos=200000, shape=[bins, bins],
        )))
        return path

    def read(chrom="chr17", resolution=100000, balance=True, normalization="raw"):
        return Path(cached_matrix(tmp_path, source, chrom, resolution, balance, normalization, events))

    with patch("cooler.Cooler") as cooler, patch(
        "cfizz.agent.upstream.compute_oe", side_effect=compute
    ) as worker:
        cooler.return_value.binsize = 100000
        cooler.return_value.chromsizes = {"chr17": 200000, "chr8": 200000}
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = list(pool.map(read, ["chr17", "chr17"]))
        assert first == second
        assert worker.call_count == 1
        assert sorted(e["status"] for e in events) == ["hit", "miss"]
        for event in events:
            assert event["oe_path"] == str(first)
            assert event["oe_meta"]["chrom"] == "chr17"
            assert event["oe_meta"]["resolution"] == 100000
            assert event["oe_meta"]["balance"] is True
        first.write_bytes(b"broken")
        assert read() == first
        assert np.load(first).shape == (2, 2)
        first.with_name("matrix.oe_meta.json").write_text("{}")
        assert read() == first
        assert worker.call_count == 3
        np.save(first, np.zeros((2, 2)))
        assert np.load(read()).sum() == 4
        assert worker.call_count == 4
        assert read(balance=False) != first
        assert read(chrom="chr8") != first
        assert read(normalization="oe") != first
        stamp = source.stat().st_mtime_ns + 2000000000
        os.utime(source, ns=(stamp, stamp))
        current = read()
        assert current != first
        cooler.return_value.binsize = 50000
        assert read(resolution=50000) != current
        assert worker.call_count == 9
