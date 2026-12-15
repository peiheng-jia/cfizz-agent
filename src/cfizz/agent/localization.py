"""Display translations derived from typed edits, without changing stored data."""

from copy import deepcopy
from dataclasses import replace
import json
import re


def has_chinese(text):
    return bool(re.search(r"[\u3400-\u9fff]", str(text)))


def describe_operations(patch):
    """Describe validated operations in English, retaining target IDs and values."""
    descriptions = []
    for op in (patch or {}).get("operations", []):
        if op.get("op") == "update":
            target = op.get("target_id") or op.get("target_kind", "figure")
            value = json.dumps(op.get("value"), ensure_ascii=False)
            descriptions.append(f"{target}.{op.get('field')} = {value}")
        elif op.get("op") == "reorder_layers":
            descriptions.append("Track order: " + ", ".join(op.get("layer_ids", [])))
        else:
            descriptions.append(str(op.get("op", "edit")).replace("_", " ").capitalize())
    return "; ".join(descriptions)


_RULE_MESSAGES = {
    "当前图没有绑定 insulation 文件，无法确认 TAD 窗口。": "No insulation file is bound to this figure, so the TAD window cannot be verified.",
    "当前 insulation 文件没有可共同使用的窗口列；请检查各文件的 insulation score 和 is_boundary 列。": "The insulation files have no common window. Check the insulation score and is_boundary columns in each file.",
    "当前未绑定可用的 insulation 文件，或所选文件没有共同的 insulation score 和 is_boundary 窗口列。": "No usable insulation file is bound, or the selected files have no common insulation score and is_boundary window columns.",
    "该参数会改变科学计算结果，请确认后再提交。": "This parameter changes the scientific computation. Confirm before submitting it.",
    "找不到静态资源。": "Static resource not found.",
    "找不到渲染任务。": "Render job not found.",
    "请告诉我希望怎样修改当前图。": "Describe the change you want to make to the current figure.",
    "当前图没有可应用的 Loop 预设参数。": "Choose a Loop figure before applying the Loop preset.",
    "当前图没有可应用的出版版式参数。": "This figure does not expose publication layout settings.",
    "共享 y 轴至少需要两条数值轨道。": "A shared y-axis requires at least two numeric tracks.",
    "当前没有至少两条可调整顺序的轨道。": "Reordering requires at least two tracks.",
    "这些轨道分布在不同面板，无法直接合并排序；请指定要调整的面板。": "These tracks belong to different panels. Select the panel to reorder.",
    "源轨道和目标轨道相同，请指定另一条轨道。": "The source and destination tracks are the same. Choose a different track.",
    "当前图中没有可见 Hi-C 图层，无法调整 Loop 圈大小。": "There is no visible Hi-C layer on which to change Loop markers.",
    "请说明要统一哪个面板中的 y 轴，或说出轨道名称。": "Name the panel or tracks whose y-axes should be shared.",
    "请说明希望把图内字体调大、调小，或者指定字号，例如“图中文字调到 7 pt”。": "Specify a font size, such as 7 pt, or say whether to increase or decrease it.",
    "我识别到了颜色修改，但不确定要修改哪条轨道。请说出右侧显示的轨道名称。": "Name the track whose color you want to change.",
    "我看出你想解决标签重叠。请说明是基因、增强子，还是右侧轨道名称发生重叠。": "Specify which labels overlap: genes, enhancers, or track names.",
    "请说明要拉高哪个面板或轨道，例如“把信号轨道拉高一点”。": "Name the panel or track whose height should increase.",
    "已经是最早版本，无法继续撤销。": "This is the earliest version; there is nothing to undo.",
    "没有可以重做的版本。": "There is no version to redo.",
}


def english_message(message):
    """Translate known system messages; retain unknown text for diagnostics."""
    if message in _RULE_MESSAGES:
        return _RULE_MESSAGES[message]
    if "本地规则无法可靠" in message:
        return "Specify the panel or track and the parameter to change, or select a configured AI provider to interpret this request."
    if "已从 CFIZZ Agent" in message:
        return "This figure type is unavailable in CFIZZ Agent. Use the CFIZZ CLI or Python API for saddle, pileup, APA and differential computation."
    if "当前可选：" in message:
        choices = message.split("当前可选：", 1)[1].rstrip("。")
        return f"Specify the source and destination tracks. Available tracks: {choices}."
    for pattern, template in (
        (r"请求的 (.+?) bp 分辨率并非所有 Hi-C 样本共有。 可用的共同分辨率：(.+?)；可改用最近的 (.+?) bp。", "The requested {0} bp resolution is not shared by all Hi-C samples. Common resolutions: {1}. The nearest supported resolution is {2} bp."),
        (r"当前选中的 Hi-C 样本没有共同分辨率，无法进行同尺度绘图。 各样本可用分辨率：(.+?)。请减少样本，或准备包含相同分辨率的文件。", "The selected Hi-C samples have no common resolution. Available resolutions by sample: {0}. Select fewer samples or provide files with a shared resolution."),
        (r"无法从所有 Hi-C 样本读取可用分辨率，暂时不能安全确定共同分辨率。 请检查 Hi-C 文件；当前读取结果：(.+?)。", "Available resolutions could not be read from every Hi-C sample. Check the Hi-C files before choosing a common resolution. Read results: {0}."),
        (r"当前 insulation 文件没有共同的 (.+?) 窗口列；可选窗口：(.+?)。如需其他窗口，请先重新计算并导入包含对应列的 insulation 文件。", "The insulation files have no common {0} window. Available windows: {1}. Recompute and import insulation files containing the required columns to use another window."),
        (r"当前 TAD 窗口为 (.+?)；所选 insulation 文件可用窗口：(.+?)。只能切换到文件中已有的窗口；其他窗口需要先重新计算 insulation。", "Current TAD window: {0}. Available windows: {1}. Only windows present in the files can be selected; recompute insulation to use another window."),
        (r"参数 (.+?) 只能是 (.+?)。", "Parameter {0} must be one of {1}."),
        (r"参数 (.+?) 必须是有效的短文本。", "Parameter {0} must be valid short text."),
        (r"参数 (.+?) 不能小于 (.+?)。", "Parameter {0} must be at least {1}."),
        (r"参数 (.+?) 不能大于 (.+?)。", "Parameter {0} must be at most {1}."),
        (r"参数 (.+?) 必须是整数。", "Parameter {0} must be an integer."),
        (r"参数 (.+?) 必须是数字。", "Parameter {0} must be a finite number."),
        (r"参数 (.+?) 必须是布尔值。", "Parameter {0} must be true or false."),
        (r"参数 (.+?) 的增减量必须是正数。", "The increment for {0} must be positive."),
        (r"参数 (.+?) 不支持 toggle。", "Parameter {0} cannot be toggled."),
        (r"参数 (.+?) 不支持相对增减。", "Parameter {0} does not support relative changes."),
        (r"参数 (.+?) 必须是不重复的 SVG、PNG、PDF 格式列表。", "Parameter {0} must be a nonempty list of unique svg, png or pdf formats."),
        (r"找不到版本 (.+?)。", "Version {0} was not found."),
        (r"“(.+?)”里只有 (\d+) 条数值轨道，找不到 (\d+) 条。", "Panel {0} has {1} numeric tracks; {2} were requested."),
        (r"请说明希望把“(.+?)”标签字体调大、调小，或指定字号。", "Specify a font size for {0}, or say whether to increase or decrease it."),
    ):
        match = re.fullmatch(pattern, message)
        if match:
            return template.format(*match.groups())
    match = re.fullmatch(r"参数 (.+?) 必须在 \[(.+?), (.+?)\] 范围内。", message)
    if match:
        return f"Parameter {match[1]} must be between {match[2]} and {match[3]}."
    from .diagnostics import translate_diagnostic
    return translate_diagnostic(message)


def localize_intent(result, language):
    if language != "en":
        return result
    reply = result.reply
    patch = deepcopy(result.patch)
    if patch:
        from .figure_types import figure_type_catalog
        labels = {item["label_i18n"]["zh-CN"]: item["label"] for item in figure_type_catalog("en")}
        for operation in patch.get("operations", []):
            if operation.get("target_kind") == "figure" and operation.get("field") == "title" and isinstance(operation.get("value"), str):
                operation["value"] = labels.get(operation["value"], operation["value"])
    if has_chinese(reply):
        if result.action == "patch" and patch and patch.get("operations"):
            reply = "Planned changes: " + describe_operations(patch) + "."
            if result.requires_confirmation:
                reply += " Confirm this scientific parameter change before applying it."
        elif result.action == "workflow" and patch:
            reply = "Preparing the " + str(patch.get("workflow_request", {}).get("figure_type", "selected")) + " workflow using the currently selected files."
        else:
            reply = {"undo": "Restoring the previous figure version.", "redo": "Restoring the next figure version.", "render": "Rendering the current figure settings."}.get(result.action, english_message(reply))
    if patch and patch.get("operations") and has_chinese(patch.get("summary", "")):
        patch["summary"] = describe_operations(patch)
    return replace(result, reply=reply, patch=patch)


def revision_summary(revision, language):
    if language != "en":
        return revision.summary
    operations = (revision.patch or {}).get("operations", [])
    if not operations and not has_chinese(revision.summary):
        return revision.summary
    from .figure_types import figure_type_catalog
    label = next((item["label"] for item in figure_type_catalog("en") if item["id"] == revision.spec.get("figure_type")), "figure")
    if operations:
        if any(op.get("target_kind") == "figure" and op.get("field") == "figure_type" for op in operations):
            return "Switched to " + label
        fields = list(dict.fromkeys(str(op.get("field") or op.get("op", "figure")).replace("_", " ")
                                    for op in operations))
        return "Updated " + ", ".join(fields[:3]) + (" and more" if len(fields) > 3 else "")
    if revision.parent_version_id is None:
        return "Created " + label
    return "Loaded " + label + " from selected data"
