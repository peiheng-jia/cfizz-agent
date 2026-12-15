"""Options not exposed by the pinned CFIZZ API, scoped to one isolated job."""
from contextlib import contextmanager, ExitStack

import numpy as np
from matplotlib import colormaps
from matplotlib.colors import Normalize, LogNorm
from matplotlib.text import Text


@contextmanager
def override(module, name, value):
    """Restore even on error. Only used in the single-render subprocess."""
    previous = getattr(module, name)
    setattr(module, name, value)
    try:
        yield
    finally:
        setattr(module, name, previous)


def apply_font(figure, size, track_fonts=None):
    """Keep native defaults and any explicit per-track type sizes."""
    if size != 5:
        for text in figure.findobj(Text):
            text.set_fontsize(size)
    for ax, font in (track_fonts or {}).items():
        for text in ax.texts:
            if text.get_position()[0] != -0.05 and text.get_transform() != ax.get_yaxis_transform():
                text.set_fontsize(font)


def matrix_range(matrix, args):
    from cfizz.utils.coordinates import get_matrix_range
    values = np.asarray(matrix)
    positive = values[np.isfinite(values) & (values > 0)]
    lo, hi = get_matrix_range(positive, args.get("vmin"), args.get("vmax"))
    if args.get("color_scale") == "log" and lo <= 0:
        lo = min(hi / 1000, positive.min()) if positive.size else hi / 1000
    return lo, hi


@contextmanager
def colorbars(module, args, names, *, integrated=False, results=None):
    """Let CFIZZ place all panels once. Customize the colorbar call during plotting."""
    independent = not args.get("shared_color_scale", True) and len(names) > 1
    compartment = results is not None
    palette = compartment and len(names) == 1 and (
        args.get("cmap") or args.get("positive_color", "red") != "red"
        or args.get("negative_color", "blue") != "blue"
    )
    if not independent and not palette:
        yield
        return
    hook = "setup_diff_colorbar" if compartment else "setup_colorbar"
    draw = getattr(module, hook)
    surfaces = []

    def draw_scales(fig, sc, **kw):
        if not integrated:
            surfaces.extend(ax.images[0] for ax in fig.axes if ax.images)
        if len(surfaces) != len(names):
            raise ValueError("Sample and heatmap counts differ")
        for index, surface in enumerate(surfaces):
            if palette:
                if args.get("cmap"):
                    cmap = colormaps[args["cmap"]].copy()
                    cmap.set_bad("#EEEEEE")
                    surface.set_cmap(cmap)
                bars = fig.axes[2 * index + 1].patches
                for bar, value in zip(bars, results[index]["eig_df"]["E1"]):
                    bar.set_facecolor(args["positive_color"] if value > 0 else args["negative_color"])
            if independent and not integrated:
                if compartment:
                    values = np.ma.masked_invalid(surface.get_array()).compressed()
                    limit = max(float(np.percentile(abs(values), 95)), .001) if values.size else 1.
                    surface.set_norm(Normalize(-limit, limit, clip=True))
                else:
                    surface.set_clim(*matrix_range(surface.get_array(), args))
            low, high = surface.get_clim()
            options = dict(kw, vmin=low, vmax=high)
            if compartment:
                options.update(min_label=f"{low:.2g}", max_label=f"{high:.2g}")
            if independent:
                position = surface.axes.get_position()
                size = args.get("font_size", 5)
                # Reserve space for three tick labels and a horizontal caption.
                # Place additional scales in columns on very short canvases.
                em = size / 72 / fig.get_figheight()
                if integrated:
                    bottom = position.y0 + position.height * .55
                    height = max(3.2 * em, min(.15, position.height * .35))
                else:
                    rows = max(1, min(len(names), int(1 / (9 * em))))
                    column, row = divmod(index, rows)
                    step = max(9 * em, 1 / rows)
                    bottom = 1 - row * step - 2.7 * em - max(3.2 * em, .15)
                    height = max(3.2 * em, .15)
                    width = max(12, max(len(name or "") for name in names)) * size / 72
                    options["colorbar_left"] += column * width / fig.get_figwidth()
                options.update(colorbar_bottom=bottom, colorbar_height=height,
                               tick_fontsize=size, label_fontsize=size)
                if not compartment:
                    options["label_orientation"] = "horizontal"
            draw(fig=fig, sc=surface, **options)
            if independent and not integrated:
                bar = fig.axes[-1]
                bar.set_title(names[index], loc="left", fontsize=size, pad=size)
                if compartment:
                    upper, lower, caption = bar.texts
                    for text, y in ((upper, 1), (lower, 0)):
                        text.set_position((1.6, y))
                        text.set_ha("left")
                        text.set_va("center")
                    caption.set_rotation(0)
                    caption.set_ha("left")
                    caption.set_position((0, -.3))

    with ExitStack() as stack:
        if integrated:
            rotate = module._plot_rotated_heatmap

            def local_heatmap(ax, matrix, *values, **kwargs):
                # Set limits before the upstream routine clips the rotated data.
                low, high = matrix_range(matrix, args)
                norm = LogNorm if isinstance(kwargs.get("norm"), LogNorm) else Normalize
                if norm is LogNorm and low <= 0:
                    low = high / 1000
                kwargs.update(norm=norm(low, high), vmin=low, vmax=high)
                result = rotate(ax, matrix, *values, **kwargs)
                surfaces.append(ax.collections[0])
                return result

            stack.enter_context(override(module, "_plot_rotated_heatmap", local_heatmap))
        stack.enter_context(override(module, hook, draw_scales))
        yield


@contextmanager
def prepare_tracks(args, standalone):
    """Resolve gene occupancy before CFIZZ computes the figure geometry."""
    from cfizz.api.integrated.tracks import simple
    from .genes import GeneRows

    tracks = args.get("tracks") or []
    size = args.get("font_size", 5)
    height_key = "track_heights" if standalone else "track_heights_cm"
    width = args.get("width" if standalone else "width_cm", 5)
    heights = list(args.get(height_key) or [1.] * len(tracks))
    prepared = {}
    create = simple.create_track

    class PackedGenes(GeneRows, simple.SimpleTrack):
        pass

    for index, track in enumerate(tracks):
        track.setdefault("fontsize", size)
        path = track["file"]
        if track.get("type") == "gtf" or str(path).lower().endswith((".gtf", ".gtf.gz", ".gff", ".gff3", ".gff.gz", ".gff3.gz")):
            settings = {key: value for key, value in track.items()
                        if key not in {"type", "file"} and key in simple.TrackConfig.__dataclass_fields__}
            genes = PackedGenes(path, "gtf", **settings)
            heights[index] = genes.required_height_cm(args["region"], width, heights[index])
            prepared.setdefault(path, []).append(genes)
    if prepared:
        args[height_key] = heights

    def resolve(path, track_type=None, **kwargs):
        if prepared.get(path):
            return prepared[path].pop(0)
        if track_type is None and str(path).lower().endswith(".bed.gz"):
            track_type = "bed"
        return create(path, track_type, **kwargs)

    with override(simple, "create_track", resolve):
        yield


def finish_tracks(figure, tracks, groups, standalone):
    """Synchronize numeric limits at the upstream coordinate annotation step."""
    from cfizz.api.integrated.tracks.simple import format_y_axis_value as format_value

    axes = figure.axes[-len(tracks):] if tracks else []
    if standalone:
        axes.reverse()
    if len(axes) != len(tracks):
        raise ValueError("CFIZZ did not produce all requested tracks")
    grouped = {}
    fonts = {}
    for ax, track, group in zip(axes, tracks, groups):
        for text in ax.texts:
            message = text.get_text()
            if message.startswith(("! plot failed:", "? ")) and text.get_position() == (.5, .5):
                raise ValueError(message)
        if track.get("fontsize") is not None:
            fonts[ax] = track["fontsize"]
        if group:
            grouped.setdefault(group, []).append(ax)
    ranges = {}
    for name, members in grouped.items():
        low = min(ax.get_ylim()[0] for ax in members)
        high = max(ax.get_ylim()[1] for ax in members)
        labels = [format_value(low), format_value(high)]
        ranges[name] = dict(min=float(low), max=float(high), labels=labels)
        for ax in members:
            ax.set_ylim(low, high)
            ax.set_yticks([low, high])
            ticks = [t for t in ax.texts if t.get_position()[0] == -.05 and t.get_transform() == ax.get_yaxis_transform()]
            if len(ticks) != 2:
                raise ValueError(f"Missing numeric axis labels for group {name}")
            for tick, label, fraction in zip(ticks, labels, (.2, .8)):
                tick.set_text(label)
                tick.set_y(low + (high - low) * fraction)
    return ranges, fonts
