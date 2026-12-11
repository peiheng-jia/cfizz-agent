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


def shared_color_scale():
    return _OPTIONS.get().get("shared_color_scale", True)


def base_font_size(default=5):
    return _OPTIONS.get().get("layout", {}).get("font_size", default)


def save_rendered_figure(fig, *args, **kwargs):
    options = _OPTIONS.get()
    layout = options.get("layout", {})
    if layout and not getattr(fig, "_cfizz_layout_applied", False):
        from matplotlib.text import Text
        if not options.get("native_layout"):
            # Transform axes in physical coordinates. Data limits and arrays
            # remain untouched; colorbars retain their physical width.
            axes = [ax for ax in fig.axes if not hasattr(ax, "_colorbar")]
            if axes:
                old_width, old_height = fig.get_size_inches() * 2.54
                left = min(ax.get_position().x0 for ax in axes) * old_width
                right = max(ax.get_position().x1 for ax in axes) * old_width
                width = float(layout.get("width_cm", right - left))
                new_left = float(layout.get("left_margin_cm", left))
                new_right = float(layout.get("right_margin_cm", old_width - right))
                total = new_left + width + new_right
                scale = width / (right - left)
                for ax in fig.axes:
                    pos = ax.get_position()
                    x, w = pos.x0 * old_width, pos.width * old_width
                    if hasattr(ax, "_colorbar"):
                        x = new_left + width + (x - right)
                    else:
                        x = new_left + (x - left) * scale
                        w *= scale
                    ax.set_position([x / total, pos.y0, w / total, pos.height])
                fig.set_size_inches(total / 2.54, old_height * scale / 2.54)
        if "font_size" in layout and not options.get("native_layout"):
            for text in fig.findobj(Text):
                text.set_fontsize(layout["font_size"])
        fig._cfizz_layout_applied = True
    if options and not getattr(fig, "_cfizz_clipping_checked", False):
        from matplotlib.text import Text
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
        # Fixed-width exports still need room above/below the plotting axes.
        # Existing compartment layouts place the E1 baseline at y=0 and rely
        # on tight-bbox export. Preserve those axes at their physical size and
        # add vertical canvas space instead of cutting off labels or matrices.
        tight = fig.get_tightbbox(renderer)
        old_width, old_height = fig.get_size_inches()
        bottom = max(0.0, -tight.y0 + 0.03) if tight.y0 < 0 else 0.0
        top = max(0.0, tight.y1 - old_height + 0.03) if tight.y1 > old_height else 0.0
        if bottom or top:
            new_height = old_height + bottom + top
            positions = [(ax, ax.get_position().frozen()) for ax in fig.axes]
            figure_text = [(text, text.get_position()) for text in fig.texts if text.get_transform() == fig.transFigure]
            fig.set_size_inches(old_width, new_height)
            for ax, pos in positions:
                ax.set_position([pos.x0, (pos.y0 * old_height + bottom) / new_height,
                                 pos.width, pos.height * old_height / new_height])
            for text, (x, y) in figure_text:
                text.set_position((x, (y * old_height + bottom) / new_height))
            fig.canvas.draw()
            renderer = fig.canvas.get_renderer()
        bounds = fig.bbox
        clipped = any(
            text.get_visible() and text.get_text().strip()
            and not text.get_clip_on()
            and (box.x0 < bounds.x0 - 1 or box.x1 > bounds.x1 + 1
                 or box.y0 < bounds.y0 - 1 or box.y1 > bounds.y1 + 1)
            for text in fig.findobj(Text)
            for box in [text.get_window_extent(renderer)]
        )
        if clipped:
            diagnostics = options.setdefault("warnings", [])
            message = "Some labels or colorbar text extend beyond the canvas. Increase margins, reduce font size, or shorten labels."
            if message not in diagnostics:
                diagnostics.append(message)
        fig._cfizz_clipping_checked = True
    if options:
        # Preserve requested physical dimensions across raster/vector formats.
        kwargs["bbox_inches"] = None
        if options.get("dpi"):
            kwargs["dpi"] = options["dpi"]
    return fig.savefig(*args, **kwargs)
