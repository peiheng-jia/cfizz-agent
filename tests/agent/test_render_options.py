"""Verify presentation controls against actual Matplotlib figures and files."""
from pathlib import Path
from unittest.mock import patch

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest

from cfizz.viz.heatmap import plot_multi_heatmap
from cfizz.viz.render_options import render_options, save_rendered_figure, shared_color_scale


def test_shared_and_independent_scales_have_matching_colorbars():
    matrices = [np.arange(1, 101).reshape(10, 10), np.arange(1, 101).reshape(10, 10) * 20]
    with render_options(shared_color_scale=True):
        shared = plot_multi_heatmap(matrices, sample_names=["A", "B"])
    assert shared.axes[0].images[0].get_clim() == shared.axes[1].images[0].get_clim()
    assert len(shared.axes) == 3
    with render_options(shared_color_scale=False):
        separate = plot_multi_heatmap(matrices, sample_names=["A", "B"])
    assert separate.axes[0].images[0].get_clim() != separate.axes[1].images[0].get_clim()
    assert len(separate.axes) == 4
    for main, colorbar in zip(separate.axes[:2], separate.axes[2:]):
        assert colorbar._colorbar.mappable is main.images[0]
    assert shared_color_scale() is True
    plt.close("all")


def test_export_preserves_renderer_geometry_and_data(tmp_path):
    fig = plot_multi_heatmap([np.eye(10)], sample_names=["sample"])
    size = fig.get_size_inches().copy()
    bounds = fig.axes[0].get_position().bounds
    data = fig.axes[0].images[0].get_array().copy()
    limits = fig.axes[0].get_xlim(), fig.axes[0].get_ylim()
    with render_options(layout={"width_cm": 12, "left_margin_cm": 2, "right_margin_cm": 3, "font_size": 8}, dpi=100):
        save_rendered_figure(fig, tmp_path / "layout.svg")
        save_rendered_figure(fig, tmp_path / "layout.png")
    np.testing.assert_allclose(fig.get_size_inches(), size)
    ax = fig.axes[0]
    assert ax.get_position().bounds == pytest.approx(bounds)
    np.testing.assert_array_equal(ax.images[0].get_array(), data)
    assert (ax.get_xlim(), ax.get_ylim()) == limits
    assert ax.texts[0].get_fontsize() == 8
    assert (tmp_path / "layout.svg").stat().st_size > 1000
    plt.close(fig)


def test_compartment_independent_heatmaps_keep_shared_e1(tmp_path):
    from cfizz.viz.compartment import plot_multi_compartment
    results = [
        {"status": "success", "idx": index, "sample_name": name,
         "oe_matrix": np.full((10, 10), value),
         "eig_df": pd.DataFrame({"E1": np.linspace(-index - 1, index + 1, 10)})}
        for index, (name, value) in enumerate([("A", 2.0), ("B", 8.0)])
    ]
    captured = []
    with render_options(shared_color_scale=False), patch(
        "cfizz.viz.layout.save_figure_multi_format", side_effect=lambda fig, *a, **k: captured.append(fig)
    ):
        plot_multi_compartment(results, str(tmp_path / "compartment"))
    fig = captured[0]
    heatmaps = [ax for ax in fig.axes if ax.images]
    assert heatmaps[0].images[0].get_clim() != heatmaps[1].images[0].get_clim()
    bars = [ax for ax in fig.axes if ax.patches]
    assert bars[0].get_ylim() == bars[1].get_ylim()
    assert len([ax for ax in fig.axes if hasattr(ax, "_colorbar")]) == 2
    plt.close(fig)


def test_context_resets_after_failure():
    with pytest.raises(RuntimeError), render_options(shared_color_scale=False):
        assert not shared_color_scale()
        raise RuntimeError("test")
    assert shared_color_scale()


def test_integrated_independent_scales_use_each_matrix_before_clipping(tmp_path):
    from cfizz.api.integrated.quick_plot import quick_plot_integrated
    from cfizz.api.integrated.heatmap_tracks import GenomeRange
    from types import SimpleNamespace
    matrices = [np.arange(1, 101).reshape(10, 10), np.arange(1, 101).reshape(10, 10) * 20]
    captured = []
    with render_options(shared_color_scale=False), patch(
        "cfizz.api.integrated.heatmap_tracks.read_cooler",
        side_effect=[SimpleNamespace(fetch=lambda *a, m=m, **k: m) for m in matrices],
    ), patch("cfizz.api.integrated.heatmap_tracks.save_rendered_figure",
             side_effect=lambda fig, *a, **k: captured.append(fig)):
        quick_plot_integrated(
            hics=[{"file": "a.cool"}, {"file": "b.cool"}], tracks=[], n_tracks=0,
            region=GenomeRange("chr1", 0, 100000), resolution=10000,
            output=str(tmp_path / "integrated"), formats=["svg"],
        )
    fig = captured[0]
    heatmaps = [ax for ax in fig.axes if ax.collections and not hasattr(ax, "_colorbar")]
    assert len(heatmaps) == 2
    assert heatmaps[0].collections[0].get_clim() != heatmaps[1].collections[0].get_clim()
    assert len([ax for ax in fig.axes if hasattr(ax, "_colorbar")]) == 2


def test_clipped_label_produces_actionable_warning(tmp_path):
    fig = plt.figure(figsize=(2, 2))
    fig.text(-1, .5, "outside canvas", clip_on=False)
    with render_options(layout={"font_size": 8}) as options:
        save_rendered_figure(fig, tmp_path / "clipped.png")
        assert "Increase margins" in options["warnings"][0]
    plt.close(fig)


def test_standalone_tracks_share_only_requested_groups():
    from types import SimpleNamespace
    from cfizz.api.integrated.tracks.simple import plot_mixed_tracks, GenomeRange
    tracks = [
        SimpleNamespace(
            config=SimpleNamespace(type="bigwig", name=name, min_value=0, max_value=high, y_scale_group=group),
            required_height_cm=lambda *a: 1.0,
            plot=lambda ax, region, high=high: ax.set_ylim(0, high),
        )
        for name, high, group in [("ATAC A", 10, "ATAC"), ("ATAC B", 30, "ATAC"), ("CTCF", 100, "CTCF")]
    ]
    with patch("matplotlib.pyplot.show"):
        plot_mixed_tracks(tracks, GenomeRange("chr1", 0, 100000), output=None)
    fig = plt.gcf()
    assert [ax.get_ylim() for ax in fig.axes] == [(0, 100), (0, 30), (0, 30)]
    plt.close(fig)


def test_native_export_preserves_explicit_track_font(tmp_path):
    fig = plt.figure()
    text = fig.text(.5, .5, "custom gene label", fontsize=11)
    with render_options(layout={"font_size": 7}, native_layout=True):
        save_rendered_figure(fig, tmp_path / "font.svg")
    assert text.get_fontsize() == 11
    plt.close(fig)


def test_track_defaults_inherit_base_font_but_explicit_fonts_win():
    from cfizz.api.integrated.tracks.simple import SimpleTrack
    with render_options(layout={"font_size": 7}), patch.object(SimpleTrack, "_open_bigwig"):
        default = SimpleTrack("a.bw", "bigwig")
        explicit = SimpleTrack("b.bw", "bigwig", fontsize=11)
    assert default.config.fontsize == 7
    assert explicit.config.fontsize == 11


def test_native_canvas_opt_in_preserves_dimensions_and_warns_on_clipping(tmp_path):
    from PIL import Image
    fig = plt.figure(figsize=(3, 2))
    fig.text(.5, 1.05, "Label", clip_on=False)
    with render_options(native_layout=True, preserve_canvas=True, dpi=100) as options:
        save_rendered_figure(fig, tmp_path / "native.png")
        assert options["warnings"]
    assert Image.open(tmp_path / "native.png").size == (300, 200)
    plt.close(fig)
