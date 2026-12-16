"""Agent-specific presentation adapters for the read-only CFIZZ dependency."""


def measurement_canvas(figure):
    """Attach an Agg renderer if a backend or a closed figure only has a base canvas."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    if not isinstance(figure.canvas, FigureCanvasAgg):
        return FigureCanvasAgg(figure)
    return figure.canvas
