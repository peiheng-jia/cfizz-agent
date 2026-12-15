"""Joint TAD panel shared by the bundled and isolated CFIZZ runtimes.

The pinned library exposes heatmap and boundary primitives but has no
combined insulation panel. All cfizz imports resolve in the active runtime.
"""


def plot_hic_with_insulation(
    matrix, insulation, *, companion_path, chrom, start, end, resolution,
    window_size, cmap="Reds", boundary_color="#d62728", color="#1f77b4",
    boundary_cmap="Blues_r", boundary_alpha=0.6, font_size=None,
):
    """Draw aligned Hi-C/TAD and insulation panels."""
    import numpy as np
    import matplotlib.pyplot as plt
    from matplotlib.colors import Normalize
    from cfizz.api.integrated.heatmap_tracks import (
        _plot_rotated_heatmap, _plot_tad_boundaries_on_heatmap,
    )

    fig, (ax_hic, ax_score) = plt.subplots(
        2, 1, figsize=(8, 6), gridspec_kw={"height_ratios": [3, 1]},
    )
    values = matrix[np.isfinite(matrix) & (matrix > 0)]
    vmax = float(np.percentile(values, 95)) if values.size else 1.0
    _plot_rotated_heatmap(
        ax_hic, matrix, start, end, resolution,
        norm=Normalize(vmin=0, vmax=vmax),
        cmap=cmap, vmin=0, vmax=vmax, flip_vertical=False, triangle_ratio=1.0,
    )
    _plot_tad_boundaries_on_heatmap(
        ax=ax_hic, insulation_path=companion_path, window_size=window_size,
        matrix_start=start, matrix_end=end, resolution=resolution,
        matrix_shape=matrix.shape, chrom=chrom,
        boundary_cmap=boundary_cmap, boundary_alpha=boundary_alpha, triangle_ratio=1.0,
    )
    ax_hic.set_axis_off()
    positions = (insulation["start"].to_numpy() + insulation["end"].to_numpy()) / 2 / 1e6
    scores = insulation["insulation_score"].to_numpy(dtype=float)
    valid = np.isfinite(scores)
    ax_score.plot(positions[valid], scores[valid], color=color, linewidth=1.2)
    ax_score.fill_between(positions[valid], scores[valid], 0, color=color, alpha=0.2)
    boundary_col = "is_boundary" if "is_boundary" in insulation.columns else f"is_boundary_{window_size}"
    if boundary_col in insulation.columns:
        marked = insulation[boundary_col].fillna(False).astype(bool).to_numpy() & valid
        ax_score.scatter(positions[marked], scores[marked], color=boundary_color, marker="|", s=45, zorder=3)
    ax_score.set_xlim(start / 1e6, end / 1e6)
    ax_score.set_xlabel(f"{chrom} position (Mb)")
    ax_score.set_ylabel("Insulation score")
    ax_score.grid(True, alpha=0.25)
    fig.tight_layout()
    if font_size is not None:
        from matplotlib.text import Text
        for text in fig.findobj(Text):
            text.set_fontsize(font_size)
    return fig
