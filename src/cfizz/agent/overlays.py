"""Validate a complete overlay selection before creating one undoable patch."""
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel

from .insulation_windows import select_insulation_window
from .parameters import layer_style_defaults


class OverlaySelection(BaseModel):
    version_id: str
    confirmed: bool
    bindings: dict[str, dict[Literal["loops", "insulation"], str]]
    render: bool = True


def overlay_patch(inspector, spec, selection):
    if spec["figure_type"] not in {"tracks_integrated", "hic_triangle", "hic_triangle_multi"}:
        raise ValueError("当前图形不支持叠加 TAD 或 Loop 标注。")
    layers = {layer["id"]: layer for panel in spec["panels"] for layer in panel["layers"]
              if layer["kind"] == "hic" and layer.get("visible", True)}
    bindings = selection.bindings
    if not selection.confirmed or not layers or set(bindings) != set(layers):
        raise ValueError("请确认每个可见 Hi-C 样本的文件配对。")
    roles = set(next(iter(bindings.values())))
    if not roles or any(set(row) != roles for row in bindings.values()):
        raise ValueError("请为每个样本选择相同类型的标注。")

    operations = []
    defaults = layer_style_defaults("tracks_integrated", "hic")
    selected = list(spec.get("workflow_source_ids") or [])
    sources = {source["id"]: source for source in spec["data_sources"]}
    existing = {str(inspector.resolve_path(source["path"])): source["id"]
                for source in sources.values() if source.get("role") in roles}
    seen = set()
    for layer_id, row in bindings.items():
        layer = layers[layer_id]
        anchor = sources[layer["source_id"]]
        style = layer.get("style", {})
        for role, raw in row.items():
            path = str(inspector.resolve_path(raw))
            if path in seen:
                raise ValueError("每个样本需要单独的标注文件。")
            seen.add(path)
            kind = "loop_tsv" if role == "loops" else "insulation_tsv"
            report = inspector.inspect(path, kind)
            if not report.usable:
                raise ValueError(f"{Path(path).name}: {report.error}")
            meta = report.metadata
            if spec["viewport"]["chrom"] not in meta.get("chromosomes", []):
                raise ValueError(f"{Path(path).name} 没有当前区域的染色体 {spec['viewport']['chrom']}。")
            updates = {role + "_path": path}
            if role == "loops":
                if meta.get("columns") or not meta.get("bedpe_coordinate_rows"):
                    raise ValueError("Loop 标注需要无表头的六列 BEDPE 坐标。")
            else:
                updates["window_size"] = select_insulation_window([path], style.get("window_size"))
            # Persist the controls shown in the panel so the request,
            # confirmation and actual CFIZZ call share the very same values.
            keys = (("loop_color", "loop_alpha", "loop_size") if role == "loops"
                    else ("boundary_cmap", "boundary_alpha"))
            for key in keys:
                if key not in style:
                    updates[key] = defaults[key]
            source_id = existing.get(path)
            if not source_id:
                source_id = "overlay_" + uuid4().hex
                operations.append({"op": "add_source", "source": {
                    "id": source_id, "path": path, "type": kind, "role": role,
                    "sample": anchor.get("sample") or anchor.get("label"), "label": Path(path).name,
                }})
            if selected and source_id not in selected:
                selected.append(source_id)
            for field, value in updates.items():
                if style.get(field) != value:
                    operations.append({"op": "update", "target_kind": "layer", "target_id": layer_id,
                                       "field": "style." + field, "value": value})
    if selected and selected != spec.get("workflow_source_ids"):
        operations.append({"op": "update", "target_kind": "figure",
                           "field": "workflow_source_ids", "value": selected})
    return {"summary": "TAD / Loop overlays", "operations": operations}
