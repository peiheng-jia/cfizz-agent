"""Compute CFIZZ-compatible cis O/E from a single chromosome's contacts."""

import numpy as np


def chromosome_oe(*, mcool_path, chrom, resolution, output_dir, sample_name, balance, report):
    from cfizz.analyze.oe import get_npy_cache_path, save_oe_matrix_npy
    from cfizz.io.cooler import CoolerReader

    # The Agent cache owns reuse, locking and atomic publication.
    report("reading_oe", 10)
    reader = CoolerReader(mcool_path, resolution if mcool_path.lower().endswith(".mcool") else None)
    if reader.binsize != resolution:
        raise ValueError("Hi-C bin size does not match the O/E resolution")
    length = int(reader.chromsizes[chrom])
    n = length // resolution
    if n < 3:
        raise ValueError("O/E requires at least three complete bins on the chromosome")
    contacts = reader.fetch(chrom, balance=balance)

    # The pin uses unsmoothed per-chromosome averages, including the last
    # partial bin. expected_cis(view_df=...) still scans all pixels in 0.7.
    # Preserve missing weights for the denominator and count implicit zeros.
    report("computing_expected", 55)
    curve = np.full(n, np.nan)
    for distance in range(2, n):
        diagonal = contacts.diagonal(distance)
        valid = diagonal[np.isfinite(diagonal)]
        if valid.size:
            mean = valid.mean(dtype=np.float64)
            if mean > 0:
                curve[distance] = mean

    # CFIZZ zero-fills missing observations and exports complete bins only.
    # Divide in blocks to avoid allocating a second dense expected matrix.
    report("normalizing_oe", 70)
    observed = contacts[:n, :n]
    observed[np.isnan(observed)] = 0
    result = np.empty((n, n), dtype=np.float32)
    columns = np.arange(n)
    for start in range(0, n, 128):
        rows = slice(start, start + 128)
        distances = np.abs(columns[rows, None] - columns)
        np.divide(observed[rows], curve[distances], out=result[rows])
    valid = result[np.isfinite(result)]
    stats = {"method": "chromosome_diagonals", "n_elements": int(valid.size)}
    for key in ("min", "max", "mean", "median", "std"):
        stats[key] = float(getattr(np, key)(valid)) if valid.size else None
    report("writing_oe", 90)
    path = get_npy_cache_path(output_dir, sample_name, chrom, resolution)
    save_oe_matrix_npy(result, path, dict(
        mcool_path=mcool_path, chrom=chrom, resolution=resolution, start_pos=0, end_pos=length,
        sample_name=sample_name, balance=balance, shape=list(result.shape), stats=stats,
        complete_bins_only=True,
    ))
    return path
