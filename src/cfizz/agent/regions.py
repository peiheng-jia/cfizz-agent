"""Candidate viewports from paired compartment, loop and boundary results."""
import math
from copy import deepcopy


def compartment_blocks(control, treatment, resolution, sizes):
    import pandas as pd

    def read(path):
        table = pd.read_csv(path, sep="\t", usecols=lambda key: key.lower() in {"chrom", "start", "end", "e1"})
        table.columns = table.columns.str.lower()
        if set(table.columns) != {"chrom", "start", "end", "e1"}:
            raise ValueError("Expected chrom, start, end and E1 columns.")
        if table.duplicated(["chrom", "start"]).any():
            raise ValueError("Duplicate E1 bins. Check the selected tables.")
        return table.set_index(["chrom", "start", "end"])["e1"]

    pairs = pd.concat([read(control), read(treatment)], axis=1, join="inner").dropna()
    blocks = []
    for (chrom, start, end), (before, after) in pairs.sort_index().iterrows():
        if chrom not in sizes or not (0 <= start < end <= sizes[chrom]):
            continue
        if not all(math.isfinite(value) and value != 0 for value in (before, after)):
            continue
        if (before > 0) == (after > 0):
            continue
        if start % resolution or end - start != resolution:
            continue
        kind = "A_to_B" if before > 0 else "B_to_A"
        if blocks and (blocks[-1]["chrom"], blocks[-1]["end"], blocks[-1]["kind"]) == (chrom, start, kind):
            blocks[-1]["end"] = int(end)
            blocks[-1]["bins"] += 1
        else:
            blocks.append(dict(chrom=str(chrom), start=int(start), end=int(end), bins=1, kind=kind))

    for row in blocks:
        chrom = row["chrom"]
        limit = sizes[chrom] // resolution * resolution
        width = max(2 * round(4500000 / resolution), row["bins"] + 2) * resolution
        left = ((row["start"] + row["end"] - width) // (2 * resolution)) * resolution
        left = max(0, min(left, limit - width))
        row.update(view_start=left, view_end=min(limit, left + width))
        row["id"] = f"{chrom}:{row['start']}-{row['end']}:{row['kind']}"
    return blocks


def region_spec(base, block, control, treatment, name):
    spec = deepcopy(base)
    spec["figure_id"] = spec["export"]["output_basename"] = name
    spec["viewport"].update(chrom=block["chrom"], start=block["view_start"],
                            end=block["view_end"], focus_label=block["id"])
    method = {"loop_diff_region": "exact_cis_anchor_pair", "tad_diff_region": "mutual_nearest_50kb"}.get(
        base.get("figure_type"), "selected_e1_block")
    if "window" in block:
        spec.setdefault("workflow_options", {})["window_size"] = block["window"]
    spec["metadata"].update(viewport_selection=method,
                            comparison=dict(control=control, treatment=treatment, event=block))
    spec["title"] = f"{control} → {treatment} · {block['id']}"
    spec["data_sources"].sort(key=lambda src: 0 if src.get("sample") == control else 1)
    return spec


def _event(chrom, start, end, kind, grid, sizes, **extra):
    limit = sizes[chrom]
    padding = max(grid * 10, 250_000)
    left = max(0, (start - padding) // grid * grid)
    right = min(limit, ((end + padding + grid - 1) // grid) * grid)
    return dict(chrom=chrom, start=start, end=end, kind=kind, view_start=left, view_end=right,
                id=f"{chrom}:{start}-{end}:{kind}", **extra)


def _records(path, columns):
    import csv
    import gzip

    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8-sig") as stream:
        for i, row in enumerate(csv.reader(stream, delimiter="\t"), 1):
            if not row or row[0].startswith("#") or row[0].lower() in {"chrom", "chrom1", "chr"}:
                continue
            if len(row) >= 2 and row[1].lower() in {"start", "start1", "x1"}:
                continue
            if len(row) < columns:
                raise ValueError(f"Missing coordinate columns on line {i}.")
            yield row[:columns]


def loop_events(control, treatment, grid, sizes):
    """Compare exact, orientation-independent cis BEDPE calls."""
    def calls(path):
        result = set()
        for chrom, a, b, other, c, d in _records(path, 6):
            if chrom != other or chrom not in sizes:
                continue
            (a, b), (c, d) = sorted(((int(a), int(b)), (int(c), int(d))))
            if not (0 <= a < b <= sizes[chrom] and 0 <= c < d <= sizes[chrom]):
                raise ValueError("Invalid Loop coordinates. Check the reference genome.")
            result.add((chrom, a, b, c, d))
        return result

    before, after = calls(control), calls(treatment)
    events = []
    for key in sorted(before ^ after):
        chrom, a, b, c, d = key
        kind = "gain" if key in after else "lost"
        row = _event(chrom, a, max(b, d), kind, grid, sizes, anchors=[a, b, c, d])
        row["id"] = f"{chrom}:{a}-{b}/{c}-{d}:{kind}"
        events.append(row)
    return events


def boundary_events(control, treatment, grid, sizes):
    """Pair mutually nearest boundaries within 50 kb, preserving exact matches."""
    from bisect import bisect_left
    from collections import defaultdict
    import re
    from pathlib import Path

    def calls(path):
        match = re.search(r"(\d+)(kb|mb|bp)\.boundaries", Path(path).name, re.I)
        if not match:
            raise ValueError("Select per-sample boundary tables with a window such as 100kb.boundaries.tsv.")
        window = int(match[1]) * {"bp": 1, "kb": 1000, "mb": 1000000}[match[2].lower()]
        points = defaultdict(set)
        for chrom, start, end in _records(path, 3):
            if chrom not in sizes:
                continue
            start, end = int(start), int(end)
            if start < 0 or end > sizes[chrom] or end - start != grid or start % grid:
                raise ValueError("Boundary bins must match the insulation resolution.")
            points[chrom].add(start)
        return window, {chrom: sorted(values) for chrom, values in points.items()}

    window, before = calls(control)
    other, after = calls(treatment)
    if window != other:
        raise ValueError("Select the same boundary window for both samples.")

    def nearest(pos, values):
        index = bisect_left(values, pos)
        return min(values[max(0, index-1):index+1], key=lambda x: abs(x-pos), default=None)

    events = []
    for chrom in sorted(before.keys() | after.keys()):
        first, second = before.get(chrom, []), after.get(chrom, [])
        matched = set()
        for a in first:
            b = nearest(a, second)
            if b is not None and abs(a-b) <= 50000 and nearest(b, first) == a:
                matched.add(b)
                if a != b:
                    events.append(_event(chrom, min(a,b), max(a,b)+grid, "shift", grid, sizes,
                                         control_start=a, treatment_start=b, window=window))
            else:
                events.append(_event(chrom, a, a+grid, "lost", grid, sizes, window=window))
        for b in set(second) - matched:
            events.append(_event(chrom, b, b+grid, "gain", grid, sizes, window=window))
    return sorted(events, key=lambda row: (row["chrom"], row["start"], row["id"]))


def event_render_args(spec, kwargs, directory):
    """Use the public Loop renderer with only the selected BEDPE call."""
    from pathlib import Path

    comparison = spec.get("metadata", {}).get("comparison") or {}
    event = comparison.get("event") or {}
    if not event:
        return kwargs
    if event.get("chrom") != spec["viewport"]["chrom"]:
        raise ValueError("The selected event is on another chromosome. Select another event.")
    if spec["figure_type"] == "tad_diff_region" and "window" in event:
        viewport = spec["viewport"]
        if event["start"] < viewport["start"] or event["end"] > viewport["end"]:
            raise ValueError("The selected boundary is outside the viewport. Select another event.")
        hics = []
        for hic in kwargs["hics"]:
            role = "control" if hic["name"] == comparison["control"] else "treatment"
            if event["kind"] == "shift":
                label = f"{role}, shift {event[role + '_start']:,}"
            elif (role == "treatment") == (event["kind"] == "gain"):
                label = f"{role}, {event['kind']}"
            else:
                label = role
            hics.append(dict(hic, name=f"{hic['name']} ({label})"))
        return dict(kwargs, hics=hics)
    if spec["figure_type"] != "loop_diff_region" or "anchors" not in event:
        return kwargs
    a, b, c, d = event["anchors"]
    if a < kwargs["start"] or max(b, d) > kwargs["end"]:
        raise ValueError("The selected Loop is outside the viewport. Select another event.")
    names = list(kwargs["sample_names"])
    target = comparison["treatment" if event["kind"] == "gain" else "control"]
    index = names.index(target)
    names[index] += f" ({event['kind']})"
    bedpe = Path(directory) / "event.bedpe"
    bedpe.write_text(f"{event['chrom']}\t{a}\t{b}\t{event['chrom']}\t{c}\t{d}\n")
    paths = [None] * len(names)
    paths[index] = str(bedpe)
    return dict(kwargs, sample_names=names, loops_paths=paths)
