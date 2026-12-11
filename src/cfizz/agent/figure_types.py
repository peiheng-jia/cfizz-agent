"""Authoritative CFIZZ visualization capability catalogue.

The catalogue is deliberately broader than the left-hand selector.  A
``direct`` item can be applied to the current single-sample figure.  A
``conversation`` item needs the planner to bind several files/samples or run
an analysis workflow first.  Both modes must ultimately call the listed
CFIZZ entrypoint; the Agent is not allowed to substitute its own plot.
"""

from __future__ import annotations

import importlib
import inspect
from functools import lru_cache
from typing import Any, Dict, List


def _item(
    figure_id: str,
    category: str,
    label: str,
    entrypoint: str,
    *,
    mode: str,
    available_from: tuple[str, ...] = (),
    requires: tuple[str, ...] = (),
    hic_count: tuple[int, int | None] | None = None,
    description: str,
    ready: bool = True,
    track_mode: str = "none",
) -> Dict[str, Any]:
    if track_mode not in {"none", "integrated", "standalone"}:
        raise ValueError(f"未知轨道能力：{track_mode!r}")
    if hic_count is None and mode == "direct" and {"cool", "mcool"}.intersection(available_from):
        hic_count = (1, 1)
    item = {
        "id": figure_id,
        "category": category,
        "label": label,
        "entrypoint": entrypoint,
        "selection_mode": mode,
        "available_from": list(available_from),
        "requires": list(requires),
        "description": description,
        "ready": ready,
        # ``integrated`` means that the listed CFIZZ entrypoint accepts Hi-C
        # and track layers in one figure.  ``standalone`` is a track-only
        # renderer; it must not be treated as an append-to-Hi-C capability.
        "track_mode": track_mode,
    }
    if hic_count is not None:
        item["input_cardinality"] = {
            "hic": {"min": hic_count[0], "max": hic_count[1]},
        }
    return item


# Every user-facing figure documented by CFIZZ is represented here.  Several
# rows intentionally share an entrypoint: they are distinct scientific
# workflows/configurations of the same official CFIZZ renderer.
FIGURE_TYPES: List[Dict[str, Any]] = [
    _item("hic_triangle", "basic_hic", "三角 Hi-C 热图", "cfizz.api.quick_plot_integrated", mode="direct", available_from=("cool", "mcool"), description="使用一个明确选定的 Hi-C 样本绘制局部染色质互作三角热图；可在同一张图下方放置 CFIZZ 轨道。", track_mode="integrated"),
    _item("hic_square", "basic_hic", "方形 Hi-C 热图", "cfizz.api.plot_hic_square", mode="direct", available_from=("cool", "mcool"), description="标准方形接触矩阵。"),
    _item("hic_multi", "comparison", "双样本方形 Hi-C 对比", "cfizz.api.generate_multi_heatmap", mode="direct", available_from=("cool", "mcool"), requires=("两个 cool/mcool",), hic_count=(2, 2), description="使用 CFIZZ 多样本矩阵接口，将两个明确勾选的 Hi-C 样本按同一区域进行方形矩阵比较；该官方接口不带轨道面板。"),
    _item("hic_triangle_multi", "comparison", "双样本三角 Hi-C 对比", "cfizz.api.quick_plot_integrated", mode="direct", available_from=("cool", "mcool"), requires=("两个 cool/mcool",), hic_count=(2, 2), description="使用 CFIZZ 官方整合接口，将两个明确勾选的 Hi-C 样本上下镜像绘制为 FOXJ1 示例风格的三角热图；可在下方放置轨道。", track_mode="integrated"),

    _item("compartment_multi", "compartment", "多样本 Compartment 对比", "cfizz.api.generate_multi_compartment_from_mcool", mode="conversation", requires=("多个 cool/mcool", "每个样本的 E1 TSV"), hic_count=(2, None), description="由 mcool 自动计算 O/E，按样本配对 E1。"),
    _item("compartment", "compartment", "A/B Compartment 区域图", "cfizz.api.plot_hic_compartment", mode="direct", available_from=("cool", "mcool"), requires=("E1 TSV",), description="区域 O/E 热图与 E1 轨道。"),

    _item("tad_insulation", "tad", "Hi-C + insulation 联合图", "cfizz.api.plot_hic_insulation", mode="direct", available_from=("cool", "mcool"), requires=("Insulation TSV",), description="CFIZZ 上方面板显示三角 Hi-C 与 TAD 边界，下方面板显示同一区间的 insulation score 曲线及边界标记。"),
    _item("tad_multi", "tad", "多样本 TAD 边界对比", "cfizz.api.quick_plot_integrated", mode="conversation", requires=("多个 cool/mcool", "每个样本的 Insulation TSV"), hic_count=(2, None), description="每个样本绑定各自 insulation 结果，以整合视图显示上下对齐的三角 Hi-C 和 TAD 边界。"),

    _item("loop_heatmap", "loop", "Loop 标注热图", "cfizz.api.plot_hic_loops", mode="direct", available_from=("cool", "mcool"), requires=("Loop BEDPE/TSV",), description="在 Hi-C 热图中标注 loop。"),
    _item("loop_integrated", "loop", "整合布局 Loop 标注热图", "cfizz.api.quick_plot_integrated", mode="direct", available_from=("cool", "mcool"), requires=("Loop BEDPE/TSV",), description="Hi-C 与 Loop 标注，无其他轨道。"),
    _item("loop_integrated_multi", "loop", "多样本整合布局 Loop 对比", "cfizz.api.quick_plot_integrated", mode="conversation", requires=("多个 cool/mcool", "每个样本的 Loop BEDPE/TSV"), hic_count=(2, None), description="每个样本独立绑定 Loop 标注，无其他轨道。"),
    _item("loop_multi", "loop", "多样本 Loop 区域对比", "cfizz.api.plot_multi_heatmap_with_loops", mode="conversation", requires=("多个 cool/mcool", "每个样本的 Loop BEDPE/TSV"), hic_count=(2, None), description="多个样本的 loop 标注热图对比。"),

    _item("tracks_integrated", "tracks", "Hi-C 多组学整合图", "cfizz.api.quick_plot_integrated", mode="conversation", requires=("Hi-C", "BigWig/GTF/BED 中至少一种"), hic_count=(1, None), description="CFIZZ 官方整合接口：Hi-C、BigWig/GTF/BED 轨道，以及可选的 Loop BEDPE 与 insulation/TAD 边界可在同一张图绘制。", track_mode="integrated"),
    _item("tracks_mixed", "tracks", "轨道组合图（无 Hi-C）", "cfizz.api.plot_track_files", mode="conversation", requires=("BigWig/GTF/BED",), description="不同类型轨道的独立组合图，不需要 Hi-C。", track_mode="standalone"),

    _item("compartment_diff_region", "differential", "Altered compartment regions", "cfizz.api.generate_multi_compartment_from_mcool", mode="conversation", requires=("差异结果", "多样本 E1 TSV"), description="A_to_B/B_to_A 区域的多样本比较。"),
    _item("tad_diff_region", "differential", "Altered TAD regions", "cfizz.api.quick_plot_integrated", mode="conversation", requires=("差异边界结果或每个样本的 Boundaries TSV", "多样本 Hi-C/Insulation"), hic_count=(2, None), description="Unique/shift 边界区域的多样本比较；可用一个全局差异边界表，或每个 Hi-C 样本各选一份普通 boundaries 表，范围按差异事件自动定位；可沿用 CFIZZ 整合接口放置轨道。", track_mode="integrated"),
    _item("loop_diff_region", "differential", "Altered loop regions", "cfizz.api.plot_multi_heatmap_with_loops", mode="conversation", requires=("差异 Loop", "多样本 Hi-C"), description="gain/lost loop 的区域对比。", hic_count=(2, None)),
]


def _role(minimum: int = 0, maximum: int | None = None, *, label: str, per_anchor: bool = False) -> Dict[str, Any]:
    return {"min": minimum, "max": maximum, "label": label, "per_anchor": per_anchor}


def _contract(
    roles: Dict[str, Dict[str, Any]],
    *,
    allowed_roles: tuple[str, ...] | None = None,
    any_of: tuple[Dict[str, Any], ...] = (),
    pairing: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    return {
        "roles": roles,
        "allowed_roles": list(allowed_roles or tuple(roles)),
        "any_of": list(any_of),
        "pairing": pairing,
    }


_HIC_ONE = _role(1, 1, label="Hi-C")
_HIC_TWO = _role(2, 2, label="Hi-C")
_HIC_MULTI = _role(2, None, label="Hi-C")
_OPTIONAL = _role(0, None, label="可选轨道")
_OPTIONAL_LOOPS = _role(0, None, label="Loop BEDPE")
_OPTIONAL_INSULATION = _role(0, None, label="Insulation TSV")
_PAIR_INSULATION = {
    "anchor_role": "hic", "companion_roles": ["insulation"], "requires_confirmation": True,
}
_PAIR_LOOPS = {
    "anchor_role": "hic", "companion_roles": ["loops"], "requires_confirmation": True,
}
# Every catalogue row has an explicit machine-readable contract.  UI labels
# remain explanatory only; no component is allowed to infer scientific input
# roles by searching for words such as "TAD" or "Loop".
INPUT_CONTRACTS: Dict[str, Dict[str, Any]] = {
    "hic_triangle": _contract({"hic": _HIC_ONE, "signal": _OPTIONAL, "gene_annotation": _OPTIONAL, "intervals": _OPTIONAL, "loops": _OPTIONAL_LOOPS, "insulation": _OPTIONAL_INSULATION}),
    "hic_square": _contract({"hic": _HIC_ONE}),
    "hic_multi": _contract({"hic": _HIC_TWO}),
    "hic_triangle_multi": _contract({"hic": _HIC_TWO, "signal": _OPTIONAL, "gene_annotation": _OPTIONAL, "intervals": _OPTIONAL, "loops": _OPTIONAL_LOOPS, "insulation": _OPTIONAL_INSULATION}),
    "compartment_multi": _contract({"hic": _HIC_MULTI, "compartment": _role(1, 1, label="E1", per_anchor=True)}, pairing={"anchor_role": "hic", "companion_roles": ["compartment"], "requires_confirmation": True}),
    "compartment": _contract({"hic": _HIC_ONE, "compartment": _role(1, 1, label="E1"),
                               "oe": _role(0, 1, label="预计算 O/E 矩阵")}),
    "tad_insulation": _contract({"hic": _HIC_ONE, "insulation": _role(1, 1, label="Insulation")} , pairing=_PAIR_INSULATION),
    "tad_multi": _contract(
        {"hic": _HIC_MULTI, "insulation": _role(1, 1, label="Insulation", per_anchor=True)},
        pairing=_PAIR_INSULATION,
    ),
    "loop_heatmap": _contract({"hic": _HIC_ONE, "loops": _role(1, 1, label="Loop")}),
    "loop_integrated": _contract({"hic": _HIC_ONE, "loops": _role(1, 1, label="Loop")}),
    "loop_integrated_multi": _contract({"hic": _HIC_MULTI, "loops": _role(1, 1, label="Loop", per_anchor=True)}, pairing=_PAIR_LOOPS),
    "loop_multi": _contract(
        {"hic": _HIC_MULTI, "loops": _role(1, 1, label="Loop", per_anchor=True)},
        pairing=_PAIR_LOOPS,
    ),
    "tracks_integrated": _contract(
        {"hic": _role(1, None, label="Hi-C"), "signal": _OPTIONAL, "gene_annotation": _OPTIONAL, "intervals": _OPTIONAL, "loops": _OPTIONAL_LOOPS, "insulation": _OPTIONAL_INSULATION},
        any_of=({"roles": ["signal", "gene_annotation", "intervals"], "min": 1},),
    ),
    "tracks_mixed": _contract(
        {"signal": _OPTIONAL, "gene_annotation": _OPTIONAL, "intervals": _OPTIONAL},
        any_of=({"roles": ["signal", "gene_annotation", "intervals"], "min": 1},),
    ),
    "compartment_diff_region": _contract({"hic": _HIC_MULTI, "compartment": _role(1, 1, label="E1", per_anchor=True)}, pairing={"anchor_role": "hic", "companion_roles": ["compartment"], "requires_confirmation": True}),
    "tad_diff_region": _contract({"hic": _HIC_MULTI, "insulation": _role(2, None, label="Insulation"), "boundaries": _role(1, None, label="差异边界或每样本 Boundaries")}),
    "loop_diff_region": _contract({"hic": _HIC_MULTI, "loops": _role(1, None, label="差异 Loop")}),
}

if set(INPUT_CONTRACTS) != {item["id"] for item in FIGURE_TYPES}:  # pragma: no cover - import-time invariant
    missing = {item["id"] for item in FIGURE_TYPES} - set(INPUT_CONTRACTS)
    extra = set(INPUT_CONTRACTS) - {item["id"] for item in FIGURE_TYPES}
    raise RuntimeError(f"CFIZZ input contracts mismatch; missing={sorted(missing)}, extra={sorted(extra)}")
for _figure_item in FIGURE_TYPES:
    _figure_item["input_contract"] = INPUT_CONTRACTS[_figure_item["id"]]
    if _figure_item["entrypoint"] == "cfizz.api.quick_plot_integrated":
        _figure_item["function_inputs"] = {
            "hics": ["cool", "mcool"],
            "tracks": ["bigwig", "gtf", "gff", "bed"],
            "hic_overlays": {
                "loops_path": {"role": "loops", "format": "headerless BEDPE", "columns": ["chrom1", "start1", "end1", "chrom2", "start2", "end2"]},
                "insulation_path": {"role": "insulation", "format": "TSV", "columns": ["chrom", "start", "end", "log2_insulation_score_<window>", "is_boundary_<window>"]},
            },
        }
    elif _figure_item["id"] == "tad_insulation":
        _figure_item["function_inputs"] = {
            "source_path": ["cool", "mcool"],
            "companion_path": ["insulation_tsv"],
            "aligned_panels": ["hic_triangle_with_boundaries", "insulation_score_track"],
        }
    hic_rule = INPUT_CONTRACTS[_figure_item["id"]]["roles"].get("hic")
    if hic_rule:
        _figure_item["input_cardinality"] = {"hic": {"min": hic_rule["min"], "max": hic_rule["max"]}}


FIGURE_TYPE_BY_ID = {item["id"]: item for item in FIGURE_TYPES}
if len(FIGURE_TYPE_BY_ID) != len(FIGURE_TYPES):  # pragma: no cover - import-time invariant
    raise RuntimeError("CFIZZ figure catalogue contains duplicate IDs")

DIRECT_FIGURE_TYPE_IDS = {
    item["id"] for item in FIGURE_TYPES
    if item["ready"] and item["selection_mode"] == "direct"
}
# A conversation workflow is still a first-class FigureSpec.  Its input
# binding is performed by the allow-listed render adapter, never by generated
# Python.  Keeping all registered IDs here prevents the old failure mode where
# the model understood a CFIZZ request correctly but FigureSpec rejected it
# before the official API could be called.
READY_FIGURE_TYPE_IDS = {
    item["id"] for item in FIGURE_TYPES if item["ready"]
}


_ENGLISH_FIGURE_LABELS = {
    "hic_triangle": "Triangular Hi-C heatmap", "hic_square": "Square Hi-C heatmap",
    "hic_multi": "Two-sample square Hi-C comparison", "hic_triangle_multi": "Two-sample triangular Hi-C comparison",
    "compartment": "A/B compartment region", "compartment_multi": "Multi-sample compartment comparison",
    "tad_insulation": "Hi-C and insulation", "tad_multi": "Multi-sample TAD comparison",
    "loop_heatmap": "Loop-annotated heatmap", "loop_integrated": "Integrated loop-annotated heatmap",
    "loop_multi": "Multi-sample loop comparison", "loop_integrated_multi": "Multi-sample integrated loop comparison",
    "tracks_integrated": "Integrated Hi-C multi-omics view", "tracks_mixed": "Track-only view",
    "compartment_diff_region": "Altered compartment regions", "tad_diff_region": "Altered TAD regions",
    "loop_diff_region": "Altered loop regions",
}

_ENGLISH_FIGURE_DESCRIPTIONS = {
    "hic_triangle": "Triangular contact heatmap for one selected Hi-C sample, with optional tracks below.",
    "hic_square": "Square contact matrix for one selected Hi-C sample.",
    "hic_multi": "Compare two selected Hi-C samples as aligned square contact matrices.",
    "hic_triangle_multi": "Compare two selected Hi-C samples as mirrored triangular heatmaps, with optional tracks.",
    "compartment": "Regional observed/expected contact heatmap with an E1 compartment track.",
    "compartment_multi": "Compare compartments across samples using each sample's E1 file and computed observed/expected matrix.",
    "tad_insulation": "Triangular Hi-C and TAD boundaries above a matching insulation score track.",
    "tad_multi": "Compare sample-specific insulation and TAD boundaries on aligned triangular Hi-C panels.",
    "loop_heatmap": "Mark loops on a Hi-C contact heatmap.",
    "loop_integrated": "Triangular Hi-C with loop annotations and no additional tracks.",
    "loop_multi": "Compare loop annotations across multiple Hi-C samples.",
    "loop_integrated_multi": "Compare sample-specific loops on integrated triangular Hi-C panels without additional tracks.",
    "tracks_integrated": "Combine Hi-C with BigWig, gene, interval, and optional loop or TAD tracks.",
    "tracks_mixed": "Combine signal and annotation tracks without a Hi-C panel.",
    "compartment_diff_region": "Compare samples in regions with altered A/B compartment assignments.",
    "tad_diff_region": "Compare samples near altered, unique, or shifted TAD boundaries.",
    "loop_diff_region": "Compare samples in regions with gained or lost loops.",
}


def figure_type_catalog(language: str = "zh-CN") -> List[Dict[str, Any]]:
    from copy import deepcopy
    catalog = deepcopy(FIGURE_TYPES)
    for item in catalog:
        item["label_i18n"] = {"zh-CN": item["label"], "en": _ENGLISH_FIGURE_LABELS[item["id"]]}
    if language == "en":
        translations = {
            "BigWig/GTF/BED 中至少一种": "At least one BigWig/GTF/BED track",
            "两个 cool/mcool": "Two cool/mcool files", "多个 cool/mcool": "Multiple cool/mcool files",
            "多样本 E1 TSV": "E1 TSV for each sample", "多样本 Hi-C": "Multiple Hi-C samples",
            "多样本 Hi-C/Insulation": "Hi-C and Insulation for each sample",
            "差异 Loop": "Altered Loop calls", "差异结果": "Precomputed altered-feature results",
            "差异边界结果或每个样本的 Boundaries TSV": "Altered boundaries or a Boundaries TSV per sample",
            "每个样本的 E1 TSV": "E1 TSV for each sample",
            "每个样本的 Insulation TSV": "Insulation TSV for each sample",
            "每个样本的 Loop BEDPE/TSV": "Loop BEDPE/TSV for each sample",
            "可选轨道": "Optional tracks", "差异边界或每样本 Boundaries": "Altered or per-sample boundaries",
            "预计算 O/E 矩阵": "Precomputed O/E matrix",
        }
        for item in catalog:
            item["label"] = _ENGLISH_FIGURE_LABELS[item["id"]]
            item["description"] = _ENGLISH_FIGURE_DESCRIPTIONS[item["id"]]
            item["requires"] = [translations.get(value, value) for value in item["requires"]]
            for role in item["input_contract"]["roles"].values():
                if "label" in role:
                    role["label"] = translations.get(role["label"], role["label"])
    return catalog


_ROLE_FORMATS = {
    "hic": ("cool", "mcool"),
    "signal": ("bw", "bigwig"),
    "gene_annotation": ("gtf", "gff"),
    "intervals": ("bed",),
    "loops": ("headerless bedpe",),
    "insulation": ("tsv with matching score and boundary window columns",),
    "boundaries": ("tad boundaries tsv",),
    "compartment": ("e1 tsv",),
    "oe": ("oe npy",),
}


def function_catalog() -> List[Dict[str, Any]]:
    """Summarize registered official API functions independently of figure names.

    Figure contracts still define required counts.  This index answers what
    a renderer can accept across its supported figure configurations.
    """
    functions: Dict[str, Dict[str, Any]] = {}
    for item in FIGURE_TYPES:
        entrypoint = item["entrypoint"]
        function = functions.setdefault(entrypoint, {
            "entrypoint": entrypoint, "figure_types": [], "accepted_inputs": {},
        })
        function["figure_types"].append(item["id"])
        for role in item["input_contract"]["roles"]:
            function["accepted_inputs"][role] = list(_ROLE_FORMATS.get(role, (role,)))
        if item.get("function_inputs"):
            function["nested_inputs"] = item["function_inputs"]
    catalog = list(functions.values())
    for function in catalog:
        runtime = _runtime_signature(function["entrypoint"])
        function.update(runtime)
    return catalog


@lru_cache(maxsize=None)
def _runtime_signature(entrypoint: str) -> Dict[str, Any]:
    """Inspect the registered CFIZZ callable so the model sees the installed API."""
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


def figure_track_mode(figure_type: str | None) -> str:
    """Return the declared CFIZZ track capability for a figure type.

    This is intentionally a catalogue lookup instead of a UI/backend list of
    special cases.  It keeps the rule auditable when another official CFIZZ
    renderer gains an integrated track panel.
    """
    return str((FIGURE_TYPE_BY_ID.get(str(figure_type)) or {}).get("track_mode", "none"))


def supports_integrated_tracks(figure_type: str | None) -> bool:
    return figure_track_mode(figure_type) == "integrated"


def direct_figure_type_ids() -> set[str]:
    return set(DIRECT_FIGURE_TYPE_IDS)
