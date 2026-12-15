import json
from pathlib import Path
import unittest

from cfizz.agent.intent import SimpleIntentInterpreter
from cfizz.agent.patching import FigurePatchEngine


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def load_spec():
    with (PROJECT_ROOT / "docs/examples/figure-spec.integrated-demo.json").open("r", encoding="utf-8") as handle:
        return json.load(handle)


class IntentInterpreterTests(unittest.TestCase):
    def setUp(self):
        self.interpreter = SimpleIntentInterpreter()
        self.spec = load_spec()

    def test_publication_preset_uses_renderer_supported_fields(self):
        result = self.interpreter.interpret("publication-ready", self.spec)
        self.assertEqual(result.action, "patch")
        values = {(op["target_kind"], op["field"]): op["value"] for op in result.patch["operations"]}
        self.assertEqual(values[("layout", "width_cm")], 14.5)
        self.assertEqual(values[("layout", "font_size")], 6)
        self.assertEqual(values[("export", "dpi")], 600)
        self.assertEqual(values[("export", "formats")], ["svg", "pdf"])
        applied = FigurePatchEngine().apply(self.spec, result.patch)
        self.assertEqual(applied.spec["layout"]["width_cm"], 14.5)
        self.assertEqual(applied.spec["export"]["formats"], ["svg", "pdf"])
        square = dict(self.spec, figure_type="hic_square")
        square_result = self.interpreter.interpret("publication-ready", square)
        # Square heatmaps expose layer.plot_size, not an integrated canvas width.
        fields = {(op["target_kind"], op["field"]) for op in square_result.patch["operations"]}
        self.assertEqual(fields, {("layout", "font_size"), ("export", "dpi"), ("export", "formats")})
        self.assertEqual(FigurePatchEngine().apply(square, square_result.patch).spec["export"]["dpi"], 600)

    def test_loop_preset_keeps_marker_size_separate_from_triangle_height(self):
        spec = dict(self.spec, figure_type="loop_integrated_multi")
        result = self.interpreter.interpret("loop preset", spec)
        self.assertEqual(result.action, "patch")
        applied = FigurePatchEngine().apply(spec, result.patch).spec
        self.assertEqual(applied["workflow_options"]["loop_size"], 12)
        self.assertEqual(applied["workflow_options"]["triangle_ratio"], 1.0)

    def test_parses_human_readable_region(self):
        result = self.interpreter.interpret("放大到 chr17:75.9M-76.3M", self.spec)
        self.assertEqual(result.action, "patch")
        values = [item["value"] for item in result.patch["operations"]]
        self.assertEqual(values, ["chr17", 75_900_000, 76_300_000])

    def test_comparison_preset_preserves_scientific_coordinates(self):
        self.spec["figure_type"] = "tracks_integrated"
        result = self.interpreter.interpret("comparison preset", self.spec)
        applied = FigurePatchEngine().apply(self.spec, result.patch).spec
        self.assertEqual(applied["viewport"], self.spec["viewport"])
        self.assertEqual(applied["analysis"]["resolution"], self.spec["analysis"]["resolution"])
        layers = {layer["id"]: layer for panel in applied["panels"] for layer in panel["layers"]}
        self.assertEqual(layers["atac_normal_layer"]["style"]["y_scale_group"], layers["atac_variant_layer"]["style"]["y_scale_group"])
        self.assertNotEqual(layers["atac_normal_layer"]["style"]["y_scale_group"], layers["ctcf_normal_layer"]["style"]["y_scale_group"])

    def test_grouped_axis_uses_assay_and_zero_baseline(self):
        result = self.interpreter.interpret("根据组学信号分类，同类共享y轴最大值，最小值统一为0", self.spec)
        applied = FigurePatchEngine().apply(self.spec, result.patch).spec
        styles = {layer["id"]: layer["style"] for panel in applied["panels"]
                  for layer in panel["layers"] if layer["kind"] == "bigwig"}
        self.assertTrue(all(style["min_value"] == 0 for style in styles.values()))
        self.assertTrue(all(style.get("max_value") is None for style in styles.values()))
        self.assertEqual(styles["atac_normal_layer"]["y_scale_group"], styles["atac_variant_layer"]["y_scale_group"])
        self.assertNotEqual(styles["atac_normal_layer"]["y_scale_group"], styles["ctcf_normal_layer"]["y_scale_group"])

    def test_scientific_change_requires_confirmation(self):
        result = self.interpreter.interpret("分辨率改成 100k", self.spec)
        self.assertTrue(result.requires_confirmation)
        self.assertEqual(result.patch["operations"][0]["value"], 100_000)

    def test_updates_named_track_color(self):
        result = self.interpreter.interpret("把 ATAC normal 改成绿色", self.spec)
        operation = result.patch["operations"][0]
        self.assertEqual(operation["target_id"], "atac_normal_layer")
        self.assertEqual(operation["value"], "#009E73")

    def test_ambiguous_track_requests_clarification(self):
        result = self.interpreter.interpret("把 ATAC 改成蓝色", self.spec)
        self.assertEqual(result.action, "clarify")

    def test_explicit_track_sequence_is_compiled_as_one_atomic_order(self):
        spec = load_spec()
        layers = next(panel for panel in spec["panels"] if panel["id"] == "signal_panel")["layers"]
        names = {
            "atac_normal_layer": "H1_hESC ATAC",
            "atac_variant_layer": "HFFc6 ATAC",
            "ctcf_normal_layer": "H1_hESC CTCF",
            "ctcf_variant_layer": "HFFc6 CTCF",
        }
        for layer in layers:
            if layer["id"] in names:
                layer["label"] = names[layer["id"]]

        result = self.interpreter.interpret(
            "按顺序排列 H1_hESC ATAC、HFFc6 ATAC、H1_hESC CTCF、HFFc6 CTCF",
            spec,
        )
        self.assertEqual(result.action, "patch")
        operation = result.patch["operations"][0]
        self.assertEqual(operation["op"], "reorder_layers")
        self.assertEqual(operation["layer_ids"], list(names))

    def test_assay_and_sample_grouping_is_inferred_from_track_labels(self):
        spec = load_spec()
        layers = next(panel for panel in spec["panels"] if panel["id"] == "signal_panel")["layers"]
        names = {
            "atac_normal_layer": "H1_hESC ATAC",
            "atac_variant_layer": "HFFc6 ATAC",
            "ctcf_normal_layer": "H1_hESC CTCF",
            "ctcf_variant_layer": "HFFc6 CTCF",
            "h3k27ac_normal_layer": "H1_hESC H3K27ac",
            "h3k27ac_variant_layer": "HFFc6 H3K27ac",
            "rna_normal_layer": "H1_hESC RNA",
            "rna_variant_layer": "HFFc6 RNA",
        }
        for layer in layers:
            if layer["id"] in names:
                layer["label"] = names[layer["id"]]

        result = self.interpreter.interpret(
            "不同组学 tracks 放在一起，两个 CTCF 一起、两个 ATAC 一起；按 H1_hESC 在上、HFFc6 在下排列，并按组学技术设置不同颜色",
            spec,
        )
        operation = result.patch["operations"][0]
        self.assertEqual(operation["op"], "reorder_layers")
        self.assertEqual(operation["layer_ids"][:4], [
            "atac_normal_layer", "atac_variant_layer", "ctcf_normal_layer", "ctcf_variant_layer",
        ])
        colors = {
            item["target_id"]: item["value"]
            for item in result.patch["operations"]
            if item.get("field") == "style.color"
        }
        self.assertEqual(colors["atac_normal_layer"], colors["atac_variant_layer"])
        self.assertEqual(colors["ctcf_normal_layer"], colors["ctcf_variant_layer"])
        self.assertNotEqual(colors["atac_normal_layer"], colors["ctcf_normal_layer"])

    def test_assay_color_request_uses_one_color_per_assay_across_samples(self):
        spec = load_spec()
        layers = next(panel for panel in spec["panels"] if panel["id"] == "signal_panel")["layers"]
        for layer in layers:
            if layer["kind"] == "bigwig":
                prefix = "H1_hESC" if "normal" in layer["id"] else "HFFc6"
                assay = layer["id"].replace("_normal_layer", "").replace("_variant_layer", "")
                layer["label"] = f"{prefix} {assay}"

        result = self.interpreter.interpret("按组学技术给 tracks 设置不同的颜色", spec)
        operations = result.patch["operations"]
        color_by_layer = {item["target_id"]: item["value"] for item in operations}
        self.assertEqual(color_by_layer["atac_normal_layer"], "#0072B2")
        self.assertEqual(color_by_layer["atac_variant_layer"], "#0072B2")
        self.assertEqual(color_by_layer["ctcf_normal_layer"], "#E69F00")
        self.assertEqual(color_by_layer["ctcf_variant_layer"], "#E69F00")

    def test_order_and_assay_colors_are_applied_together(self):
        spec = load_spec()
        layers = next(panel for panel in spec["panels"] if panel["id"] == "signal_panel")["layers"]
        names = {
            "atac_normal_layer": "H1_hESC ATAC",
            "atac_variant_layer": "HFFc6 ATAC",
            "ctcf_normal_layer": "H1_hESC CTCF",
            "ctcf_variant_layer": "HFFc6 CTCF",
        }
        for layer in layers:
            if layer["id"] in names:
                layer["label"] = names[layer["id"]]
        result = self.interpreter.interpret(
            "按顺序排列 H1_hESC ATAC、HFFc6 ATAC、H1_hESC CTCF、HFFc6 CTCF，并按组学技术设置不同颜色",
            spec,
        )
        self.assertEqual(result.patch["operations"][0]["op"], "reorder_layers")
        self.assertEqual(len(result.patch["operations"]), 9)  # order + all eight signal colors

    def test_recognizes_undo(self):
        self.assertEqual(self.interpreter.interpret("撤销", self.spec).action, "undo")

    def test_increases_rendered_figure_font_size(self):
        result = self.interpreter.interpret("把图里的字体调大一点", self.spec)
        operation = result.patch["operations"][0]
        self.assertEqual(operation["target_kind"], "layout")
        self.assertEqual(operation["field"], "font_size")
        self.assertEqual(operation["value"], 6.2)

    def test_sets_explicit_rendered_figure_font_size(self):
        result = self.interpreter.interpret("图中文字调到 8 pt", self.spec)
        self.assertEqual(result.patch["operations"][0]["value"], 8.0)

    def test_compact_font_request_uses_layout_for_retired_workflow(self):
        spec = load_spec()
        spec["figure_type"] = "compartment_diff_scatter"
        result = self.interpreter.interpret("字体换到2pt", spec)
        self.assertEqual(result.action, "patch")
        self.assertEqual(result.patch["operations"][0]["target_kind"], "layout")

    def test_infers_annotation_panel_for_overlapping_labels(self):
        result = self.interpreter.interpret("有的标签重叠了", self.spec)
        self.assertEqual(result.action, "patch")
        operation = result.patch["operations"][0]
        self.assertEqual(operation["target_id"], "annotation_panel")
        self.assertEqual(operation["field"], "height_cm")
        self.assertGreater(operation["value"], 1.2)

    def test_increases_right_margin_for_clipped_rightmost_label(self):
        result = self.interpreter.interpret("最右边的标签截断了，需要处理一下", self.spec)
        self.assertEqual(result.action, "patch")
        operation = result.patch["operations"][0]
        self.assertEqual((operation["target_kind"], operation["field"]), ("layout", "right_margin_cm"))
        self.assertGreater(operation["value"], self.spec["layout"]["right_margin_cm"])

    def test_removed_figure_types_are_not_remapped_to_other_plots(self):
        for message, label in (
            ("用这个文件画 O/E 热图", "O/E 热图"),
            ("画 E1 特征向量轨道", "E1 特征向量轨道"),
            ("生成 insulation score 轨道", "Insulation score 轨道"),
            ("画方形 TAD 边界热图", "方形 Hi-C + TAD 边界"),
            ("figure_type=hic_oe", "O/E 热图"),
            ("figure_type=compartment_eigenvector", "E1 特征向量轨道"),
            ("figure_type=tad_insulation_track", "Insulation score 轨道"),
            ("figure_type=tad_boundary_square", "方形 Hi-C + TAD 边界"),
        ):
            result = self.interpreter.interpret(message, self.spec)
            self.assertEqual(result.action, "clarify")
            self.assertIsNone(result.patch)
            self.assertIn(label, result.reply)

    def test_switches_to_compartment(self):
        result = self.interpreter.interpret("画一个 A/B compartment 图", self.spec)
        self.assertEqual(result.patch["operations"][0]["value"], "compartment")

    def test_switches_to_loop_figures(self):
        heatmap = self.interpreter.interpret("把 loops 标注到 loop 热图上", self.spec)
        apa = self.interpreter.interpret("画一个 loop APA 聚合峰值图", self.spec)
        self.assertEqual(heatmap.patch["operations"][0]["value"], "loop_heatmap")
        self.assertEqual(apa.action, "clarify")

    def test_compartment_palette_request_uses_current_figure_context(self):
        spec = load_spec()
        spec["figure_type"] = "compartment"
        spec["panels"] = [{
            "id": "hic_panel", "kind": "hic_heatmap",
            "layers": [spec["panels"][0]["layers"][0]],
        }]
        automatic = self.interpreter.interpret("把红蓝色换掉", spec)
        self.assertEqual(automatic.action, "patch")
        self.assertEqual(automatic.patch["operations"][0]["value"], "PRGn")

        result = self.interpreter.interpret("那就换成紫绿色", spec)
        self.assertEqual(result.action, "patch")
        values = [operation["value"] for operation in result.patch["operations"]]
        self.assertEqual(values, ["PRGn", "#1B7837", "#762A83"])

    def test_compartment_diff_scatter_can_replace_the_full_palette(self):
        spec = load_spec()
        spec["figure_type"] = "compartment_diff_scatter"
        spec["workflow_options"] = {}

        for message in ("颜色都换一下吧，现在这个色系不好看", "你推荐一套吧"):
            result = self.interpreter.interpret(message, spec)
            self.assertEqual(result.action, "patch")
            operations = result.patch["operations"]
            self.assertEqual(
                [operation["field"] for operation in operations],
                [
                    "workflow_options.stable_a_color",
                    "workflow_options.stable_b_color",
                    "workflow_options.a_to_b_color",
                    "workflow_options.b_to_a_color",
                    "workflow_options.control_density_color",
                    "workflow_options.treatment_density_color",
                ],
            )
            self.assertEqual(
                [operation["value"] for operation in operations],
                ["#0072B2", "#009E73", "#E69F00", "#D55E00", "#56B4E9", "#CC79A7"],
            )


if __name__ == "__main__":
    unittest.main()
