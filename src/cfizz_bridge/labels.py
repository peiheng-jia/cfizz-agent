def track_label_margin_cm(labels, font_size=5):
    """Reserve space for the widest track label plus 5 mm padding."""
    from matplotlib.font_manager import FontProperties
    from matplotlib.textpath import TextToPath

    measure = TextToPath()
    prop = FontProperties(size=font_size)
    widths = (measure.get_text_width_height_descent(label, prop, False)[0] for label in labels)
    return min(20, max(2.0, round(max(widths, default=0) * 2.54 / 72 + 0.5, 1)))
