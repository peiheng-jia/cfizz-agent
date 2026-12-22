"""Plan a new figure from the files selected in the chat workspace."""
from __future__ import annotations

import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .figure_types import figure_type_catalog, READY_FIGURE_TYPE_IDS
from .intent import SimpleIntentInterpreter, _COLOR_WORDS
from .parameters import ParameterCatalog, ParameterEdit
from .usage import llm_attempt
from .planner import DeepSeekPlanner, public_dialogue_text, public_workspace_context


class CreationPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    figure_type: str
    chrom: str
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    resolution: int | None = Field(None, gt=0)
    balance: bool | None = None
    formats: list[Literal["png", "pdf", "svg"]] = Field(default_factory=list)
    edits: str = ""


_INTERVAL = re.compile(
    r"(chr[\w.]+)\s*(?:[:：]|from|上?从)\s*([\d,]+(?:\.\d+)?)\s*([km]?)(?:bp|b)?\s*"
    r"(?:[-–—到至]|to)\s*([\d,]+(?:\.\d+)?)\s*([km]?)(?:bp|b)?", re.I)
_BIN = re.compile(r"([\d,]+(?:\.\d+)?)\s*([km]?)bp?(?![a-z])(?!\s*(?:window|窗口))", re.I)


def creation_request(message):
    """An interval plus plotting intent, not a question about a data file."""
    return bool(_INTERVAL.search(message) and re.search(
        r"绘制|画|生成|展示|对比|比较|热图|出图|可视化|导出|"
        r"\b(plot|draw|make|build|show|create|render|generate|visuali[sz]e|compare|heatmap|export)\b",
        message, re.I))


def infer_type(message, fallback):
    text = message.casefold()
    multi = bool(re.search(r"compare|comparing|comparison|comparative|two samples|both samples|"
                           r"side.by.side|multi.sample|比较|对比|多样本|双样本|两个样本", text))
    if re.search(r"compartment|\be1\b|区室|a/b", text):
        return "compartment_multi" if multi else "compartment"
    if re.search(r"\btads?\b|insulation|绝缘|边界|tad", text):
        return "tad_multi" if multi else "tad_insulation"
    if "loop" in text or "染色质环" in text:
        if re.search("integrat|triang|整合|三角", text):
            return "loop_integrated_multi" if multi else "loop_integrated"
        return "loop_multi" if multi else "loop_heatmap"
    if re.search("multi.omics|bigwig|atac|gene track|signal track|多组学|信号轨道|基因轨道|gtf|h3k", text):
        return "tracks_integrated" if re.search("hi.c|hic|multi.omics|多组学", text) else "tracks_mixed"
    if "triang" in text or "三角" in text:
        return "hic_triangle_multi" if multi else "hic_triangle"
    if re.search("square|方形|矩形|方阵", text):
        return "hic_multi" if multi else "hic_square"
    return fallback


async def plan_creation(message, scan, build, language, planner, fallback):
    workspace = public_workspace_context({
        "reference_build": build,
        "files": [dict(name=f.name, role=f.role, type=f.type, sample=f.sample,
                       selected=True, resolutions=f.resolutions) for f in scan.files],
    })
    workspace["language"] = language
    ai = getattr(planner, "ai_planner", None)
    match = _INTERVAL.search(message)
    chrom, left, unit, right, end_unit = match.groups()
    scale = SimpleIntentInterpreter._scaled_number
    start = scale(left, unit or end_unit)
    end = scale(right, end_unit)
    if end <= start:
        raise ValueError("End must exceed start." if language == "en" else "区域终点必须大于起点。")
    remainder = message[:match.start()] + " " + message[match.end():]
    bins = _BIN.search(remainder)
    resolution = scale(*bins.groups()) if bins else SimpleIntentInterpreter._parse_resolution(remainder)
    formats = list(dict.fromkeys(re.findall(r"png|pdf|svg", message.lower())))
    kind = infer_type(message, fallback)
    edits = ""
    balance = None
    route = "rules:creation"
    if isinstance(ai, DeepSeekPlanner):
        catalog = {i["id"]: i["description"] for i in figure_type_catalog("en")
                   if i["id"] in READY_FIGURE_TYPE_IDS}
        system = (
            "Plan a new plot using the selected files. Return JSON matching "
            + json.dumps(CreationPlan.model_json_schema()) +
            ". Choose a registered figure type from " + json.dumps(catalog) +
            ". Use bp. If ambiguous return a single clarify field in the user's language. "
            "Copy additional style, track ordering, scaling, window and layout instructions into edits. "
            "Exclude coordinates, resolution, balance, total page width, DPI and export formats from edits."
        )
        try:
            with llm_attempt(ai) as call:
                response = await ai.client.chat.completions.create(
                    model=ai.model, response_format={"type": "json_object"},
                    messages=[{"role": "system", "content": system},
                              {"role": "user", "content": json.dumps(
                                  {"request": public_dialogue_text(message), "workspace": workspace})}])
                call["response"] = response
            data = json.loads(response.choices[0].message.content)
            if isinstance(data, dict) and data.get("clarify"):
                return None, str(data["clarify"]), workspace
            plan = CreationPlan.model_validate(data)
        except Exception as exc:
            # Never return provider exceptions or credentials in a chat response.
            raise ValueError("Unable to plan this plot. Check the model configuration or retry."
                             if language == "en" else "未能生成绘图计划，请检查模型配置或重试。") from exc
        kind, edits, balance = plan.figure_type, plan.edits, plan.balance
        resolution = resolution or plan.resolution
        formats = formats or plan.formats
        route = f"deepseek:{ai.model}:creation"
    else:
        if re.search(r"unbalanced|balance\s*(?:=|:)\s*false|不平衡|不做平衡", remainder, re.I):
            balance = False
        elif re.search(r"\bbalanced\b|balance\s*(?:=|:)\s*true|开启平衡", remainder, re.I):
            balance = True
        if re.search(r"窗口|window|above|below|字号", remainder, re.I):
            edits = remainder
    if kind not in READY_FIGURE_TYPE_IDS:
        raise ValueError("Specify the figure type." if language == "en" else "请说明希望绘制的图形类型。")
    return CreationPlan(figure_type=kind, chrom=chrom, start=start, end=end,
                        resolution=resolution, formats=formats, balance=balance, edits=edits), route, workspace


def layout_operations(message, spec, *, local):
    """Combine explicit dimensions, track order and shared scales in one edit."""
    operations = []
    catalog = ParameterCatalog(spec)
    width = re.search(r"(\d+(?:\.\d+)?)\s*(mm|cm|毫米|厘米)", message, re.I)
    if width:
        total = float(width[1]) / (10 if width[2].lower() in ("mm", "毫米") else 1)
        # Size the core plot inside the requested page. Leave space for the
        # numeric axis and the colorbar before locking the export canvas.
        left = max(1.5, spec["layout"].get("left_margin_cm", 0))
        right = max(2.5, spec["layout"].get("right_margin_cm", 0))
        for field, value in (("left_margin_cm", left), ("right_margin_cm", right),
                             ("width_cm", total - left - right)):
            operations.append(catalog.compile(ParameterEdit(
                target_kind="layout", parameter=field, value=value))[0])
        operations.append(catalog.compile(ParameterEdit(
            target_kind="export", parameter="preserve_canvas", value=True))[0])
    dpi = re.search(r"(\d+)\s*dpi\b", message, re.I)
    if dpi:
        operations.append(catalog.compile(ParameterEdit(
            target_kind="export", parameter="dpi", value=int(dpi[1])))[0])

    if not local:
        return operations
    rules = SimpleIntentInterpreter()
    # Bind a color only when its clause identifies a unique track.
    for clause in re.split(r"[,，;；。]|\band\b|以及|并将", _INTERVAL.sub("", message), flags=re.I):
        colors = {value for word, value in _COLOR_WORDS.items()
                  if re.search(r"\b" + word + r"\b" if word.isascii() else word, clause, re.I)}
        if not colors:
            continue
        tracks = rules._mentioned_track_layers(clause, spec)
        if len(tracks) != 1 or len(colors) != 1:
            raise ValueError("请为每条轨道分别指定颜色。 Specify one color per track.")
        operations.append(catalog.compile(ParameterEdit(
            target_kind="layer", target_id=tracks[0]["id"], parameter="style.color", value=colors.pop()))[0])
    axis_text = next((part for part in re.split(r"[;；。]", _INTERVAL.sub("", message))
                      if re.search(r"y[- ]?(?:axis|轴)|纵轴", part, re.I)), "")
    axis_text = re.sub(r"\d+(?:\.\d+)?\s*(?:[km]?bp?|mm|cm|dpi|毫米|厘米)", "", axis_text, flags=re.I)
    axis = rules._parse_shared_y_axis(re.sub("same assay", "by assay", axis_text, flags=re.I), spec)
    order = re.search(r"(?:in (?:the )?(?:following |this )?order|track order|顺序(?:为)?|依次)\s*[:：]?\s*([^;；。]+)", message, re.I)
    reorder = rules._parse_track_order("按顺序排列 " + order[1], spec) if order else None
    for intent in (axis, reorder):
        if intent:
            if intent.action != "patch":
                raise ValueError(intent.reply)
            operations.extend(intent.patch["operations"])
    return operations
