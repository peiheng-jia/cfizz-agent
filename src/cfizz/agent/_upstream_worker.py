"""Run with -I so the service's cfizz package cannot shadow the upstream renderer."""
from contextlib import redirect_stdout
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory


def render_loops(args):
    """Compose the upstream primitives without forcing the wrapper's five-bin mask."""
    from cfizz.io.loops import read_loops
    from cfizz.viz.heatmap import read_matrix_from_cooler
    from cfizz.viz.loop import add_loops_to_heatmap
    from cfizz.viz.layout import mask_diagonal

    paths, calls = args["mcool_paths"], args["loops_paths"]
    if not paths or len(paths) != len(calls) or len(paths) != len(args["sample_names"]):
        raise ValueError("Loop matrices, tables and labels must be paired")
    start, end = args["start"], args["end"]
    matrices = []
    for path in paths:
        matrix = read_matrix_from_cooler(path, args["resolution"], args["chrom"], start, end,
                                         args.get("balance", False))
        if matrix is None:
            raise ValueError(f"Failed to read {path}")
        if args.get("mask_diagonal", False):
            # Explicit legacy view only. Never modify a matrix returned by the reader.
            matrix = mask_diagonal(matrix, mask_width=2)
        matrices.append(matrix)
    fig = plot_heatmaps(matrices, args["sample_names"], start, end, args)
    for ax, matrix, path in zip(fig.axes, matrices, calls):
        if not path:
            continue
        data = read_loops(file_path=path, chrom=args["chrom"], start=start, end=end)
        add_loops_to_heatmap(ax, data, matrix, start, args["resolution"],
                             **{key: args[key] for key in ("loop_color", "loop_alpha", "loop_size")
                                if key in args})
    export_figure(fig, args["output_path"], args)


def plot_heatmaps(matrices, labels, start, end, args):
    from cfizz.viz import heatmap
    from cfizz_bridge.presentation import colorbars

    options = {key: args[key] for key in ("vmin", "vmax", "cmap", "color_scale", "plot_size",
                                          "chrom", "balance") if key in args}
    with colorbars(heatmap, args, labels):
        return heatmap.plot_multi_heatmap(matrices, sample_names=labels, start_pos=start,
                                          end_pos=end, **options)


def single_loop_options(args):
    # The single-panel upstream shortcut drops the sample title and fixes
    # plot_size to 4 cm. Its multi-panel equivalent accepts one named sample.
    options = {key: args[key] for key in (
        "chrom", "start", "end", "resolution", "balance", "cmap", "color_scale",
        "vmin", "vmax", "plot_size", "loop_color", "loop_alpha", "loop_size",
        "dpi", "formats", "mask_diagonal", "font_size",
    ) if key in args}
    return dict(options, mcool_paths=[args["source_path"]], loops_paths=[args["companion_path"]],
                sample_names=[args["sample_name"]], output_path=args["output"])


def render_tracks(args, *, standalone):
    preserve = args.pop("preserve_canvas", False)
    prefix = Path(args.pop("output"))
    formats = args.pop("formats")
    if not formats or not set(formats) <= {"png", "svg", "pdf"}:
        raise ValueError("Unsupported track format")
    from cfizz_bridge import measurement_canvas
    from cfizz_bridge.presentation import apply_font, prepare_tracks, finish_tracks, colorbars
    from contextlib import nullcontext
    tracks = args.get("tracks") or []
    groups = [track.pop("y_scale_group", None) for track in tracks]
    size = args.get("font_size", 5)
    ranges, fonts = {}, {}
    if standalone:
        from cfizz.api.integrated.tracks import simple as module
        plot = module.quick_plot
        args["region"] = module.GenomeRange(args.pop("chrom"), args.pop("start"), args.pop("end"))
        hook = "add_coordinate_labels_for_tracks"
    else:
        from cfizz.api.integrated import heatmap_tracks as module
        from cfizz.api.integrated.quick_plot import quick_plot_integrated as plot
        args["region"] = module.GenomeRange(*args["region"])
        args["svg_dpi"] = args["dpi"]
        hook = "_add_coordinate_labels"

    # Both pinned workflows close their figure after writing PNG and SVG.
    # Keep a reference during coordinate annotation for requested exports.
    annotate = getattr(module, hook)
    figure = None

    def capture(*values, **options):
        nonlocal figure, ranges, fonts
        if standalone:
            figure = (values[0] if values else options["ax"]).figure
        else:
            figure = values[0] if values else options["fig"]
        ranges, fonts = finish_tracks(figure, tracks, groups, standalone)
        return annotate(*values, **options)

    with TemporaryDirectory(dir=prefix.parent) as tmp:
        try:
            setattr(module, hook, capture)
            names = [hic.get("name") for hic in args.get("hics", [])]
            scales = nullcontext() if standalone else colorbars(module, args, names, integrated=True)
            with prepare_tracks(args, standalone), scales:
                options = {k: v for k, v in args.items() if k not in {"font_size", "shared_color_scale"}}
                plot(output=str(Path(tmp) / "plot"), **options)
        finally:
            setattr(module, hook, annotate)
        if figure is None:
            raise RuntimeError("Upstream track workflow did not create a figure")
        apply_font(figure, size, fonts)
        canvas = measurement_canvas(figure)
        canvas.draw()
        tight = figure.get_tightbbox(canvas.get_renderer())
        width, height = figure.get_size_inches()
        box = None if preserve else type(figure.bbox_inches).from_extents(
            tight.x0 - 0.1 if tight.x0 < 0 else 0, min(0, tight.y0 - 0.1),
            tight.x1 + 0.1 if tight.x1 > width else width, max(height, tight.y1 + 0.1)
        )
        for fmt in formats:
            figure.savefig(f"{prefix}.{fmt}", format=fmt, dpi=args["dpi"], bbox_inches=box)
        tolerance = 1 / figure.dpi
        clipped = preserve and (tight.x0 < -tolerance or tight.x1 > width + tolerance or
                                tight.y0 < -tolerance or tight.y1 > height + tolerance)
        return {"axis_ranges": ranges, "warnings": ["Content extends beyond the canvas. Increase margins or use automatic padding."]
                if clipped else []}


def render_insulation(args):
    from cfizz_bridge.insulation_panel import plot_hic_with_insulation as plot_panel
    import numpy as np
    from cfizz.io import read_cooler
    from cfizz.io.insulation import read_insulation_scores

    region = {key: args[key] for key in ("chrom", "start", "end")}
    matrix = read_cooler(args["source_path"], resolution=args["resolution"]).fetch(
        region["chrom"], region["start"], region["end"], balance=args.get("balance", False)
    )
    scores = read_insulation_scores(args["companion_path"], windows=args["window_size"], **region)
    if scores is None or scores.empty:
        raise ValueError("No insulation data in this region at the selected window")
    options = {key: args[key] for key in (
        "companion_path", "window_size", "resolution", "cmap", "boundary_color", "color",
        "boundary_cmap", "boundary_alpha", "font_size",
    )}
    figure = plot_panel(np.nan_to_num(matrix, nan=0.0), scores, **region, **options)
    export_figure(figure, args["output"], args)


def render_compartment(args):
    from cfizz.viz import compartment
    from cfizz_bridge.presentation import colorbars

    single = "source_path" in args
    paths = [args["oe_companion_path"]] if single else args["oe_npy_paths"]
    tables = [args["companion_path"]] if single else args["eig_tsv_paths"]
    names = [args["sample_name"]] if single else args["sample_names"]
    start = args["start"] if single else args["start_pos"]
    end = args["end"] if single else args["end_pos"]
    chrom, resolution = args["chrom"], args["resolution"]
    # Use the same enclosing bins for the matrix and the E1 rows. An
    # unaligned viewport must not shift the bars relative to the heatmap.
    start = start // resolution * resolution
    end = ((end + resolution - 1) // resolution) * resolution
    results = []
    if not len(paths) == len(tables) == len(names):
        raise ValueError("Each sample needs an E1 table and an O/E matrix")
    # A verified cache can either include the last partial bin or omit it
    # (cooltools). Restrict every sample to the same available interval.
    limits = []
    for path in paths:
        matrix = Path(path)
        sidecar = matrix.with_name(matrix.stem + "_meta.json")
        info = json.loads(sidecar.read_text()) if sidecar.is_file() else {}
        last = info.get("end_pos")
        limits.append(last)
        if last and (info.get("complete_bins_only") or
                     (info.get("stats") or {}).get("method") == "cooltools.expected_cis"):
            end = min(end, last // resolution * resolution)
    if end <= start:
        raise ValueError("No complete O/E bins in the selected interval")
    for i, name in enumerate(names):
        result = compartment.slice_compartment_region((
            tables[i], paths[i], name, i, chrom, resolution, start, end, str(Path(args["output"]).parent), 3
        ))
        if result["status"] != "success":
            raise ValueError(result["error"])
        grid = result["eig_df"]
        expected = range(start, end - resolution + 1, resolution)
        if (grid.empty or len(grid) != len(expected) or any(
            left != bp or right != min(bp + resolution, limits[i] or end)
            for left, right, bp in zip(grid["start"], grid["end"], expected)
        )):
            raise ValueError(f"{name}: E1 bins do not match the selected O/E interval")
        results.append(result)

    # Only replace the upstream output callback. The plot function owns all axes.
    original = compartment.save_figure
    try:
        compartment.save_figure = lambda fig, prefix: export_figure(fig, prefix, args)
        options = {k: args[k] for k in ("vmin", "vmax", "bar_height_ratio", "plot_size") if k in args}
        with colorbars(compartment, args, names, results=results):
            compartment.plot_multi_compartment(results, args["output"], start_pos=start,
                                               end_pos=end, chrom=chrom, **options)
    finally:
        compartment.save_figure = original


def export_figure(fig, prefix, args):
    from cfizz_bridge.presentation import apply_font
    apply_font(fig, args.get("font_size", 5))
    for fmt in args["formats"]:
        if fmt not in {"png", "svg", "pdf"}:
            raise ValueError("Unsupported figure format")
        fig.savefig(f"{prefix}.{fmt}", format=fmt, dpi=args["dpi"], bbox_inches="tight")


def runtime_signature(entrypoint):
    """Inspect the registered CFIZZ callable so the model sees the installed API."""
    import importlib
    import inspect

    module_name, separator, attribute = entrypoint.rpartition(".")
    if not separator:
        return {"runtime_verified": False, "runtime_parameters": []}
    try:
        function = getattr(importlib.import_module(module_name), attribute)
        signature = inspect.signature(function)
    except (ImportError, AttributeError, TypeError, ValueError):
        return {"runtime_verified": False, "runtime_parameters": []}
    parameters = []
    for parameter in signature.parameters.values():
        if parameter.kind in {inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD}:
            parameters.append({
                "name": parameter.name,
                "kind": "variadic_positional" if parameter.kind == inspect.Parameter.VAR_POSITIONAL else "variadic_keyword",
            })
            continue
        parameters.append({
            "name": parameter.name,
            "required": parameter.default is inspect.Parameter.empty,
        })
    return {
        "runtime_verified": True,
        "runtime_parameters": parameters,
    }


def main():
    source = Path(sys.argv[1]).resolve()
    sys.path.insert(0, str(source))
    import cfizz
    if Path(cfizz.__file__).resolve() != source / "cfizz" / "__init__.py":
        raise RuntimeError("Unexpected CFIZZ import location")
    # The bridge is a separate package. cfizz.__path__ stays pinned to source.
    sys.path.insert(1, str(Path(__file__).resolve().parents[2]))
    from cfizz.viz.heatmap import read_matrix_from_cooler

    request = json.load(sys.stdin)
    args = request["args"]
    if request.get("operation") == "signatures":
        with redirect_stdout(sys.stderr):
            signatures = {name: runtime_signature(name) for name in args}
        print(json.dumps(signatures))
        return
    if request.get("operation") == "compute_oe":
        from cfizz_bridge.oe import chromosome_oe
        output = sys.stdout

        def report(stage, progress):
            print("progress", json.dumps([stage, progress]), file=output, flush=True)

        with redirect_stdout(sys.stderr):
            path = chromosome_oe(**args, report=report)
        print(json.dumps(path))
        return
    if request["figure_type"] == "tad_insulation":
        render_insulation(args)
        return
    if request["figure_type"] in {"compartment", "compartment_multi", "compartment_diff_region"}:
        render_compartment(args)
        return
    if request["figure_type"] == "tracks_mixed" or ("region" in args and "hics" in args):
        with redirect_stdout(sys.stderr):
            report = render_tracks(args, standalone=request["figure_type"] == "tracks_mixed")
        print(json.dumps(report))
        return
    if request["figure_type"] == "loop_heatmap":
        render_loops(single_loop_options(args))
        return
    if request["figure_type"] in {"loop_multi", "loop_diff_region"}:
        render_loops(args)
        return
    if request["figure_type"] == "hic_square":
        paths, labels = [args["source_path"]], [args["sample_name"]]
        start, end, prefix = args["start"], args["end"], args["output"]
    elif request["figure_type"] == "hic_multi":
        paths, labels = args["file_paths"], args["sample_names"]
        start, end, prefix = args["start_pos"], args["end_pos"], args["output_prefix"]
    else:
        raise ValueError("Unsupported upstream workflow")
    matrices = [read_matrix_from_cooler(path, args["resolution"], args["chrom"], start, end,
                                        args.get("balance", False)) for path in paths]
    if any(matrix is None for matrix in matrices):
        raise ValueError("Failed to load a Hi-C matrix")
    fig = plot_heatmaps(matrices, labels, start, end, args)
    export_figure(fig, prefix, args)


if __name__ == "__main__":
    main()
