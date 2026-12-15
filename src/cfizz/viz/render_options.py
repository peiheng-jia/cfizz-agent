"""Scoped presentation options for CFIZZ renders.

Context variables keep concurrent requests isolated. Outside this context all
existing API defaults and exports are unchanged.
"""
from contextlib import contextmanager
from contextvars import ContextVar

_OPTIONS = ContextVar("cfizz_render_options", default={})


@contextmanager
def render_options(**options):
    token = _OPTIONS.set(options)
    try:
        yield options
    finally:
        _OPTIONS.reset(token)


def record_axis_range(group, low, high, formatter):
    ranges = _OPTIONS.get().get("axis_ranges")
    if group and ranges is not None:
        ranges[group] = {"min": float(low), "max": float(high),
                         "labels": [formatter(low), formatter(high)]}


def shared_color_scale():
    return _OPTIONS.get().get("shared_color_scale", True)


def base_font_size(default=5):
    return _OPTIONS.get().get("layout", {}).get("font_size", default)


def save_rendered_figure(fig, *args, **kwargs):
    options = _OPTIONS.get()
    if options and not getattr(fig, "_cfizz_clipping_checked", False):
        from matplotlib.text import Text
        from matplotlib.transforms import Bbox

        # The agent supplies a display label separately from filenames and cache keys.
        title = options.get("sample_title")
        if title and fig.axes:
            fig.axes[0].set_title(title, fontsize=base_font_size(), parse_math=False)
        native = options.get("native_layout", False)
        if not native and "font_size" in options.get("layout", {}):
            for text in fig.findobj(Text):
                text.set_fontsize(base_font_size())
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
        bounds = fig.bbox
        preserve = native and options.get("preserve_canvas", False)
        if preserve:
            fig._cfizz_export_box = None
        elif native:
            # Preserve the renderer's width, margins, and data coordinates.
            # Extend only the export box if text approaches a vertical edge.
            tight = fig.get_tightbbox(renderer)
            width, height = fig.get_size_inches()
            pad = 0.1
            fig._cfizz_export_box = Bbox.from_extents(
                0, min(0, tight.y0 - pad), width, max(height, tight.y1 + pad)
            )
        clipped = any(
            text.get_visible() and text.get_text().strip()
            and not text.get_clip_on()
            and (box.x0 < bounds.x0 - 1 or box.x1 > bounds.x1 + 1
                 or (preserve and (box.y0 < bounds.y0 - 1 or box.y1 > bounds.y1 + 1)))
            for text in fig.findobj(Text)
            for box in [text.get_window_extent(renderer)]
        )
        if clipped and (native or not options.get("tight_export")):
            options.setdefault("warnings", []).append(
                "Some labels or colorbar text extend beyond the canvas. Increase margins, reduce font size, or shorten labels."
            )
        fig._cfizz_clipping_checked = True
    if options:
        kwargs["bbox_inches"] = getattr(fig, "_cfizz_export_box", "tight")
        if options.get("dpi"):
            kwargs["dpi"] = options["dpi"]
    return fig.savefig(*args, **kwargs)
