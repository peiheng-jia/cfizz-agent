import re

import pytest

from cfizz.agent.intent import SimpleIntentInterpreter
from cfizz.agent.planner import RulePlanner
from cfizz.agent.session import FigureSession
from cfizz.agent.parameters import ParameterCatalog, ParameterEdit
from tests.agent.test_intent import load_spec


def test_local_edit_reply_and_persisted_history_have_english_display():
    spec = load_spec()
    planner = RulePlanner(SimpleIntentInterpreter())
    result = planner.interpret("分辨率改成 100k", spec, workspace_context={"language": "en"})
    assert not re.search(r"[\u3400-\u9fff]", result.reply)
    assert "100000" in result.reply
    assert result.requires_confirmation
    session = FigureSession("localized", spec)
    session.apply_patch(result.patch)
    restored = FigureSession.from_dict(session.to_dict())
    assert all(not re.search(r"[\u3400-\u9fff]", item["summary_i18n"]["en"]) for item in restored.history())


def test_shared_color_scale_is_editable():
    catalog = ParameterCatalog(load_spec())
    entry = next(item for item in catalog.model_catalog() if item["parameter"] == "shared_color_scale")
    assert not entry["read_only"]
    operations = catalog.compile(ParameterEdit(target_kind="analysis", parameter="shared_color_scale", value=False))
    assert operations[0]["value"] is False


def test_unknown_local_request_in_english_explains_how_to_proceed():
    planner = RulePlanner(SimpleIntentInterpreter())
    result = planner.interpret("make something interesting", load_spec(), workspace_context={"language": "en"})
    assert result.action == "clarify"
    assert "panel or track" in result.reply


@pytest.mark.parametrize("message, expected", [
    ("请求的 30,000 bp 分辨率并非所有 Hi-C 样本共有。 可用的共同分辨率：10,000 bp、50,000 bp；可改用最近的 50,000 bp。", "50,000 bp"),
    ("当前选中的 Hi-C 样本没有共同分辨率，无法进行同尺度绘图。 各样本可用分辨率：sample.cool：10,000 bp。请减少样本，或准备包含相同分辨率的文件。", "sample.cool"),

    ("参数 color 只能是 ['red', 'blue']。", "['red', 'blue']"),
    ("参数 label 必须是有效的短文本。", "valid short text"),
    ("当前 insulation 文件没有共同的 100 kb 窗口列；可选窗口：200 kb。如需其他窗口，请先重新计算并导入包含对应列的 insulation 文件。", "200 kb"),
    ("当前 TAD 窗口为 100 kb；所选 insulation 文件可用窗口：100 kb、200 kb。只能切换到文件中已有的窗口；其他窗口需要先重新计算 insulation。", "recompute insulation"),
])
def test_english_diagnostics_preserve_values_and_recovery(message, expected):
    from cfizz.agent.localization import english_message, has_chinese
    translated = english_message(message)
    assert not has_chinese(translated)
    assert expected in translated


def test_nested_diagnostics_translate_without_changing_source_identity():
    from cfizz.agent.diagnostics import localize_diagnostics
    translated = localize_diagnostics({
        "detail": {"issues": [{"message": "终点必须大于起点。", "path": "$.viewport.end"}]},
        "path": "/data/中文样本.cool",
        "label": "中文样本",
    })
    assert translated["detail"]["issues"][0]["message"] == "The end must be greater than the start."
    assert translated["path"] == "/data/中文样本.cool"
    assert translated["label"] == "中文样本"


def test_nested_patch_failure_retains_field_paths_and_recovery():
    from cfizz.agent.localization import english_message
    message = "修改后的 FigureSpec 无效，未保存任何修改：$.viewport.end: 终点必须大于起点。; $.analysis.resolution: 分辨率必须是正整数或 auto。"
    translated = english_message(message)
    assert not re.search(r"[\u3400-\u9fff]", translated)
    assert "$.viewport.end" in translated
    assert "positive integer or auto" in translated
    assert "no changes were saved" in translated


def test_pairing_and_legacy_switch_summary():
    from types import SimpleNamespace
    from cfizz.agent.localization import english_message, revision_summary

    message = english_message("该工作流需要先确认每个 Hi-C 样本对应的分析结果。建议配对：a.mcool → a.tsv。")
    assert message.endswith("Suggested pairings: a.mcool → a.tsv.")
    revision = SimpleNamespace(summary="figure.figure_type = tracks_integrated", spec={"figure_type": "tracks_integrated"},
                               patch={"operations": [{"target_kind": "figure", "field": "figure_type"},
                                                     {"target_kind": "figure", "field": "title", "value": "整合图"}]})
    assert revision_summary(revision, "en") == "Switched to Integrated Hi-C multi-omics view"
