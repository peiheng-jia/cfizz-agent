import asyncio
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import quote

import httpx

import cfizz.agent.web as agent_web
from cfizz.agent.adapter import CfizzRenderAdapter
from cfizz.agent.intent import IntentResult
from cfizz.agent.jobs import RenderJob, RenderJobManager, RenderOutcome
from cfizz.agent.web import create_app


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def load_spec():
    with (PROJECT_ROOT / "docs/examples/figure-spec.integrated-demo.json").open("r", encoding="utf-8") as handle:
        return json.load(handle)


class WebApiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {"OPENAI_API_KEY": "", "DEEPSEEK_API_KEY": ""})
        self.environment.start()
        self.runtime = tempfile.TemporaryDirectory()
        self.app = create_app(str(PROJECT_ROOT), self.runtime.name)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://test",
        )

    async def asyncTearDown(self):
        await self.client.aclose()
        self.app.state.workspace.jobs.shutdown()
        self.runtime.cleanup()
        self.environment.stop()

    async def test_loop_track_notice_for_visible_tracks_and_english_history(self):
        spec = load_spec()
        for panel in spec["panels"]:
            for layer in panel["layers"]:
                layer["visible"] = layer["kind"] in {"genes", "hic"}
                if layer["kind"] == "genes":
                    layer["label"] = "Genes"
        for figure_type in ("hic_square", "compartment", "loop_heatmap", "loop_multi", "loop_integrated", "loop_integrated_multi"):
            spec["figure_type"] = figure_type
            response = await self.client.post("/api/sessions", json={"session_id": figure_type, "spec": spec})
            self.assertEqual(response.status_code, 200, response.text)
            metadata = response.json()["spec"]["metadata"]
            self.assertEqual(metadata["unrendered_track_count"], 1)
            self.assertEqual(metadata["unrendered_track_labels"], ["Genes"])
            restored = await self.client.get("/api/sessions/" + figure_type, headers={"Accept-Language": "en"})
            self.assertIn("omits Genes", restored.json()["spec"]["metadata"]["track_renderer_note"])
        for figure_type in ("tracks_integrated", "tad_multi", "tad_insulation"):
            spec["figure_type"] = figure_type
            self.assertFalse(agent_web._unrendered_track_notice(spec))

    async def test_history_navigation_invalidates_pending_and_rejects_stale_manifest(self):
        service = self.app.state.workspace
        session = service.create("branches", load_spec())
        session.replace_spec(load_spec())
        service.save(session)
        with patch.object(service, "submit_render") as submit:
            submit.return_value.to_dict.return_value = {}
            for route in ("undo", "redo", "restore/v0001"):
                service.pending_actions["branches"] = {"kind": "workflow_choice"}
                result = await self.client.post("/api/sessions/branches/" + route)
                self.assertEqual(result.status_code, 200)
                self.assertNotIn("branches", service.pending_actions)
                self.assertEqual(result.json()["spec_hash"], agent_web.spec_digest(session.current_spec))
        output = service.artifact_root / "branches" / session.current.version_id
        output.mkdir(parents=True)
        (output / "render_manifest.json").write_text(json.dumps(dict(spec_hash="stale")))
        (output / "preview.png").write_bytes(b"old")
        self.assertTrue(service.render_evidence(session)["manifest_mismatch"])
        self.assertFalse(service.render_evidence(session)["png_exists"])

    async def test_tad_mismatched_render_cannot_replace_current_files(self):
        service = self.app.state.workspace
        spec = load_spec()
        spec["figure_type"] = "tad_insulation"
        session = service.create("tad_guard", spec)
        output = service.artifact_root / session.session_id / session.current.version_id
        output.mkdir(parents=True)
        image = output / "existing.png"
        image.write_bytes(b"previous")
        result = {"success": True, "entrypoint": "cfizz.api.quick_plot_integrated"}
        (output / "render_manifest.json").write_text(json.dumps(result))
        evidence = service.render_evidence(session)
        self.assertTrue(evidence["manifest_mismatch"])
        self.assertFalse(evidence["png_exists"])
        with patch("cfizz.agent.web.subprocess.Popen") as process:
            def fake_worker(command, **kwargs):
                Path(command[-2]).write_text(json.dumps(result))
                process.return_value.poll.return_value = 0
                return process.return_value
            process.side_effect = fake_worker
            outcome = service._render(session.session_id, session.current.version_id, spec)
        self.assertFalse(outcome.success)
        self.assertIn("mismatch", outcome.error)
        self.assertEqual(image.read_bytes(), b"previous")

    async def test_archived_region_history_uses_saved_files_without_rerender(self):
        service = self.app.state.workspace
        session = service.create("old_region", load_spec())
        session.replace_spec(load_spec())
        service.save(session)
        saved = service.session_root / "old_region.json"
        history = json.loads(saved.read_text())
        history["revisions"][0]["spec"]["figure_type"] = "loop_diff_region"
        saved.write_text(json.dumps(history))
        service.sessions.pop(session.session_id)
        output = service.artifact_root / "old_region" / "v0001"
        output.mkdir(parents=True)
        (output / "saved.png").write_bytes(b"previous")
        with patch.object(service.jobs, "submit") as submit:
            restored = await self.client.post("/api/sessions/old_region/undo")
            self.assertEqual(restored.status_code, 200, restored.text)
            self.assertIsNone(restored.json()["job"])
            self.assertEqual(restored.json()["archived_artifact_urls"], ["/artifacts/old_region/v0001/saved.png"])
            denied = await self.client.post("/api/sessions/old_region/render")
            self.assertEqual(denied.status_code, 410)
            submit.assert_not_called()

    async def test_chat_rejects_archived_diff_workflows_without_rendering(self):
        await self.client.post("/api/sessions/blank", json={"session_id": "events"})
        for name in ("Loop", "TAD", "Compartment"):
            response = await self.client.post("/api/sessions/events/chat", json={
                "message": f"画差异{name}区域图", "render": False,
                "dataset_selection": {"dataset_path": self.runtime.name, "selected_paths": ["a.mcool", "b.mcool"]},
            })
            self.assertEqual(response.status_code, 200, response.text)
            result = response.json()
            self.assertEqual(result["intent"]["planner"], "chat:archived-region", result["intent"])
            self.assertIn("差异区域图暂未开放", result["intent"]["reply"])
            self.assertEqual(result["version_id"], "v0001")
            self.assertIsNone(result["job"])

        for endpoint in ("differential-regions", "compartment-regions"):
            response = await self.client.post("/api/" + endpoint, json={})
            self.assertEqual(response.status_code, 410)

    async def test_health_and_workspace_page(self):
        health = (await self.client.get("/api/health")).json()
        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["api_revision"], 20)
        self.assertEqual(health["version"], "0.3.1")
        planner = (await self.client.get("/api/planner")).json()
        self.assertIn(planner["mode"], {"rules", "ai-assisted"})
        catalog = (await self.client.get("/api/planners")).json()
        self.assertEqual([item["id"] for item in catalog["providers"]], ["local", "openai", "deepseek"])
        self.assertTrue(catalog["providers"][0]["available"])
        figure_types = (await self.client.get("/api/figure-types")).json()["figure_types"]
        self.assertEqual(len([item for item in figure_types if item["ready"]]), 14)
        self.assertFalse(any(item["id"].endswith("_diff_region") for item in figure_types))
        english_types = (await self.client.get("/api/figure-types?language=en")).json()["figure_types"]
        self.assertEqual(len(english_types), len(figure_types))
        self.assertEqual(next(item for item in english_types if item["id"] == "hic_triangle")["label"], "Triangular Hi-C heatmap")
        self.assertNotIn("三角", next(item for item in english_types if item["id"] == "hic_triangle")["description"])
        self.assertNotIn("distance_decay", [item["id"] for item in figure_types])
        self.assertIn("compartment", [item["id"] for item in figure_types if item["ready"]])
        self.assertTrue(
            {"hic_oe", "compartment_eigenvector", "tad_insulation_track", "tad_boundary_square"}
            .isdisjoint({item["id"] for item in figure_types})
        )
        self.assertEqual(
            {item["category"] for item in figure_types},
            {"basic_hic", "comparison", "compartment", "tad", "loop", "tracks"},
        )
        response = await self.client.get("/")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("CFIZZ Agent", response.text)
        self.assertIn('id="apiKey"', response.text)
        self.assertIn('id="chatTab"', response.text)
        self.assertIn('id="historyPanel"', response.text)
        self.assertIn('id="contextPane"', response.text)
        self.assertIn('id="confirmPairing"', response.text)
        self.assertNotIn('id="regionPicker"', response.text)
        self.assertIn('id="openContextFileDialog"', response.text)
        self.assertIn('id="contextFileDialog"', response.text)
        self.assertIn('id="contextPickerSearch"', response.text)
        self.assertIn('id="contextPickerList"', response.text)
        self.assertIn('id="applyContextFileSelection"', response.text)
        self.assertIn("先选择要参与分析的数据", response.text)
        self.assertIn('id="contextFigureTree"', response.text)
        self.assertIn('id="renderOverlay"', response.text)
        self.assertIn('id="renderProgressBar"', response.text)
        self.assertIn('id="renderEta"', response.text)
        self.assertIn('id="cancelRender"', response.text)
        self.assertIn('id="languageSelect"', response.text)
        self.assertIn('<details id="datasetSourceShelf"', response.text)
        self.assertIn('id="datasetSourceList"', response.text)
        self.assertIn('id="datasetSourceCount"', response.text)
        self.assertIn('id="datasetAuthorizationBanner"', response.text)

        self.assertIn('id="dismissDatasetAuthorization"', response.text)
        self.assertIn('id="datasetRegionMode"', response.text)
        self.assertIn('id="datasetRegionStatus"', response.text)
        self.assertIn('id="referenceBuildStatus"', response.text)
        self.assertIn('data-reference-build="hg38"', response.text)
        self.assertIn('id="dataDialog"', response.text)
        self.assertIn('id="dataImportButton"', response.text)
        self.assertIn('form="dataForm"', response.text)
        self.assertIn('id="confirmDataDialog"', response.text)
        self.assertIn('id="chooseLocalFiles"', response.text)
        self.assertIn('id="chooseLocalFolder"', response.text)
        self.assertIn('id="localDatasetFiles"', response.text)
        self.assertIn('id="localDatasetFolder"', response.text)
        self.assertIn('webkitdirectory', response.text)
        self.assertIn('id="localUploadProgress"', response.text)
        self.assertIn('class="server-data-import"', response.text)
        self.assertIn('data-i18n="addDataStep"', response.text)
        self.assertIn('data-i18n="regionSettingsStep"', response.text)
        self.assertIn('id="apiDialog"', response.text)
        self.assertIn('id="figureTypeDialog"', response.text)
        self.assertNotIn('id="openDataDialog"', response.text)
        self.assertIn('id="openApiDialog"', response.text)
        self.assertIn('id="openFigureTypeDialog"', response.text)
        self.assertIn('id="figureTypeChoices"', response.text)
        self.assertIn('class="figure-availability-legend"', response.text)
        self.assertIn('class="figure-dialog-body"', response.text)
        self.assertIn('class="figure-settings-section figure-control-dock"', response.text)
        self.assertLess(response.text.index('id="figureTypeSelect"'), response.text.index('id="datasetResults"'))
        self.assertIn('id="figureReadinessHint"', response.text)
        self.assertIn('id="figureReadinessAction"', response.text)
        self.assertIn('id="previewQuality"', response.text)
        self.assertIn('id="figureZoomControl"', response.text)
        self.assertIn('id="figureZoom"', response.text)
        self.assertIn('id="fitFigure"', response.text)
        self.assertIn('id="svgDownload"', response.text)
        self.assertIn('id="pngDownload"', response.text)
        self.assertIn('id="pdfDownload"', response.text)
        self.assertNotIn('data-i18n-placeholder="chatPlaceholder" disabled', response.text)
        self.assertIn('data-i18n="inputDetails"', response.text)
        self.assertIn('欢迎使用 CFIZZ Agent。请先导入数据或载入示例开始绘图', response.text)
        self.assertNotIn('有的标签重叠了', response.text)
        stylesheet = await self.client.get("/assets/app.css")
        self.assertEqual(stylesheet.status_code, 200)
        self.assertIn(".workspace", stylesheet.text)
        self.assertIn("backdrop-filter: none", stylesheet.text)
        self.assertIn("body.dialog-open .canvas", stylesheet.text)
        self.assertIn("content-visibility: hidden", stylesheet.text)
        self.assertIn(".figure-dialog-body", stylesheet.text)
        self.assertIn(".workflow-catalog.configuring > #workflowCatalog", stylesheet.text)
        script = await self.client.get("/assets/app.js")
        self.assertEqual(script.status_code, 200)
        self.assertIn("function includedDatasetSources()", script.text)
        self.assertIn("source_paths:", script.text)
        self.assertIn("async function cancelActiveRender()", script.text)
        self.assertIn("function updateRenderProgress(job)", script.text)
        self.assertIn("function updateFigureReadinessHint", script.text)
        self.assertIn("function projectedDatasetPathsForFigure", script.text)
        self.assertIn("选择后将自动补齐已导入的匹配文件", script.text)
        self.assertIn("function applyFigureZoom()", script.text)
        self.assertIn("function previewDatasetRegion", script.text)
        self.assertIn("function beginDatasetAction", script.text)
        self.assertIn("refresh:Boolean(options.refresh)", script.text)
        self.assertIn("datasetPreviewController", script.text)
        self.assertIn("function openDialog", script.text)
        self.assertIn("document.body.appendChild(dialog)", script.text)
        self.assertIn("function openDataManagementDialog", script.text)
        self.assertIn("function openContextFilePicker", script.text)
        self.assertIn("function applyContextFileSelection", script.text)
        self.assertIn("function contextSelectedDatasetPaths", script.text)
        self.assertIn("function applyContextSelectionToFigure", script.text)
        self.assertIn("function contextPickerCurrentDirectory", script.text)
        self.assertIn("function setContextPickerDirectory", script.text)
        self.assertIn("种可直接生成", script.text)
        self.assertNotIn("当前图不需要", script.text)
        self.assertIn("cancelDatasetRegionPreview();\n  openDialog('dataDialog'", script.text)
        self.assertIn("openContextDataDialog", script.text)
        self.assertIn('id="openContextDataDialog"', response.text)
        self.assertNotIn("if (!options.refresh) closeDialog('dataDialog')", script.text)
        self.assertIn("const managingData = Boolean($('dataDialog')?.open)", script.text)
        self.assertIn("function syncFigureTypeTrigger", script.text)
        self.assertIn("function renderFigureTypeChoices", script.text)
        self.assertIn("function loadReferenceBuilds", script.text)
        self.assertIn("async function importLocalDataset", script.text)
        self.assertIn("function uploadLocalChunk", script.text)
        self.assertIn("LOCAL_UPLOAD_CHUNK_BYTES", script.text)
        self.assertIn("function selectedReferenceAnnotationPath", script.text)
        self.assertIn("function applyReferenceAnnotationChoice", script.text)
        self.assertIn("option.dataset.availability", script.text)
        self.assertIn("figure-choice-state", script.text)
        self.assertIn("function closeWorkflowConfigurator", script.text)
        self.assertNotIn("panel.scrollIntoView({behavior:'smooth'", script.text)
        self.assertIn("preview_only:true", script.text)
        self.assertIn("gene:datasetQuery()", script.text)
        self.assertIn("localStorage.setItem('cfizz-figure-zoom'", script.text)
        self.assertIn("document.createElement('details')", script.text)
        self.assertIn("fileSection.open = true", script.text)
        self.assertIn(".figure-choice-options button.is-ready", stylesheet.text)
        self.assertIn(".figure-choice-options button.is-missing", stylesheet.text)
        self.assertIn(".local-data-import", stylesheet.text)
        self.assertIn(".local-upload-progress", stylesheet.text)
        logo = await self.client.get("/assets/cfizz-brand-mark.png")
        self.assertEqual(logo.status_code, 200)
        self.assertEqual(logo.headers["content-type"], "image/png")
        self.assertGreater(len(logo.content), 1000)

    def test_generic_hic_comparison_uses_two_selected_matrices_and_current_geometry(self):
        session = type("Session", (), {"current_spec": {"figure_type": "hic_square"}})()
        self.assertEqual(
            agent_web._chat_workflow_type("我选了两个 Hi-C，生成对比图吧"),
            "hic_multi",
        )
        request = agent_web._chat_workflow_request(
            "生成样本对比图",
            [],
            session,
            workspace_selection={
                "dataset_path": "/data",
                "source_paths": ["/data"],
                "selected_paths": ["/data/sample_a.mcool", "/data/sample_b.mcool"],
            },
        )
        self.assertIsNotNone(request)
        self.assertEqual(request["figure_type"], "hic_multi")
        self.assertEqual(request["candidate_paths"], ["/data/sample_a.mcool", "/data/sample_b.mcool"])

    async def test_region_only_request_changes_viewport_and_validates_hic(self):
        path = PROJECT_ROOT / "demo" / "data" / "hiPSC_nor_chr17.mcool"
        created = await self.client.post("/api/sessions/from-hic", json={
            "session_id": "validated_region_only",
            "hic_path": str(path),
            "chrom": "chr17",
            "start": 75_400_000,
            "end": 76_340_000,
            "render": False,
        })
        self.assertEqual(created.status_code, 200, created.text)

        invalid = await self.client.post(
            "/api/sessions/validated_region_only/chat",
            json={"message": "我想看 chr2的32M 到34M", "render": False},
        )
        self.assertEqual(invalid.status_code, 200, invalid.text)
        payload = invalid.json()
        self.assertEqual(payload["intent"]["action"], "clarify")
        self.assertIn("不包含 chr2", payload["intent"]["reply"])
        self.assertEqual(payload["version_id"], "v0001")

        # A range that exists in this matrix changes only the viewport. DPI,
        # resolution and file bindings stay exactly as they were.
        valid = await self.client.post(
            "/api/sessions/validated_region_only/chat",
            json={"message": "切到 chr17的75M 到76M", "render": False},
        )
        self.assertEqual(valid.status_code, 200, valid.text)
        result = valid.json()
        self.assertEqual(result["intent"]["planner"], "viewport:data-check")
        self.assertEqual(result["spec"]["viewport"]["start"], 75_000_000)
        self.assertEqual(result["spec"]["viewport"]["end"], 76_000_000)
        self.assertEqual(result["spec"]["export"]["dpi"], created.json()["spec"]["export"]["dpi"])
        self.assertEqual(result["spec"]["analysis"], created.json()["spec"]["analysis"])
        self.assertEqual(result["spec"]["data_sources"], created.json()["spec"]["data_sources"])

    async def test_selected_gtf_can_be_filtered_to_one_gene(self):
        annotation = Path(self.runtime.name) / "gencode.v110.gtf"
        annotation.write_text(
            'chr2\ttest\tgene\t33000001\t33010000\t.\t+\t.\tgene_id "ENSG_LTBP1"; gene_name "LTBP1";\n'
            'chr2\ttest\ttranscript\t33000001\t33010000\t.\t+\t.\tgene_id "ENSG_LTBP1"; gene_name "LTBP1"; transcript_id "T1";\n'
            'chr2\ttest\texon\t33000001\t33000100\t.\t+\t.\tgene_id "ENSG_LTBP1"; gene_name "LTBP1"; transcript_id "T1";\n'
            'chr2\ttest\tgene\t33005000\t33015000\t.\t-\t.\tgene_id "ENSG_OTHER"; gene_name "OTHER";\n',
            encoding="utf-8",
        )
        self.app.state.workspace.inspector.authorize_root(self.runtime.name)
        spec = load_spec()
        spec.update({
            "figure_id": "selected_gtf_single_gene",
            "figure_type": "tracks_mixed",
            "data_sources": [{"id": "selected_genes", "type": "gtf", "path": str(annotation), "label": annotation.name}],
            "viewport": {"chrom": "chr2", "start": 32_000_000, "end": 34_000_000, "coordinate_system": "0-based-half-open"},
            "panels": [{
                "id": "annotation_panel",
                "kind": "signal_tracks",
                "label": "Genes",
                "height_cm": 0.5,
                "layers": [{
                    "id": "genes_layer",
                    "kind": "genes",
                    "source_id": "selected_genes",
                    "label": "All genes",
                    "visible": True,
                    "height_cm": 0.5,
                    "style": {"labels": True, "fontsize": 5},
                }],
            }],
        })
        created = await self.client.post("/api/sessions", json={
            "session_id": "selected_gtf_single_gene",
            "spec": spec,
        })
        self.assertEqual(created.status_code, 200, created.text)
        response = await self.client.post(
            "/api/sessions/selected_gtf_single_gene/chat",
            json={
                "message": "当前 GTF tracks 只显示 LTBP1 一个 gene，不显示范围内的其他 gene",
                "dataset_selection": {
                    "dataset_path": self.runtime.name,
                    "source_paths": [self.runtime.name],
                    "selected_paths": [str(annotation)],
                },
                "render": False,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["intent"]["planner"], "reference:hg38")
        self.assertIn("不包含其他基因", payload["intent"]["reply"])
        filtered_source = next(source for source in payload["spec"]["data_sources"] if source["id"] == "selected_genes")
        self.assertEqual(filtered_source["annotation_source_path"], str(annotation))
        filtered_lines = [
            line for line in Path(filtered_source["path"]).read_text(encoding="utf-8").splitlines()
            if line and not line.startswith("#")
        ]
        self.assertEqual(len(filtered_lines), 3)
        self.assertTrue(all('gene_name "LTBP1"' in line for line in filtered_lines))

    def test_gene_span_distinguishes_total_width_from_flanks(self):
        bounds = agent_web._gene_bounds
        self.assertEqual(bounds(1000000, 1010000, "MYC 附近 500kb 范围"), (755000, 1255000))
        self.assertEqual(bounds(1000000, 1010000, "MYC 上下游各 500kb"), (500000, 1510000))
        self.assertEqual(bounds(10, 20, "范围为 500kb"), (0, 500000))
        self.assertIsNone(agent_web._gene_span("Hi-C 10kb 分辨率，TAD 窗口 100kb"))

    async def test_tad_windows_follow_selected_insulation_columns(self):
        table = Path(self.runtime.name) / "sample.insulation.tsv"
        table.write_text(
            "chrom\tstart\tend\t"
            "log2_insulation_score_50000\tis_boundary_50000\t"
            "log2_insulation_score_100000\tis_boundary_100000\t"
            "log2_insulation_score_500000\tis_boundary_500000\n"
            "chr1\t0\t10000\t0\tFalse\t0\tFalse\t0\tFalse\n",
            encoding="utf-8",
        )
        service = self.app.state.workspace
        service.inspector.authorize_root(self.runtime.name)
        spec = load_spec()
        spec["figure_type"] = "tad_multi"
        spec["workflow_options"] = {"window_size": 100_000}
        spec["data_sources"].append({
            "id": "sample_insulation", "type": "insulation_tsv",
            "path": str(table), "label": "sample_insulation",
        })
        service.create("tad_window_columns", spec)
        self.assertIsNone(agent_web._insulation_window_intent(
            service, spec,
            "使用 10 kb Hi-C 和 insulation 文件绘制 chr2:100000000-101000000 的 TAD 边界图",
        ))

        # A sampled chromosome list cannot establish that chr2 is absent.
        with table.open("a", encoding="utf-8") as handle:
            handle.write("chr1\t0\t10000\t0\tFalse\t0\tFalse\t0\tFalse\n" * 10_001)
            handle.write("chr2\t0\t10000\t0\tFalse\t0\tFalse\t0\tFalse\n")
        planning = agent_web._planning_spec_with_insulation_windows(
            service, spec, "绘制 chr2:0-10000 的 TAD 图"
        )
        self.assertEqual(planning["_source_inspections"]["sample_insulation"]["inspection_level"], "full")
        self.assertTrue(planning["_source_inspections"]["sample_insulation"]["requested_chromosome_present"])

        catalog = await self.client.get("/api/sessions/tad_window_columns/parameters")
        self.assertEqual(catalog.status_code, 200, catalog.text)
        window = next(item for item in catalog.json()["parameters"] if item["parameter"] == "workflow_options.window_size")
        self.assertEqual(window["enum"], [50_000, 100_000, 500_000])
        self.assertEqual(window["operations"], ["set"])

        chat = await self.client.post("/api/sessions/tad_window_columns/chat", json={
            "message": "你画一个200kb窗口大小的TAD标注", "render": False,
        })
        self.assertEqual(chat.status_code, 200, chat.text)
        self.assertEqual(chat.json()["intent"]["action"], "clarify")
        self.assertIn("50 kb、100 kb、500 kb", chat.json()["intent"]["reply"])
        self.assertEqual(service.get("tad_window_columns").current_spec["workflow_options"]["window_size"], 100_000)

        question = await self.client.post("/api/sessions/tad_window_columns/chat", json={
            "message": "当前TAD窗口大小是多少？有哪些可选？", "render": False,
        })
        self.assertEqual(question.json()["intent"]["action"], "answer")
        self.assertIn("当前 TAD 窗口为 100 kb", question.json()["intent"]["reply"])

        palette = await self.client.post("/api/sessions/tad_window_columns/chat", json={
            "message": "What color palette is used for TAD boundaries?", "language": "en", "render": False,
        })
        self.assertIn("Boundary palette Blues_r", palette.json()["intent"]["reply"])
        raw_patch = await self.client.post("/api/sessions/tad_window_columns/patch", json={
            "patch": {"operations": [{"op": "update", "target_kind": "figure", "field": "workflow_options.window_size", "value": 200_000}]},
            "render": False,
        })
        self.assertEqual(raw_patch.status_code, 422)
        whole_options = await self.client.post("/api/sessions/tad_window_columns/patch", json={
            "patch": {"operations": [{"op": "update", "target_kind": "figure", "field": "workflow_options", "value": {"window_size": 200_000}}]},
            "render": False,
        })
        self.assertEqual(whole_options.status_code, 422)
        workflow = await self.client.post("/api/sessions/tad_window_columns/workflow", json={
            "figure_type": "tad_multi", "source_ids": ["hic_normal", "hic_variant", "sample_insulation"],
            "options": {"window_size": 200_000}, "render": False,
        })
        self.assertEqual(workflow.status_code, 422, workflow.text)
        self.assertIn("50 kb、100 kb、500 kb", workflow.text)

        invalid = await self.client.post("/api/sessions/tad_window_columns/parameters", json={
            "target_kind": "figure", "parameter": "workflow_options.window_size",
            "value": 200_000, "confirm_scientific_change": True, "render": False,
        })
        self.assertEqual(invalid.status_code, 422)
        valid = await self.client.post("/api/sessions/tad_window_columns/parameters", json={
            "target_kind": "figure", "parameter": "workflow_options.window_size",
            "value": 500_000, "confirm_scientific_change": True, "render": False,
        })
        self.assertEqual(valid.status_code, 200, valid.text)
        self.assertEqual(valid.json()["spec"]["workflow_options"]["window_size"], 500_000)

        other_table = Path(self.runtime.name) / "other.insulation.tsv"
        other_table.write_text(
            "chrom\tstart\tend\tlog2_insulation_score_75000\tis_boundary_75000\t"
            "log2_insulation_score_250000\tis_boundary_250000\n",
            encoding="utf-8",
        )
        other_spec = load_spec()
        other_spec["figure_type"] = "tad_multi"
        other_spec["data_sources"].append({
            "id": "other_insulation", "type": "insulation_tsv",
            "path": str(other_table), "label": "other_insulation",
        })
        service.create("tad_window_other_file", other_spec)
        other_catalog = await self.client.get("/api/sessions/tad_window_other_file/parameters")
        other_window = next(item for item in other_catalog.json()["parameters"] if item["parameter"] == "workflow_options.window_size")
        self.assertEqual(other_window["enum"], [75_000, 250_000])
        self.assertEqual(other_window["current_value"], 75_000)
        self.assertEqual(other_window["default_value"], 75_000)

        changed_source = await self.client.post("/api/sessions/tad_window_other_file/patch", json={
            "patch": {"operations": [{"op": "update", "target_kind": "source", "target_id": "other_insulation", "field": "path", "value": str(table)}]},
            "render": False,
        })
        self.assertEqual(changed_source.status_code, 200, changed_source.text)
        changed_catalog = await self.client.get("/api/sessions/tad_window_other_file/parameters")
        changed_window = next(item for item in changed_catalog.json()["parameters"] if item["parameter"] == "workflow_options.window_size")
        self.assertEqual(changed_window["enum"], [50_000, 100_000, 500_000])
        self.assertEqual(changed_window["default_value"], 100_000)

    async def test_integrated_overlay_question_uses_function_inputs(self):
        spec = load_spec()
        spec["figure_type"] = "tracks_integrated"
        self.app.state.workspace.create("overlay_question", spec)
        response = await self.client.post("/api/sessions/overlay_question/chat", json={
            "message": "现在这个模式，能在热图上添加 Loop、TAD 标注吗？", "render": False,
        })
        self.assertEqual(response.status_code, 200, response.text)
        intent = response.json()["intent"]
        self.assertEqual(intent["action"], "answer")
        self.assertIn("可以在当前 Hi-C 热图上叠加", intent["reply"])
        self.assertIn("BEDPE", intent["reply"])
        self.assertIn("insulation TSV", intent["reply"])

    async def test_overlay_pairing_is_atomic_versioned_and_undoable(self):
        service = self.app.state.workspace
        service.inspector.authorize_root(self.runtime.name)
        spec = load_spec()
        spec["figure_type"] = "tracks_integrated"
        spec["layout"]["font_size"] = 6.2
        spec["export"]["dpi"] = 2400
        session = service.create("pairing", spec)
        original = session.current_spec
        url = "/api/sessions/pairing/overlays"
        bindings = {}
        for layer in original["panels"][0]["layers"]:
            path = Path(self.runtime.name) / (layer["id"] + ".bedpe")
            path.write_text("chr17\t75400000\t75410000\tchr17\t75500000\t75510000\n")
            bindings[layer["id"]] = {"loops": str(path)}
        data = dict(bindings=bindings, version_id=session.current.version_id, confirmed=False, render=False)
        self.assertEqual((await self.client.post(url, json=data)).status_code, 422)
        data["confirmed"] = True
        first, second = bindings.values()
        saved = second["loops"]
        second["loops"] = first["loops"]
        self.assertEqual((await self.client.post(url, json=data)).status_code, 422)
        self.assertEqual(session.current_spec, original)
        second["loops"] = saved
        result = await self.client.post(url, json=data)
        self.assertEqual(result.status_code, 200, result.text)
        updated = result.json()["spec"]
        for layer in updated["panels"][0]["layers"]:
            self.assertEqual(layer["style"]["loops_path"], bindings[layer["id"]]["loops"])
            del layer["style"]["loops_path"]
            self.assertEqual(layer["style"].pop("loop_color"), "blue")
            self.assertEqual(layer["style"].pop("loop_size"), 2)
            self.assertEqual(layer["style"].pop("loop_alpha"), 0.6)
        for field in ("panels", "layout", "analysis", "export", "viewport"):
            self.assertEqual(updated[field], original[field])
        self.assertEqual((await self.client.post(url, json=data)).status_code, 409)
        session.undo()
        self.assertEqual(session.current_spec, original)

    async def test_integrated_overlay_request_uses_inspected_columns(self):
        service = self.app.state.workspace
        service.inspector.authorize_root(self.runtime.name)
        loop = Path(self.runtime.name) / "hiPSC_nor.bedpe"
        loop.write_text("chr17\t75400000\t75410000\tchr17\t75500000\t75510000\n", encoding="utf-8")
        insulation = Path(self.runtime.name) / "hiPSC_nor.insulation.tsv"
        insulation.write_text(
            "chrom\tstart\tend\tlog2_insulation_score_50000\tis_boundary_50000\t"
            "log2_insulation_score_500000\tis_boundary_500000\n"
            "chr17\t75400000\t75410000\t0.1\tTrue\t0.2\tFalse\n",
            encoding="utf-8",
        )
        spec = load_spec()
        spec["figure_type"] = "tracks_integrated"
        spec["panels"][0]["layers"] = spec["panels"][0]["layers"][:1]
        spec["data_sources"].extend([
            {"id": "loops_input", "type": "bedpe", "role": "loops", "sample": "hiPSC_nor", "path": str(loop)},
            {"id": "tad_input", "type": "insulation_tsv", "role": "insulation", "sample": "hiPSC_nor", "path": str(insulation)},
        ])
        service.create("overlay_apply", spec)
        response = await self.client.post("/api/sessions/overlay_apply/chat", json={
            "message": "在当前热图上添加 Loop 和 TAD 标注", "render": False,
        })
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["intent"]["action"], "patch")
        self.assertIn("50 kb、500 kb", payload["intent"]["reply"])
        style = payload["spec"]["panels"][0]["layers"][0]["style"]
        self.assertEqual(style["window_size"], 50_000)
        self.assertEqual(style["loops_path"], str(loop))
        self.assertEqual(style["insulation_path"], str(insulation))

        loop.write_text(
            "chrom1\tstart1\tend1\tchrom2\tstart2\tend2\n"
            "chr17\t75400000\t75410000\tchr17\t75500000\t75510000\n",
            encoding="utf-8",
        )
        invalid_spec = load_spec()
        invalid_spec["figure_type"] = "tracks_integrated"
        invalid_spec["panels"][0]["layers"] = invalid_spec["panels"][0]["layers"][:1]
        invalid_spec["data_sources"].append({
            "id": "headered_loop", "type": "bedpe", "role": "loops",
            "sample": "hiPSC_nor", "path": str(loop),
        })
        service.create("overlay_invalid", invalid_spec)
        invalid = await self.client.post("/api/sessions/overlay_invalid/chat", json={
            "message": "在当前热图上添加 Loop 标注", "render": False,
        })
        self.assertEqual(invalid.status_code, 200, invalid.text)
        self.assertEqual(invalid.json()["intent"]["action"], "clarify")
        self.assertIn("无表头 BEDPE", invalid.json()["intent"]["reply"])

    async def test_explicit_loop_sample_pairs_update_current_figure_and_render(self):
        service = self.app.state.workspace
        service.inspector.authorize_root(self.runtime.name)
        pairs = []
        for sample in ("hiPSC_nor", "hiPSC_var"):
            loop = Path(self.runtime.name) / f"{sample}_HiC.10k.loops.txt"
            loop.write_text(
                "chr17\t75400000\t75410000\tchr17\t75500000\t75510000\n",
                encoding="utf-8",
            )
            pairs.append((sample, loop))
        spec = load_spec()
        spec["figure_type"] = "tracks_integrated"
        for sample, loop in pairs:
            spec["data_sources"].append({
                "id": f"loops_{sample}", "type": "bedpe", "role": "loops",
                "sample": f"{sample}_HiC.10k.loops", "path": str(loop),
            })
        service.create("explicit_loop_pairs", spec)
        response = await self.client.post("/api/sessions/explicit_loop_pairs/chat", json={
            "message": "hiPSC_nor→hiPSC_nor_HiC.10k.loops.txt, hiPSC_var→hiPSC_var_HiC.10k.loops.txt 是我要的，请重新绘图",
            "render": False,
        })
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["intent"]["action"], "patch")
        self.assertEqual(payload["intent"]["planner"], "overlay:explicit-binding")
        self.assertIn("当前图的区域、其他轨道和样式保持不变", payload["intent"]["reply"])
        bound = {
            layer["id"]: layer["style"]["loops_path"]
            for panel in payload["spec"]["panels"] for layer in panel.get("layers", [])
            if layer.get("kind") == "hic"
        }
        self.assertEqual(bound["hic_normal_layer"], str(pairs[0][1]))
        self.assertEqual(bound["hic_variant_layer"], str(pairs[1][1]))

    async def test_vector_only_export_has_render_evidence(self):
        service = self.app.state.workspace
        spec = load_spec()
        spec["export"]["formats"] = ["svg"]
        session = service.create("vector", spec)
        output = service.artifact_root / "vector" / session.current.version_id
        output.mkdir(parents=True)
        (output / "figure.svg").write_text("<svg/>")
        (output / "render_manifest.json").write_text(json.dumps(dict(
            spec_hash=agent_web.spec_digest(session.current_spec),
            renderer={"callable": "cfizz.viz.heatmap.plot_multi_heatmap"},
        )))
        self.assertEqual(service.render_evidence(session)["formats"], ["SVG"])
        for language, question in [("en", "Did you draw the figure?"), ("zh-CN", "画出来了吗？")]:
            res = await self.client.post("/api/sessions/vector/chat", json={
                "message": question, "language": language, "render": False,
            })
            self.assertEqual(res.status_code, 200)
            self.assertIn("SVG", res.json()["intent"]["reply"])
            self.assertNotIn("PNG", res.json()["intent"]["reply"])

    async def test_nearby_tad_comparison_requires_confirmation_and_keeps_settings(self):
        spec = load_spec()
        spec["figure_type"] = "tad_multi"
        session = self.app.state.workspace.create("nearby", spec)
        original = session.current_spec
        request = {"message": "换个位置看看", "render": False}
        url = "/api/sessions/nearby/chat"
        res = await self.client.post(url, json=request)
        self.assertTrue(res.json()["intent"]["requires_confirmation"])
        self.assertEqual(res.json()["spec"], original)
        request["confirm_scientific_change"] = True
        res = await self.client.post(url, json=request)
        updated = res.json()["spec"]
        self.assertEqual(updated["viewport"]["start"], original["viewport"]["end"])
        for key in ("figure_type", "layout", "analysis", "panels", "export"):
            self.assertEqual(updated[key], original[key])

    async def test_chat_checks_render_result_instead_of_claiming_a_figure_was_drawn(self):
        service = self.app.state.workspace
        session = service.create("render_diagnostic", load_spec())
        failed_job = RenderJob(
            "failed_render", session.session_id, session.current.version_id,
            status="failed", error="E1 文件分辨率与矩阵不一致",
        )
        with patch.object(service.jobs, "latest_for_session", return_value=failed_job):
            response = await self.client.post("/api/sessions/render_diagnostic/chat", json={
                "message": "没画出来吗？", "render": False,
                "workspace_context": {"displayed_preview": {
                    "session_id": session.session_id, "version_id": "v0000",
                }},
            })
        self.assertEqual(response.status_code, 200, response.text)
        intent = response.json()["intent"]
        self.assertEqual(intent["planner"], "render:verified")
        self.assertEqual(intent["action"], "answer")
        self.assertIn("此前的 v0000", intent["reply"])
        self.assertIn("尚无该版本成功保存的 PNG", intent["reply"])
        self.assertIn("E1 文件分辨率与矩阵不一致", intent["reply"])

        with patch.object(service.jobs, "latest_for_session", return_value=failed_job):
            english = await self.client.post("/api/sessions/render_diagnostic/chat", json={
                "message": "Did you draw the wrong figure?", "language": "en", "render": False,
                "workspace_context": {"displayed_preview": {
                    "session_id": session.session_id, "version_id": "v0000",
                }},
            })
        self.assertEqual(english.status_code, 200, english.text)
        self.assertEqual(english.json()["intent"]["planner"], "render:verified")
        self.assertIn("displayed preview belongs to v0000", english.json()["intent"]["reply"])
        self.assertNotIn("分辨率", english.json()["intent"]["reply"])

        artifact_dir = service.artifact_root / session.session_id / session.current.version_id
        artifact_dir.mkdir(parents=True)
        (artifact_dir / "figure.png").write_bytes(b"PNG")
        (artifact_dir / "render_manifest.json").write_text(json.dumps({
            "entrypoint": "cfizz.api.generate_single_saddle", "source_labels": ["HFFc6"],
        }), encoding="utf-8")
        rendered = await self.client.post("/api/sessions/render_diagnostic/chat", json={
            "message": "当前图显然不是 Saddle 的结果，你再看看", "render": False,
        })
        self.assertEqual(rendered.status_code, 200, rendered.text)
        self.assertIn("cfizz.api.generate_single_saddle", rendered.json()["intent"]["reply"])
        self.assertIn("HFFc6", rendered.json()["intent"]["reply"])

    async def test_running_render_can_be_cancelled_through_api(self):
        service = self.app.state.workspace
        service.jobs.shutdown()
        started = threading.Event()

        def blocking_render(
            session_id,
            version_id,
            spec,
            *,
            progress_callback,
            cancel_event,
        ):
            progress_callback("running_analysis", 25)
            started.set()
            cancel_event.wait(5)
            return RenderOutcome(False, [], "cancelled render must be discarded")

        service.jobs = RenderJobManager(blocking_render)
        job = service.jobs.submit(
            "cancel_api",
            "v0001",
            {"figure_type": "loop_apa"},
        )
        self.assertTrue(await asyncio.to_thread(started.wait, 2))
        response = await self.client.post(f"/api/jobs/{job.job_id}/cancel")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn(response.json()["status"], {"cancelling", "cancelled"})
        for _ in range(100):
            current = (await self.client.get(f"/api/jobs/{job.job_id}")).json()
            if current["status"] == "cancelled":
                break
            await asyncio.sleep(0.01)
        self.assertEqual(current["status"], "cancelled")
        self.assertFalse(current["cancellable"])
        self.assertEqual(current["artifact_urls"], [])

    async def test_visualization_parameter_catalog_and_typed_session_updates(self):
        response = await self.client.get(
            "/api/visualization-parameters",
            params={"figure_type": "loop_integrated"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        figure = response.json()["figure_types"][0]
        self.assertEqual(figure["figure_type"], "loop_integrated")
        parameters = {item["parameter"]: item for item in figure["parameters"]}
        self.assertEqual(
            parameters["workflow_options.loop_color"]["group"], "color",
        )
        self.assertEqual(
            parameters["workflow_options.loop_size"]["default_value"], 12,
        )
        self.assertEqual(
            (await self.client.get(
                "/api/visualization-parameters",
                params={"figure_type": "not-a-figure"},
            )).status_code,
            404,
        )

        created = await self.client.post(
            "/api/sessions",
            json={"session_id": "parameter_api", "spec": load_spec()},
        )
        self.assertEqual(created.status_code, 200, created.text)
        current = await self.client.get("/api/sessions/parameter_api/parameters")
        self.assertEqual(current.status_code, 200, current.text)
        gene_color = next(
            item for item in current.json()["parameters"]
            if item.get("target_id") == "genes_layer"
            and item["parameter"] == "style.color"
        )
        self.assertIn("comparison", gene_color)
        self.assertIn("default", gene_color["comparison"])

        changed = await self.client.post(
            "/api/sessions/parameter_api/parameters",
            json={
                "target_kind": "layer",
                "target_id": "genes_layer",
                "parameter": "style.color",
                "value": "#0072B2",
                "render": False,
            },
        )
        self.assertEqual(changed.status_code, 200, changed.text)
        changed_color = next(
            item for item in changed.json()["parameters"]
            if item.get("target_id") == "genes_layer"
            and item["parameter"] == "style.color"
        )
        self.assertEqual(changed_color["current_value"], "#0072B2")
        self.assertTrue(changed_color["is_modified"])

        confirmation = await self.client.post(
            "/api/sessions/parameter_api/parameters",
            json={
                "target_kind": "analysis",
                "parameter": "resolution",
                "value": 100_000,
                "render": False,
            },
        )
        self.assertEqual(confirmation.status_code, 409, confirmation.text)
        self.assertTrue(confirmation.json()["detail"]["requires_confirmation"])
        confirmed = await self.client.post(
            "/api/sessions/parameter_api/parameters",
            json={
                "target_kind": "analysis",
                "parameter": "resolution",
                "value": 100_000,
                "confirm_scientific_change": True,
                "render": False,
            },
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        self.assertEqual(confirmed.json()["spec"]["analysis"]["resolution"], 100_000)

    async def test_english_parameter_errors_follow_request_language(self):
        await self.client.post("/api/sessions", json={"session_id": "english_errors", "spec": load_spec()})
        response = await self.client.post(
            "/api/sessions/english_errors/parameters",
            headers={"Accept-Language": "en"},
            json={"target_kind": "layout", "parameter": "width_cm", "value": -1, "render": False},
        )
        self.assertEqual(response.status_code, 422, response.text)
        self.assertIn("must be at least", response.json()["detail"])
        self.assertNotRegex(response.json()["detail"], r"[\u3400-\u9fff]")
        confirmation = await self.client.post(
            "/api/sessions/english_errors/parameters",
            headers={"Accept-Language": "en"},
            json={"target_kind": "analysis", "parameter": "resolution", "value": 100000, "render": False},
        )
        self.assertEqual(confirmation.status_code, 409, confirmation.text)
        self.assertIn("scientific computation", confirmation.json()["detail"]["message"])

    async def test_blank_chat_session_accepts_first_message_without_rendering(self):
        """A fresh page can chat before any figure or data source is loaded."""
        blank = await self.client.post("/api/sessions/blank", json={"session_id": "blank_chat"})
        self.assertEqual(blank.status_code, 200, blank.text)
        payload = blank.json()
        self.assertTrue(payload["spec"]["metadata"]["draft"])
        self.assertEqual(payload["spec"]["data_sources"], [])

        response = await self.client.post(
            "/api/sessions/blank_chat/chat",
            json={"message": "你好", "render": True},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(response.json()["job"])

    async def test_reference_and_dataset_scan_endpoints(self):
        references = await self.client.get("/api/references")
        self.assertEqual(references.status_code, 200)
        self.assertEqual(references.json()["references"][0]["id"], "hg38")
        self.assertEqual(
            [item["id"] for item in references.json()["references"]],
            ["hg38"],
        )
        response = await self.client.post("/api/datasets/scan", json={"path": "demo/data", "gene": "FOXJ1"})
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertIn("FOXJ1", payload["summary"])
        self.assertFalse(payload["missing"])
        self.assertTrue(any(item["id"] == "integrated" for item in payload["capabilities"]))

    async def test_single_file_import_scans_without_creating_a_figure(self):
        source = Path(self.runtime.name) / "one_track.bed"
        source.write_text("chr1\t100\t200\n", encoding="utf-8")
        authorization = await self.client.post("/api/datasets/authorize", json={"path": str(source)})
        self.assertEqual(authorization.status_code, 200, authorization.text)
        self.assertEqual(authorization.json()["authorized_root"], self.runtime.name)
        response = await self.client.post("/api/datasets/scan", json={"path": str(source)})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual([item["path"] for item in response.json()["files"]], [str(source)])
        self.assertEqual(self.app.state.workspace.sessions, {})

    async def test_dataset_scan_is_reused_until_explicit_refresh(self):
        with patch(
            "cfizz.agent.web._scan_dataset_sources",
            wraps=agent_web._scan_dataset_sources,
        ) as scan_sources:
            first = await self.client.post("/api/datasets/scan", json={"path": "demo/data"})
            self.assertEqual(first.status_code, 200, first.text)

            created = await self.client.post("/api/sessions/from-dataset", json={
                "session_id": "cached_dataset_session",
                "path": "demo/data",
                "gene": "FOXJ1",
                "render": False,
            })
            self.assertEqual(created.status_code, 200, created.text)
            self.assertEqual(created.json()["spec"]["viewport"]["focus_label"], "FOXJ1")
            self.assertEqual(scan_sources.call_count, 1)

            refreshed = await self.client.post(
                "/api/datasets/scan",
                json={"path": "demo/data", "refresh": True},
            )
            self.assertEqual(refreshed.status_code, 200, refreshed.text)
            self.assertEqual(scan_sources.call_count, 2)

    async def test_deselected_gtf_is_not_searched_on_first_or_cached_build(self):
        selected = str(PROJECT_ROOT / "demo/data/hiPSC_nor_chr17.mcool")
        annotation = str(PROJECT_ROOT / "demo/data/FOXJ1.gtf")
        body = {"path": "demo/data", "gene": "FOXJ1", "selected_paths": [selected],
                "session_id": "selected_annotation", "render": False}
        references = self.app.state.workspace.references
        with patch.object(references, "locate_gene", wraps=references.locate_gene) as locate:
            for _ in range(2):
                response = await self.client.post("/api/sessions/from-dataset", json=body)
                self.assertEqual(response.status_code, 200, response.text)
                inventory = response.json()["dataset_scan"]
                self.assertIn(annotation, [item["path"] for item in inventory["files"]])
                self.assertNotIn("user_annotation", inventory["reference"])
                self.assertEqual(inventory["gene"]["gene"], "FOXJ1")
            self.assertTrue(locate.called)
            self.assertTrue(all(call.args[2] is None for call in locate.call_args_list))
            body["selected_paths"].append(annotation)
            response = await self.client.post("/api/sessions/from-dataset", json=body)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["dataset_scan"]["reference"]["user_annotation"], annotation)

    async def test_concurrent_identical_scans_share_one_backend_scan(self):
        original = agent_web._scan_dataset_sources

        def delayed_scan(*args, **kwargs):
            import time
            time.sleep(0.05)
            return original(*args, **kwargs)

        with patch("cfizz.agent.web._scan_dataset_sources", side_effect=delayed_scan) as scan_sources:
            first, second = await asyncio.gather(
                self.client.post("/api/datasets/scan", json={"path": "demo/data"}),
                self.client.post("/api/datasets/scan", json={"path": "demo/data"}),
            )
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(scan_sources.call_count, 1)

    async def test_upload_dataset_file_is_scoped_to_authorized_scan_directory(self):
        directory = Path(self.runtime.name) / "upload-data"
        directory.mkdir()
        authorized = await self.client.post("/api/datasets/authorize", json={"path": str(directory)})
        self.assertEqual(authorized.status_code, 200, authorized.text)
        before = await self.client.post("/api/datasets/scan", json={"path": str(directory)})
        self.assertEqual(before.status_code, 200, before.text)
        self.assertEqual(before.json()["files"], [])
        response = await self.client.post(
            "/api/datasets/upload",
            content=b"##gff-version 3\n",
            headers={"x-filename": "%E5%9F%BA%E5%9B%A0.gtf", "x-target-path": str(directory)},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["filename"], "基因.gtf")
        self.assertEqual((directory / "基因.gtf").read_bytes(), b"##gff-version 3\n")
        rescanned = await self.client.post("/api/datasets/scan", json={"path": str(directory)})
        self.assertEqual(rescanned.status_code, 200, rescanned.text)
        self.assertEqual(rescanned.json()["files"][0]["name"], "基因.gtf")

    async def test_local_dataset_upload_preserves_folder_structure_and_completes(self):
        session_id = "chat_upload_test"
        upload_id = "batch_12345678"
        content = b"##gff-version 3\nchr1\ttest\tgene\t1\t10\t.\t+\t.\tgene_id \"G1\";\n"
        relative_path = "case-a/%E5%9F%BA%E5%9B%A0.gtf"
        first = await self.client.post(
            f"/api/datasets/uploads/{session_id}/{upload_id}/files",
            content=content[:17],
            headers={
                "x-relative-path": relative_path,
                "x-file-size": str(len(content)),
                "x-chunk-offset": "0",
            },
        )
        self.assertEqual(first.status_code, 200, first.text)
        self.assertFalse(first.json()["complete"])
        second = await self.client.post(
            f"/api/datasets/uploads/{session_id}/{upload_id}/files",
            content=content[17:],
            headers={
                "x-relative-path": relative_path,
                "x-file-size": str(len(content)),
                "x-chunk-offset": "17",
            },
        )
        self.assertEqual(second.status_code, 200, second.text)
        self.assertTrue(second.json()["complete"])

        completed = await self.client.post(
            f"/api/datasets/uploads/{session_id}/{upload_id}/complete"
        )
        self.assertEqual(completed.status_code, 200, completed.text)
        payload = completed.json()
        self.assertEqual(payload["file_count"], 1)
        root = Path(payload["path"])
        self.assertEqual(root, Path(self.runtime.name) / "uploads" / session_id / upload_id)
        self.assertEqual((root / "case-a" / "基因.gtf").read_bytes(), content)
        scanned = await self.client.post("/api/datasets/scan", json={"path": str(root)})
        self.assertEqual(scanned.status_code, 200, scanned.text)
        self.assertEqual(scanned.json()["files"][0]["name"], "基因.gtf")

    async def test_local_dataset_upload_rejects_traversal_and_unsupported_files(self):
        endpoint = "/api/datasets/uploads/chat_upload_test/batch_12345678/files"
        traversal = await self.client.post(
            endpoint,
            content=b"x",
            headers={
                "x-relative-path": quote("../escape.gtf"),
                "x-file-size": "1",
                "x-chunk-offset": "0",
            },
        )
        self.assertEqual(traversal.status_code, 422, traversal.text)
        unsupported = await self.client.post(
            endpoint,
            content=b"x",
            headers={
                "x-relative-path": quote("malware.exe"),
                "x-file-size": "1",
                "x-chunk-offset": "0",
            },
        )
        self.assertEqual(unsupported.status_code, 422, unsupported.text)

    async def test_create_session_from_dataset_builds_integrated_spec(self):
        response = await self.client.post("/api/sessions/from-dataset", json={
            "session_id": "dataset_session",
            "path": "demo/data",
            "gene": "FOXJ1",
            "render": False,
        })
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["spec"]["viewport"]["focus_label"], "FOXJ1")
        self.assertEqual(payload["spec"]["figure_type"], "hic_triangle")
        self.assertGreaterEqual(len(payload["spec"]["panels"]), 2)
        self.assertIsNone(payload["job"])

    async def test_dataset_region_preview_does_not_persist_a_session(self):
        response = await self.client.post("/api/sessions/from-dataset", json={
            "session_id": "viewport_preview_test",
            "path": "demo/data",
            "gene": "chr17:75Mb-76Mb",
            "preview_only": True,
            "render": False,
        })
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertTrue(payload["preview_only"])
        self.assertIsNone(payload["job"])
        self.assertEqual(payload["spec"]["viewport"]["chrom"], "chr17")
        self.assertEqual(payload["spec"]["viewport"]["start"], 75_000_000)
        self.assertEqual(payload["spec"]["viewport"]["end"], 76_000_000)
        self.assertNotIn("viewport_preview_test", self.app.state.workspace.sessions)
        self.assertFalse((Path(self.runtime.name) / "sessions" / "viewport_preview_test.json").exists())

    async def test_manual_compartment_region_is_not_replaced_by_auto_window(self):
        case_dir = PROJECT_ROOT / "demo" / "cases" / "2121401"
        hic = case_dir / "1_2_pairs_result" / "51_5" / "51_5_1000.mcool"
        e1 = case_dir / "1_3_hicviz_output" / "1_computation" / "compartment" / "1_1.51_5_1000.51_5_1000.100kb.E1.tsv"
        response = await self.client.post("/api/sessions/from-dataset", json={
            "session_id": "manual_compartment_preview",
            "path": str(hic.parent),
            "source_paths": [str(hic.parent), str(e1.parent)],
            "selected_paths": [str(hic), str(e1)],
            "figure_type": "compartment",
            "gene": "chr1:1Mb-3Mb",
            "preview_only": True,
            "render": False,
        })
        self.assertEqual(response.status_code, 200, response.text)
        viewport = response.json()["spec"]["viewport"]
        self.assertEqual(viewport["chrom"], "chr1")
        self.assertEqual(viewport["start"], 1_000_000)
        self.assertEqual(viewport["end"], 3_000_000)
        self.assertEqual(viewport["focus_label"].upper(), "CHR1:1MB-3MB")
        self.assertNotIn("manual_compartment_preview", self.app.state.workspace.sessions)

    async def test_saddle_session_uses_the_selected_e1_resolution(self):
        case_dir = PROJECT_ROOT / "demo" / "cases" / "2121401"
        hic = case_dir / "1_2_pairs_result" / "51_5" / "51_5_1000.mcool"
        e1 = case_dir / "1_3_hicviz_output" / "1_computation" / "compartment" / "1_1.51_5_1000.51_5_1000.100kb.E1.tsv"
        if not hic.exists() or not e1.exists():
            self.skipTest("local Saddle inputs are not installed")

        response = await self.client.post("/api/sessions/from-dataset", json={
            "session_id": "saddle_resolution_preview",
            "path": str(hic.parent),
            "source_paths": [str(hic.parent), str(e1.parent)],
            "selected_paths": [str(hic), str(e1)],
            "figure_type": "compartment_saddle",
            "resolution": 5_000,
            "preview_only": True,
            "render": False,
        })

        self.assertEqual(response.status_code, 422, response.text)
        self.assertIn("未登记", response.text)

    async def test_create_session_combines_hic_and_track_from_separate_sources(self):
        hic_root = Path(self.runtime.name) / "hic-source"
        track_root = Path(self.runtime.name) / "track-source"
        hic_root.mkdir()
        track_root.mkdir()
        hic_path = hic_root / "sample.mcool"
        track_path = track_root / "sample.bw"
        shutil.copy2(PROJECT_ROOT / "demo/data/hiPSC_nor_chr17.mcool", hic_path)
        shutil.copy2(PROJECT_ROOT / "demo/data/hiPSC_nor_chr17_mean.bw", track_path)

        response = await self.client.post("/api/sessions/from-dataset", json={
            "session_id": "cross_source_session",
            "path": str(hic_root),
            "source_paths": [str(hic_root), str(track_root)],
            "selected_paths": [str(hic_path), str(track_path)],
            "figure_type": "hic_triangle",
            "render": False,
        })
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        selected_sources = {
            (source["type"], str(Path(source["path"]).resolve()))
            for source in payload["spec"]["data_sources"]
        }
        self.assertIn(("mcool", str(hic_path.resolve())), selected_sources)
        self.assertIn(("bigwig", str(track_path.resolve())), selected_sources)
        self.assertFalse(payload["dataset_scan"]["missing"])

    async def test_integrated_workflow_uses_registered_renderer(self):
        response = await self.client.post("/api/sessions/from-dataset", json={
            "session_id": "integrated_workflow",
            "path": "demo/data",
            "gene": "FOXJ1",
            "figure_type": "tracks_integrated",
            "render": False,
        })
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        request = CfizzRenderAdapter(
            self.app.state.workspace.validator,
            str(Path(self.runtime.name) / "integrated-request"),
        ).build_request(payload["spec"])
        self.assertEqual(request.entrypoint, "cfizz.api.quick_plot_integrated")

    async def test_tad_boundary_workflow_uses_selected_tsvs_without_hic(self):
        """A result-only workflow must not fail because the directory has no
        selected cooler file.

        The UI enables this action when exactly two compatible boundary files
        are checked.  Keep the API and adapter on that same contract so a
        later execution cannot reintroduce the misleading missing-Hi-C error.
        """
        case_dir = PROJECT_ROOT / "demo" / "cases" / "2121401"
        boundaries = sorted(
            case_dir.glob(
                "1_3_hicviz_output/1_computation/tad/51_5/"
                "2_0.51_5_1000.10000.*b.boundaries.tsv"
            )
        )
        self.assertGreaterEqual(len(boundaries), 2)
        selected = [str(path.resolve()) for path in boundaries[:2]]
        response = await self.client.post("/api/sessions/from-dataset", json={
            "session_id": "tad_result_only",
            "path": str(case_dir),
            "selected_paths": selected,
            "figure_type": "tad_diff_stacked",
            "render": False,
        })
        self.assertEqual(response.status_code, 422, response.text)
        self.assertIn("未登记", response.text)

    def test_tad_rebuild_preserves_palette_but_rechecks_changed_windows(self):
        old, new = load_spec(), load_spec()
        for spec in (old, new):
            spec["figure_type"] = "tad_multi"
            spec["data_sources"].append(dict(id="ins", type="insulation_tsv", path="a.tsv"))
        old["workflow_options"] = dict(window_size=500000, boundary_cmap="Greens", boundary_alpha=0.4)
        old["analysis"]["shared_color_scale"] = False
        agent_web._inherit_workflow_view(old, new, "tad_multi", keep_region=True, keep_resolution=True)
        self.assertEqual(new["workflow_options"], old["workflow_options"])
        self.assertFalse(new["analysis"]["shared_color_scale"])
        new["data_sources"][-1]["path"] = "b.tsv"
        new.pop("workflow_options")
        agent_web._inherit_workflow_view(old, new, "tad_multi", keep_region=True, keep_resolution=True)
        self.assertEqual(new["workflow_options"], dict(boundary_cmap="Greens", boundary_alpha=0.4))

    def test_overlay_rebuild_preserves_edits_by_file(self):
        old, new = load_spec(), load_spec()
        old["figure_type"] = "tracks_integrated"
        old["viewport"]["start"] = 123456
        old["analysis"]["resolution"] = 10000
        old["layout"] = {"width_cm": 17}
        old["export"]["dpi"] = 600
        def hic(spec):
            return next(layer for panel in spec["panels"] for layer in panel["layers"] if layer["kind"] == "hic")
        hic(old)["style"].update(cmap="Blues", loops_path="old.bedpe")
        hic(new)["style"]["loops_path"] = "new.bedpe"
        agent_web._inherit_workflow_view(old, new, "tracks_integrated", keep_region=True, keep_resolution=True)
        self.assertEqual(new["viewport"], old["viewport"])
        self.assertEqual(new["layout"], old["layout"])
        self.assertEqual(new["export"]["dpi"], 600)
        self.assertEqual(new["analysis"]["resolution"], 10000)
        self.assertEqual(hic(new)["style"]["cmap"], "Blues")
        self.assertEqual(hic(new)["style"]["loops_path"], "new.bedpe")

    async def test_workflow_uses_exact_files_selected_in_its_configurator(self):
        data_dir = PROJECT_ROOT / "demo" / "cases" / "2121401" / "data"
        first = str((data_dir / "51_5_1000.mcool").resolve())
        second = str((data_dir / "51_6_1000.mcool").resolve())
        created = await self.client.post("/api/sessions/from-dataset", json={
            "session_id": "workflow_exact_inputs",
            "path": str(data_dir),
            "selected_paths": [first],
            "figure_type": "hic_triangle",
            "render": False,
        })
        self.assertEqual(created.status_code, 200, created.text)

        pending = self.app.state.workspace.pending_actions
        pending["workflow_exact_inputs"] = {"kind": "workflow_choice"}
        response = await self.client.post(
            "/api/sessions/workflow_exact_inputs/workflow",
            json={
                "figure_type": "hic_multi",
                "dataset_path": str(data_dir),
                "selected_paths": [first, second],
                "reference_build": "hg38",
                "resolution": 5000,
                "render": False,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        hic_paths = {
            str(Path(source["path"]).resolve())
            for source in payload["spec"]["data_sources"]
            if source["type"] in {"cool", "mcool"}
        }
        self.assertEqual(hic_paths, {first, second})
        self.assertEqual(payload["spec"]["figure_type"], "hic_multi")
        self.assertIn("使用所选文件", payload["revision"]["summary"])
        self.assertNotIn("workflow_exact_inputs", pending)
        self.assertEqual(payload["spec"]["viewport"], created.json()["spec"]["viewport"])
        self.assertEqual(payload["spec"]["analysis"]["resolution"], 5000)
        request = dict(figure_type="hic_multi", dataset_path=str(data_dir),
                       selected_paths=[first, second], reference_build="hg38", render=False)
        for options in ({"plot_size": 6, "cmap": "Greens"}, {"plot_size": 5}):
            rebuilt = await self.client.post("/api/sessions/workflow_exact_inputs/workflow",
                                             json={**request, "options": options})
            self.assertEqual(rebuilt.status_code, 200, rebuilt.text)
        self.assertEqual(rebuilt.json()["spec"]["workflow_options"]["plot_size"], 5)
        self.assertEqual(rebuilt.json()["spec"]["workflow_options"]["cmap"], "Greens")
        self.assertEqual(rebuilt.json()["spec"]["analysis"]["resolution"], 5000)

    async def test_chat_starts_fixed_workflow_from_dataset_path(self):
        """An explicit chat request starts through the same bounded contract as the UI."""
        data_dir = PROJECT_ROOT / "demo" / "cases" / "2121401" / "data"
        first = await self.client.post("/api/sessions/from-hic", json={
            "session_id": "chat_workflow_preview",
            "hic_path": str((data_dir / "51_5_1000.mcool").resolve()),
            "chrom": "chr1",
            "render": False,
        })
        self.assertEqual(first.status_code, 200, first.text)

        response = await self.client.post(
            "/api/sessions/chat_workflow_preview/chat",
            json={
                "message": f"数据路径是 {data_dir}，我要画双样本三角 Hi-C 对比图",
                "render": False,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["intent"]["action"], "workflow_apply")
        self.assertEqual(payload["intent"]["planner"], "chat:workflow")
        self.assertIn("51_5_1000.mcool", payload["intent"]["reply"])
        self.assertIn("51_6_1000.mcool", payload["intent"]["reply"])
        self.assertEqual(payload["spec"]["figure_type"], "hic_triangle_multi")
        self.assertEqual(payload["version_id"], "v0002")
        hic_paths = {
            str(Path(source["path"]).resolve())
            for source in payload["spec"]["data_sources"]
            if source["type"] in {"cool", "mcool"}
        }
        self.assertEqual(
            hic_paths,
            {
                str((data_dir / "51_5_1000.mcool").resolve()),
                str((data_dir / "51_6_1000.mcool").resolve()),
            },
        )

    async def test_gene_resolution_edits_current_comparison(self):
        root = PROJECT_ROOT / "demo/data"
        files = [str(root / f"{sample}_chr17.mcool") for sample in ("hiPSC_nor", "hiPSC_var")]
        result = await self.client.post("/api/sessions/from-dataset", json={
            "session_id": "edit_pair", "path": str(root), "selected_paths": files,
            "figure_type": "hic_multi", "render": False,
        })
        self.assertEqual(result.status_code, 200, result.text)
        before = result.json()["spec"]
        self.app.state.workspace.pending_actions["edit_pair"] = {"kind": "workflow_choice"}
        body = {"message": "10kb 热图分辨率 画FOXJ1 基因附近", "render": False}
        endpoint = "/api/sessions/edit_pair/chat"
        preview = (await self.client.post(endpoint, json=body)).json()
        self.assertTrue(preview["intent"]["requires_confirmation"], preview["intent"])
        self.assertEqual(preview["spec"], before)
        body["confirm_scientific_change"] = True
        response = await self.client.post(endpoint, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        after = response.json()["spec"]
        self.assertEqual(after["analysis"]["resolution"], 10000)
        self.assertEqual(after["viewport"]["focus_label"], "FOXJ1")
        for field in ("figure_type", "panels", "data_sources", "layout", "export"):
            self.assertEqual(before[field], after[field])

        response = await self.client.post(endpoint, json={"message": "画FOXJ1附近500kb范围", "render": False})
        scoped = response.json()["spec"]
        self.assertEqual(scoped["viewport"]["end"] - scoped["viewport"]["start"], 500000)
        self.assertEqual(scoped["analysis"], after["analysis"])
        response = await self.client.post(endpoint, json={
            "message": "10kb，画 FOXJ1 附近 500kb", "confirm_scientific_change": True, "render": False,
        })
        scoped = response.json()["spec"]
        self.assertEqual(scoped["viewport"]["end"] - scoped["viewport"]["start"], 500000)
        self.assertEqual(scoped["figure_type"], "hic_multi")

    async def test_all_samples_resolves_choice(self):
        await self._check_comparison_choice("全部")

    async def test_both_samples_resolves_choice(self):
        await self._check_comparison_choice("两个都要")

    async def test_new_hic_comparison_request_replaces_stale_sample_choice(self):
        await self._check_comparison_choice("生成样本对比图")

    async def _check_comparison_choice(self, reply):
        """A fresh comparison request must supersede a pending single-file choice."""
        data_dir = PROJECT_ROOT / "demo" / "cases" / "2121401" / "data"
        first = str((data_dir / "51_5_1000.mcool").resolve())
        second = str((data_dir / "51_6_1000.mcool").resolve())
        created = await self.client.post("/api/sessions/from-dataset", json={
            "session_id": "chat_hic_choice_replaced",
            "path": str(data_dir),
            "selected_paths": [first],
            "figure_type": "hic_square",
            "render": False,
        })
        self.assertEqual(created.status_code, 200, created.text)

        selection = {
            "dataset_path": str(data_dir),
            "source_paths": [str(data_dir)],
            "selected_paths": [first, second],
        }
        single = await self.client.post(
            "/api/sessions/chat_hic_choice_replaced/chat",
            json={
                "message": "生成方形 Hi-C 热图",
                "dataset_selection": selection,
                "render": False,
            },
        )
        self.assertEqual(single.status_code, 200, single.text)
        self.assertEqual(single.json()["intent"]["action"], "clarify")
        self.assertIn("请选择", single.json()["intent"]["reply"])

        comparison = await self.client.post(
            "/api/sessions/chat_hic_choice_replaced/chat",
            json={
                "message": reply,
                "dataset_selection": selection,
                "render": False,
            },
        )
        self.assertEqual(comparison.status_code, 200, comparison.text)
        payload = comparison.json()
        self.assertEqual(payload["intent"]["planner"], "chat:workflow")
        self.assertEqual(payload["intent"]["action"], "workflow_apply")
        self.assertEqual(payload["spec"]["figure_type"], "hic_multi")
        hic_paths = {
            str(Path(source["path"]).resolve())
            for source in payload["spec"]["data_sources"]
            if source["type"] in {"cool", "mcool"}
        }
        self.assertEqual(hic_paths, {first, second})

    async def test_chat_workflow_reuses_path_from_previous_turn(self):
        data_dir = PROJECT_ROOT / "demo" / "cases" / "2121401" / "data"
        created = await self.client.post("/api/sessions/from-hic", json={
            "session_id": "chat_workflow_history",
            "hic_path": str((data_dir / "51_5_1000.mcool").resolve()),
            "chrom": "chr1",
            "render": False,
        })
        self.assertEqual(created.status_code, 200, created.text)

        path_turn = await self.client.post(
            "/api/sessions/chat_workflow_history/chat",
            json={"message": f"我的实验数据路径是 {data_dir}", "render": False},
        )
        self.assertEqual(path_turn.status_code, 200, path_turn.text)
        follow_up = await self.client.post(
            "/api/sessions/chat_workflow_history/chat",
            json={"message": "然后画双样本三角 Hi-C 对比图", "render": False},
        )
        self.assertEqual(follow_up.status_code, 200, follow_up.text)
        payload = follow_up.json()
        self.assertEqual(payload["intent"]["planner"], "chat:workflow")
        self.assertIn("51_5_1000.mcool", payload["intent"]["reply"])
        self.assertIn("51_6_1000.mcool", payload["intent"]["reply"])

    async def test_chat_workflow_uses_files_checked_in_workspace_browser(self):
        data_dir = PROJECT_ROOT / "demo" / "data"
        first_bw = str((data_dir / "hiPSC_nor_ATAC-Seq_chr17_mean.bw").resolve())
        second_bw = str((data_dir / "hiPSC_var_ATAC-Seq_chr17_mean.bw").resolve())
        created = await self.client.post("/api/sessions/blank", json={"session_id": "chat_workspace_tracks"})
        self.assertEqual(created.status_code, 200, created.text)

        response = await self.client.post(
            "/api/sessions/chat_workspace_tracks/chat",
            json={
                "message": "把这两个 BigWig 一起画成信号轨道图",
                "render": False,
                "dataset_selection": {
                    "dataset_path": str(data_dir),
                    "source_paths": [str(data_dir)],
                    "selected_paths": [first_bw, second_bw],
                    "reference_build": "hg38",
                },
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["intent"]["planner"], "chat:workflow")
        self.assertEqual(payload["intent"]["action"], "workflow_apply")
        self.assertIn(Path(first_bw).name, payload["intent"]["reply"])
        self.assertIn(Path(second_bw).name, payload["intent"]["reply"])
        spec = payload["spec"]
        self.assertEqual(spec["figure_type"], "tracks_mixed")
        signal_names = {
            Path(source["path"]).name
            for source in spec["data_sources"]
            if source["type"] == "bigwig"
        }
        self.assertEqual(signal_names, {Path(first_bw).name, Path(second_bw).name})

    async def test_chat_rejects_removed_figure_types_without_rendering_a_fallback(self):
        """Retired figures must not silently fall back to a different plot."""
        data_dir = PROJECT_ROOT / "demo" / "cases" / "2121401" / "data"
        selected = [
            str((data_dir / "51_5_1000.mcool").resolve()),
            str((data_dir / "51_6_1000.mcool").resolve()),
            str((data_dir / "51_5_1000.100kb.E1.tsv").resolve()),
            str((data_dir / "51_6_1000.100kb.E1.tsv").resolve()),
        ]
        created = await self.client.post("/api/sessions/blank", json={"session_id": "chat_removed_figures"})
        self.assertEqual(created.status_code, 200, created.text)
        for message, label in (
            ("OE 热图吧", "O/E 热图"),
            ("画 E1 特征向量轨道", "E1 特征向量轨道"),
            ("生成 Insulation score 轨道", "Insulation score 轨道"),
            ("画方形 TAD 边界热图", "方形 Hi-C + TAD 边界"),
        ):
            response = await self.client.post(
                "/api/sessions/chat_removed_figures/chat",
                json={
                    "message": message,
                    "provider": "deepseek",
                    "render": False,
                    "dataset_selection": {
                        "dataset_path": str(data_dir),
                        "source_paths": [str(data_dir)],
                        "selected_paths": selected,
                        "reference_build": "hg38",
                    },
                },
            )
            self.assertEqual(response.status_code, 200, response.text)
            payload = response.json()
            self.assertEqual(payload["intent"]["planner"], "catalog:removed-figure")
            self.assertEqual(payload["intent"]["action"], "clarify")
            self.assertIn(label, payload["intent"]["reply"])
            self.assertIn("取消", payload["intent"]["reply"])
            self.assertIsNone(payload["job"])
            self.assertTrue(payload["spec"]["metadata"]["draft"])

    async def test_english_chat_removed_figure_reply(self):
        created = await self.client.post("/api/sessions/blank", json={"session_id": "english_removed_figure"})
        self.assertEqual(created.status_code, 200, created.text)
        response = await self.client.post(
            "/api/sessions/english_removed_figure/chat",
            json={"message": "画 O/E 热图", "language": "en", "render": False},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["intent"]["planner"], "catalog:removed-figure")
        self.assertIn("no longer available", response.json()["intent"]["reply"])
        self.assertIn("CFIZZ CLI or Python API", response.json()["intent"]["reply"])

    async def test_chat_workflow_hides_authorized_root_dump(self):
        created = await self.client.post("/api/sessions/blank", json={"session_id": "chat_auth_message"})
        self.assertEqual(created.status_code, 200, created.text)
        service = self.app.state.workspace
        session = service.get("chat_auth_message")
        request = {"figure_type": "hic_square"}
        with patch.object(agent_web, "_chat_prepare_workflow", side_effect=PermissionError("已授权目录：/secret/a, /secret/b")):
            intent = agent_web._chat_workflow_confirmation(service, session, request)
        self.assertEqual(intent.planner, "chat:workflow")
        self.assertIn("管理数据", intent.reply)
        self.assertNotIn("/secret", intent.reply)

    async def test_chat_direct_hic_path_auto_discovers_required_companion(self):
        """A pasted HIC file should use the same CFIZZ companion resolver as the UI."""
        data_dir = PROJECT_ROOT / "demo" / "cases" / "2121401" / "data"
        created = await self.client.post("/api/sessions/from-hic", json={
            "session_id": "chat_direct_hic",
            "hic_path": str((data_dir / "51_5_1000.mcool").resolve()),
            "chrom": "chr1",
            "render": False,
        })
        self.assertEqual(created.status_code, 200, created.text)

        response = await self.client.post(
            "/api/sessions/chat_direct_hic/chat",
            json={
                "message": f"用 {data_dir / '51_5_1000.mcool'} 画 TAD 绝缘图",
                "render": False,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["intent"]["action"], "workflow_apply")
        self.assertEqual(payload["intent"]["planner"], "chat:workflow")
        self.assertIn("51_5_1000.mcool", payload["intent"]["reply"])
        self.assertIn("insulation.tsv", payload["intent"]["reply"])

    async def test_chat_single_hic_for_two_sample_workflow_requests_missing_input(self):
        """The conversation path must enforce the workflow's exact HIC count."""
        data_dir = PROJECT_ROOT / "demo" / "cases" / "2121401" / "data"
        created = await self.client.post("/api/sessions/from-hic", json={
            "session_id": "chat_hic_count",
            "hic_path": str((data_dir / "51_5_1000.mcool").resolve()),
            "chrom": "chr1",
            "render": False,
        })
        self.assertEqual(created.status_code, 200, created.text)

        response = await self.client.post(
            "/api/sessions/chat_hic_count/chat",
            json={
                "message": f"用 {data_dir / '51_5_1000.mcool'} 画双样本三角 Hi-C 对比图",
                "render": False,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["intent"]["action"], "clarify")
        self.assertIn("至少需要 2 个 Hi-C 文件", payload["intent"]["reply"])
        self.assertIn("明确给出文件路径", payload["intent"]["reply"])

    async def test_ai_workflow_identification_returns_to_chat_confirmation(self):
        class FakeWorkflowPlanner:
            def status(self):
                return {"mode": "ai-assisted", "provider": "fake", "model": "test"}

            def interpret(self, message, spec, history=None):
                return IntentResult(
                    "workflow",
                    "将执行双样本 Hi-C 对比。",
                    {"workflow_request": {"figure_type": "hic_multi", "source_ids": [], "options": {}}},
                    planner="fake:workflow",
                )

        self.app.state.workspace.planner_registry.planners["deepseek"] = FakeWorkflowPlanner()
        data_dir = PROJECT_ROOT / "demo" / "cases" / "2121401" / "data"
        created = await self.client.post("/api/sessions/from-hic", json={
            "session_id": "ai_chat_workflow",
            "hic_path": str((data_dir / "51_5_1000.mcool").resolve()),
            "chrom": "chr1",
            "render": False,
        })
        self.assertEqual(created.status_code, 200, created.text)
        response = await self.client.post(
            "/api/sessions/ai_chat_workflow/chat",
            json={
                "message": f"请用 {data_dir} 生成双样本 Hi-C 图",
                "provider": "deepseek",
                "render": False,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["intent"]["action"], "workflow_apply")
        self.assertEqual(payload["intent"]["planner"], "chat:workflow")
        self.assertIn("51_5_1000.mcool", payload["intent"]["reply"])

    async def test_chat_can_add_bigwigs_from_a_user_directory_to_current_hic(self):
        created = await self.client.post("/api/sessions", json={"session_id": "add_tracks", "spec": load_spec()})
        self.assertEqual(created.status_code, 200)
        service = self.app.state.workspace
        session = service.get("add_tracks")
        # Reduce the fixture to Hi-C only so the directory files are new.
        hic_sources = [source for source in session.current_spec["data_sources"] if source["type"] in {"cool", "mcool"}]
        hic_ids = {source["id"] for source in hic_sources}
        spec = session.current_spec
        spec["data_sources"] = hic_sources
        spec["panels"] = [{
            "id": "hic_panel", "kind": "hic_heatmap", "label": "Hi-C", "height_cm": "auto",
            "layers": [layer for layer in spec["panels"][0]["layers"] if layer["source_id"] in hic_ids],
        }]
        service.sessions.pop("add_tracks")
        service.create("add_tracks", spec, replace=True)
        directory = PROJECT_ROOT / "demo" / "data"
        response = await self.client.post(
            "/api/sessions/add_tracks/chat",
            json={"message": f"把这个目录里的 BigWig 加到当前图下面：{directory}", "render": False},
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["intent"]["planner"], "data:directory")
        bigwig_layers = [
            layer for panel in payload["spec"]["panels"] for layer in panel.get("layers", [])
            if layer.get("kind") == "bigwig"
        ]
        self.assertGreaterEqual(len(bigwig_layers), 8)

    async def test_colloquial_add_tracks_directory_is_scanned_before_ai(self):
        created = await self.client.post("/api/sessions", json={"session_id": "colloquial_tracks", "spec": load_spec()})
        self.assertEqual(created.status_code, 200)
        directory = PROJECT_ROOT / "demo" / "data"
        response = await self.client.post(
            "/api/sessions/colloquial_tracks/chat",
            json={
                "message": f"加一些track图，{directory}",
                "provider": "deepseek",
                "render": False,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["intent"]["planner"], "data:directory")
        self.assertEqual(payload["intent"]["action"], "patch")

    async def test_directory_scan_followup_reuses_recent_user_path(self):
        created = await self.client.post("/api/sessions", json={"session_id": "track_followup", "spec": load_spec()})
        self.assertEqual(created.status_code, 200)
        service = self.app.state.workspace
        directory = PROJECT_ROOT / "demo" / "data"
        service.remember_dialogue(
            "track_followup",
            f"加一些track图，{directory}",
            "请说明轨道类型。",
        )
        response = await self.client.post(
            "/api/sessions/track_followup/chat",
            json={"message": "你自己识别一下", "provider": "deepseek", "render": False},
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["intent"]["planner"], "data:directory")
        self.assertEqual(payload["intent"]["action"], "patch")

    async def test_chat_adds_second_hic_as_cfizz_comparison(self):
        created = await self.client.post("/api/sessions/from-hic", json={
            "session_id": "hic_comparison",
            "hic_path": "demo/cases/2121401/data/51_5_1000.mcool",
            "chrom": "chr11", "start": 15_470_000, "end": 17_240_000,
            "render": False,
        })
        self.assertEqual(created.status_code, 200, created.text)
        response = await self.client.post(
            "/api/sessions/hic_comparison/chat",
            json={
                "message": "将 demo/cases/2121401/data/51_6_1000.mcool 作为新的 Hi-C 图层与当前图并排比较",
                "provider": "deepseek",
                "render": False,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["intent"]["planner"], "data:hic-comparison")
        self.assertEqual(payload["intent"]["action"], "patch")
        hic_layers = [
            layer for panel in payload["spec"]["panels"] for layer in panel.get("layers", [])
            if layer.get("kind") == "hic"
        ]
        self.assertEqual(len(hic_layers), 2)
        self.assertEqual(hic_layers[0]["style"]["triangle_ratio"], 1)
        self.assertFalse(hic_layers[0]["style"]["flip_vertical"])
        self.assertEqual(hic_layers[1]["label"], "51_6_1000")
        self.assertEqual(hic_layers[1]["style"]["triangle_ratio"], 1)
        self.assertTrue(hic_layers[1]["style"]["flip_vertical"])
        adapter_request = CfizzRenderAdapter(
            self.app.state.workspace.validator,
            str(Path(self.runtime.name) / "comparison_request"),
        ).build_request(payload["spec"])
        self.assertEqual(adapter_request.entrypoint, "cfizz.api.quick_plot_integrated")
        self.assertEqual(len(adapter_request.kwargs["hics"]), 2)

    async def test_dataset_tracks_endpoint_adds_tracks_without_a_second_hic(self):
        spec = load_spec()
        hic_sources = [source for source in spec["data_sources"] if source["type"] in {"cool", "mcool"}][:1]
        hic_ids = {source["id"] for source in hic_sources}
        spec["data_sources"] = hic_sources
        spec["panels"] = [{
            "id": "hic_panel", "kind": "hic_heatmap", "label": "Hi-C", "height_cm": "auto",
            "layers": [layer for layer in spec["panels"][0]["layers"] if layer["source_id"] in hic_ids],
        }]
        created = await self.client.post("/api/sessions", json={"session_id": "button_tracks", "spec": spec})
        self.assertEqual(created.status_code, 200)
        response = await self.client.post(
            "/api/sessions/button_tracks/tracks/from-dataset",
            json={"path": "demo/data", "reference_build": "hg38"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertGreaterEqual(response.json()["added"]["bigwig"], 1)
        repeated = await self.client.post(
            "/api/sessions/button_tracks/tracks/from-dataset",
            json={"path": "demo/data", "reference_build": "hg38"},
        )
        self.assertEqual(repeated.status_code, 200, repeated.text)
        self.assertTrue(repeated.json()["already_present"])
        self.assertEqual(repeated.json()["added"]["bigwig"], 0)

    async def test_configures_and_removes_api_without_echoing_key(self):
        secret = "browser-only-secret-key"
        registry = self.app.state.workspace.planner_registry

        class FakeConfiguredPlanner:
            def status(self):
                return {"mode": "ai-assisted", "provider": "deepseek", "model": "deepseek-chat", "privacy": "内存配置"}

        def configure(provider, api_key, model):
            self.assertEqual((provider, api_key, model), ("deepseek", secret, "deepseek-chat"))
            registry.planners[provider] = FakeConfiguredPlanner()
            registry.unavailable.pop(provider, None)
            registry.default_provider = provider

        with patch.object(registry, "configure_runtime", side_effect=configure):
            response = await self.client.post("/api/planners/configure", json={
                "provider": "deepseek", "api_key": secret, "model": "deepseek-chat",
            })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn(secret, response.text)
        self.assertEqual(response.json()["default_provider"], "deepseek")
        configured = next(item for item in response.json()["providers"] if item["id"] == "deepseek")
        self.assertTrue(configured["available"])

        removed = await self.client.delete("/api/planners/deepseek")
        self.assertEqual(removed.status_code, 200, removed.text)
        self.assertEqual(removed.json()["default_provider"], "local")

    async def test_rejects_invalid_runtime_api_key(self):
        response = await self.client.post("/api/planners/configure", json={
            "provider": "openai", "api_key": "short", "model": None,
        })
        self.assertEqual(response.status_code, 422)

    async def test_loading_demo_replaces_stale_session_with_reference_defaults(self):
        first = await self.client.post("/api/sessions/demo", json={"session_id": "demo_replace"})
        self.assertEqual(first.status_code, 200)
        await self.client.post(
            "/api/sessions/demo_replace/chat",
            json={"message": "把图里的字体调大一点", "render": False},
        )
        second = await self.client.post("/api/sessions/demo", json={"session_id": "demo_replace"})
        payload = second.json()
        self.assertEqual(payload["version_id"], "v0001")
        self.assertEqual(payload["spec"]["layout"]["font_size"], 5)
        self.assertEqual(len(payload["spec"]["panels"][2]["layers"]), 8)

    async def test_create_chat_patch_and_get_session(self):
        created = await self.client.post("/api/sessions", json={"session_id": "test", "spec": load_spec()})
        self.assertEqual(created.status_code, 200)
        response = await self.client.post(
            "/api/sessions/test/chat",
            json={"message": "把 ATAC normal 改成绿色", "render": False},
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["version_id"], "v0002")
        self.assertIsNone(payload["job"])
        current = (await self.client.get("/api/sessions/test")).json()
        color = current["spec"]["panels"][2]["layers"][0]["style"]["color"]
        self.assertEqual(color, "#009E73")

    async def test_retired_compartment_scatter_cannot_start_session(self):
        spec = load_spec()
        spec["figure_type"] = "compartment_diff_scatter"
        created = await self.client.post(
            "/api/sessions", json={"session_id": "retired_scatter", "spec": spec},
        )
        self.assertEqual(created.status_code, 409)

    async def test_restores_a_selected_history_version_and_renders_it(self):
        await self.client.post("/api/sessions", json={"session_id": "restore_history", "spec": load_spec()})
        changed = await self.client.post(
            "/api/sessions/restore_history/chat",
            json={"message": "把图里的字体调大一点", "render": False},
        )
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(changed.json()["version_id"], "v0002")
        restored = await self.client.post("/api/sessions/restore_history/restore/v0001")
        self.assertEqual(restored.status_code, 200, restored.text)
        payload = restored.json()
        self.assertEqual(payload["version_id"], "v0001")
        self.assertTrue(payload["can_redo"])
        self.assertEqual(len(payload["history"]), 2)
        self.assertIsNotNone(payload["job"])

    async def test_scientific_change_waits_for_confirmation(self):
        await self.client.post("/api/sessions", json={"session_id": "test", "spec": load_spec()})
        response = (await self.client.post(
            "/api/sessions/test/chat",
            json={"message": "分辨率改成 100k", "render": False},
        )).json()
        self.assertTrue(response["intent"]["requires_confirmation"])
        self.assertEqual(response["version_id"], "v0001")

    async def test_ai_planner_result_flows_through_patch_engine(self):
        class FakeAiPlanner:
            def status(self):
                return {"mode": "ai-assisted", "provider": "fake", "model": "test"}

            def interpret(self, message, spec):
                return IntentResult(
                    "patch",
                    "将 ATAC normal 改成绿色。",
                    {
                        "summary": "AI test edit",
                        "operations": [{
                            "op": "update",
                            "target_kind": "layer",
                            "target_id": "atac_normal_layer",
                            "field": "style.color",
                            "value": "#009E73",
                        }],
                    },
                    planner="fake:test",
                )

        self.app.state.workspace.planner_registry.planners["deepseek"] = FakeAiPlanner()
        await self.client.post("/api/sessions", json={"session_id": "ai", "spec": load_spec()})
        response = await self.client.post(
            "/api/sessions/ai/chat",
            json={
                "message": "用更像森林的颜色表现第一条开放染色质轨道",
                "provider": "deepseek",
                "render": False,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["intent"]["planner"], "fake:test")
        self.assertEqual(payload["spec"]["panels"][2]["layers"][0]["style"]["color"], "#009E73")

    async def test_gene_name_in_layout_complaint_is_sent_to_ai_not_gene_locator(self):
        class FakeAiPlanner:
            def status(self):
                return {"mode": "ai-assisted", "provider": "deepseek", "model": "test"}

            def interpret(self, message, spec, history=None):
                self.called = message
                return IntentResult(
                    "patch",
                    "MYC 标签拥挤，增高基因注释面板。",
                    {"summary": "解决 MYC 标签重叠", "operations": [{
                        "op": "update", "target_kind": "panel", "target_id": "annotation_panel",
                        "field": "height_cm", "value": 2.2,
                    }]},
                    planner="deepseek:test",
                )

        planner = FakeAiPlanner()
        self.app.state.workspace.planner_registry.planners["deepseek"] = planner
        await self.client.post("/api/sessions", json={"session_id": "gene_label_overlap", "spec": load_spec()})
        response = await self.client.post(
            "/api/sessions/gene_label_overlap/chat",
            json={"message": "MYC这个标签重叠了，有点看不清，你可以处理吗", "provider": "deepseek", "render": False},
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(planner.called, "MYC这个标签重叠了，有点看不清，你可以处理吗")
        self.assertEqual(payload["intent"]["planner"], "deepseek:test")
        self.assertEqual(payload["spec"]["viewport"], load_spec()["viewport"])
        annotation = next(panel for panel in payload["spec"]["panels"] if panel["id"] == "annotation_panel")
        self.assertEqual(annotation["height_cm"], 2.2)

    async def test_ai_decides_hic_annotation_question_is_not_a_gene_lookup(self):
        class FakeAiPlanner:
            def status(self):
                return {"mode": "ai-assisted", "provider": "deepseek", "model": "test"}

            def interpret(self, message, spec, history=None):
                self.called = message
                return IntentResult(
                    "answer",
                    "这些是下方基因轨道溢出的标签，不是 Hi-C 热图自身的注释。",
                    planner="deepseek:test",
                )

        planner = FakeAiPlanner()
        self.app.state.workspace.planner_registry.planners["deepseek"] = planner
        await self.client.post("/api/sessions", json={"session_id": "hic_gene_question", "spec": load_spec()})
        before = (await self.client.get("/api/sessions/hic_gene_question")).json()
        response = await self.client.post(
            "/api/sessions/hic_gene_question/chat",
            json={"message": "Hi-C图上有一些标注，这是什么，也是基因吗？", "provider": "deepseek", "render": False},
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(planner.called, "Hi-C图上有一些标注，这是什么，也是基因吗？")
        self.assertEqual(payload["intent"]["action"], "answer")
        self.assertEqual(payload["version_id"], before["version_id"])

    async def test_ai_gene_semantics_are_resolved_against_local_hg38(self):
        class FakeAiPlanner:
            def status(self):
                return {"mode": "ai-assisted", "provider": "deepseek", "model": "test"}

            def interpret(self, message, spec, history=None):
                return IntentResult(
                    "reference",
                    "识别为绘制 MYC 基因轨道。",
                    {"reference_request": {"kind": "annotate_gene", "gene_symbol": "MYC"}},
                    planner="deepseek:test",
                )

        self.app.state.workspace.planner_registry.planners["deepseek"] = FakeAiPlanner()
        created = await self.client.post("/api/sessions/from-hic", json={
            "session_id": "ai_reference_gene",
            "hic_path": "demo/cases/2121401/data/51_5_1000.mcool",
            "chrom": "chr1",
            "render": False,
        })
        self.assertEqual(created.status_code, 200, created.text)
        response = await self.client.post(
            "/api/sessions/ai_reference_gene/chat",
            json={"message": "帮我画一下MYC", "provider": "deepseek", "render": False},
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["intent"]["action"], "patch")
        self.assertEqual(payload["spec"]["viewport"]["chrom"], "chr8")
        self.assertEqual(payload["spec"]["viewport"]["focus_label"], "MYC")
        self.assertIn("deepseek:test→reference:hg38", payload["intent"]["planner"])

    async def test_square_comparison_does_not_claim_gene_track_was_rendered(self):
        class FakeAiPlanner:
            def status(self):
                return {"mode": "ai-assisted", "provider": "deepseek", "model": "test"}

            def interpret(self, message, spec, history=None):
                return IntentResult(
                    "answer",
                    "当前图已经包含 MYC 基因轨道，无需再添加。",
                    planner="deepseek:test",
                )

        spec = load_spec()
        spec["figure_type"] = "hic_multi"
        self.app.state.workspace.planner_registry.planners["deepseek"] = FakeAiPlanner()
        await self.client.post("/api/sessions", json={"session_id": "square_gene_guard", "spec": spec})
        response = await self.client.post(
            "/api/sessions/square_gene_guard/chat",
            json={"message": "把 MYC 基因也标上", "provider": "deepseek", "render": False},
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["intent"]["action"], "answer")
        self.assertIn("没有基因轨道面板", payload["intent"]["reply"])
        self.assertIn("不能声称", payload["intent"]["reply"])

    async def test_ai_gene_choice_question_is_overridden_for_explicit_draw_command(self):
        class IndecisiveAiPlanner:
            def status(self):
                return {"mode": "ai-assisted", "provider": "deepseek", "model": "test"}

            def interpret(self, message, spec, history=None):
                return IntentResult(
                    "clarify",
                    "请选择 A 添加 TP53 基因轨道，或 B 只切换区域。",
                    planner="deepseek:test",
                )

        self.app.state.workspace.planner_registry.planners["deepseek"] = IndecisiveAiPlanner()
        created = await self.client.post("/api/sessions/from-hic", json={
            "session_id": "explicit_tp53",
            "hic_path": "demo/cases/2121401/data/51_5_1000.mcool",
            "chrom": "chr1",
            "render": False,
        })
        self.assertEqual(created.status_code, 200, created.text)
        response = await self.client.post(
            "/api/sessions/explicit_tp53/chat",
            json={"message": "画 TP53基因", "provider": "deepseek", "render": False},
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["intent"]["action"], "patch")
        self.assertIn("explicit-fallback", payload["intent"]["planner"])
        self.assertEqual(payload["spec"]["viewport"]["chrom"], "chr17")
        self.assertEqual(payload["spec"]["viewport"]["focus_label"], "TP53")
        gene_layer = next(
            layer for panel in payload["spec"]["panels"] for layer in panel.get("layers", [])
            if layer.get("kind") == "genes"
        )
        self.assertEqual(gene_layer["label"], "TP53")

    async def test_chat_answer_does_not_modify_or_render(self):
        class AnswerPlanner:
            def status(self):
                return {"mode": "ai-assisted", "provider": "deepseek", "model": "deepseek-chat"}

            async def interpret_async(self, message, spec):
                return IntentResult("answer", "当前使用 deepseek-chat。", planner="system:deepseek")

        self.app.state.workspace.planner_registry.planners["deepseek"] = AnswerPlanner()
        await self.client.post("/api/sessions", json={"session_id": "answer", "spec": load_spec()})
        before = (await self.client.get("/api/sessions/answer")).json()
        response = await self.client.post(
            "/api/sessions/answer/chat",
            json={"message": "你是什么模型", "provider": "deepseek"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["intent"]["action"], "answer")
        self.assertIsNone(payload["job"])
        self.assertEqual(payload["version_id"], before["version_id"])

    async def test_compound_region_request_reaches_planner_without_partial_edit(self):
        class ClarifyingPlanner:
            def status(self):
                return {"mode": "ai-assisted", "provider": "deepseek", "model": "test"}

            async def interpret_async(self, message, spec):
                return IntentResult("clarify", "请确认轨道顺序。", planner="test:compound")

        self.app.state.workspace.planner_registry.planners["deepseek"] = ClarifyingPlanner()
        await self.client.post("/api/sessions", json={"session_id": "compound", "spec": load_spec()})
        response = await self.client.post("/api/sessions/compound/chat", json={
            "message": "改到 chr17:75-76Mb，ATAC 改蓝色并移到上面，导出 PNG",
            "provider": "deepseek", "render": False,
        })
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["intent"]["planner"], "test:compound")
        self.assertEqual(payload["version_id"], "v0001")

    async def test_explicit_export_after_answer_submits_render(self):
        class AnswerPlanner:
            def status(self):
                return {"mode": "ai-assisted", "provider": "deepseek", "model": "test"}

            async def interpret_async(self, message, spec):
                return IntentResult("answer", "参数已满足。", planner="test:answer")

        self.app.state.workspace.planner_registry.planners["deepseek"] = AnswerPlanner()
        await self.client.post("/api/sessions", json={"session_id": "export", "spec": load_spec()})
        response = await self.client.post("/api/sessions/export/chat", json={
            "message": "导出当前图", "provider": "deepseek",
        })
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["intent"]["action"], "render")
        self.assertIsNotNone(payload["job"])
        self.assertEqual(payload["version_id"], "v0001")

    async def test_compound_answer_does_not_export_unmodified_figure(self):
        class AnswerPlanner:
            def status(self):
                return {"mode": "ai-assisted", "provider": "deepseek", "model": "test"}

            async def interpret_async(self, message, spec):
                return IntentResult("answer", "好的。", planner="test:answer")

        self.app.state.workspace.planner_registry.planners["deepseek"] = AnswerPlanner()
        await self.client.post("/api/sessions", json={"session_id": "compound_export", "spec": load_spec()})
        response = await self.client.post("/api/sessions/compound_export/chat", json={
            "message": "改为 chr17:75-76Mb，ATAC 改蓝色并导出 PNG", "provider": "deepseek",
        })
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["intent"]["action"], "clarify")
        self.assertIsNone(payload["job"])
        self.assertEqual(payload["version_id"], "v0001")

    async def test_chat_accepts_only_current_displayed_pairing(self):
        await self.client.post("/api/sessions/blank", json={"session_id": "confirm_tad"})
        url = "/api/sessions/confirm_tad/chat"
        hic = str(PROJECT_ROOT / "demo/data/hiPSC_nor_chr17.mcool")
        ins = str(next((PROJECT_ROOT / "demo/output/5_1_primary_analysis_template/1_computation/tad/hiPSC_nor")
                       .glob("*.10000.insulation.tsv")))
        paths = [hic, ins]
        pairing = dict(figure_type="tad_insulation", version_id="v0001", selected_paths=paths,
                       workflow_bindings=[dict(anchor_path=hic, sample="hiPSC_nor", companions={"insulation": ins})],
                       gene="chr17:75400000-76340000", resolution=100000)
        selection = dict(dataset_path=hic, selected_paths=paths, source_paths=paths)
        body = dict(message="已经配对", provider="deepseek", render=False, dataset_selection=selection)
        pending = self.app.state.workspace.pending_actions
        pending["confirm_tad"] = {"kind": "gene"}
        missing = (await self.client.post(url, json=body)).json()
        self.assertEqual(missing["intent"]["action"], "clarify")
        self.assertIn("confirm_tad", pending)
        selection.update(pairing=pairing, selected_paths=[hic])
        self.assertEqual((await self.client.post(url, json=body)).status_code, 409)
        selection["selected_paths"] = paths
        response = await self.client.post(url, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["intent"]["planner"], "chat:pairing")
        self.assertIn("已确认", result["intent"]["reply"])
        self.assertEqual(result["spec"]["figure_type"], "tad_insulation")
        self.assertEqual(result["spec"]["metadata"]["workflow_bindings"][0]["companions"]["insulation"], ins)
        self.assertEqual(result["spec"]["analysis"]["resolution"], 10000)
        self.assertNotIn("confirm_tad", pending)
        body["message"] = "确认配对"
        self.assertEqual((await self.client.post(url, json=body)).status_code, 409)

    async def test_pairing_confirmation_with_resolution_keeps_view_and_type(self):
        spec = load_spec()
        spec["analysis"]["resolution"] = 100000
        await self.client.post("/api/sessions", json={"session_id": "paired", "spec": spec})
        response = await self.client.post("/api/sessions/paired/chat", json={
            "message": "我确认两个文件是配对的，热图用10kb分辨率绘制，能做吗?", "render": False,
        })
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()["spec"]
        self.assertEqual(result["analysis"]["resolution"], 10000)
        self.assertEqual(result["viewport"], spec["viewport"])
        self.assertEqual(result["figure_type"], spec["figure_type"])

    async def test_resolution_confirmation_uses_pending_spec(self):
        spec = load_spec()
        await self.client.post("/api/sessions", json={"session_id": "pending_grid", "spec": spec})
        spec["analysis"]["resolution"] = 100000
        spec["title"] = "Pending comparison"
        pending = self.app.state.workspace.pending_actions
        pending["pending_grid"] = {"kind": "workflow", "spec": spec, "apply_reply": "ready"}
        response = await self.client.post("/api/sessions/pending_grid/chat", json={
            "message": "我确认两个文件是配对的，热图用10kb分辨率绘制，能做吗?", "render": False,
        })
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()["spec"]
        self.assertEqual(result["title"], spec["title"], response.json()["intent"])
        self.assertEqual(result["analysis"]["resolution"], 10000)
        self.assertNotIn("pending_grid", pending)

    async def test_cancel_pending_gene_does_not_apply_patch(self):
        await self.client.post("/api/sessions", json={"session_id": "cancel_gene", "spec": load_spec()})
        url = "/api/sessions/cancel_gene/chat"
        await self.client.post(url, json={"message": "FOXJ1基因可以画吗", "render": False})
        self.assertIn("cancel_gene", self.app.state.workspace.pending_actions)
        result = (await self.client.post(url, json={"message": "取消", "render": False})).json()
        self.assertEqual(result["version_id"], "v0001")
        self.assertNotIn("cancel_gene", self.app.state.workspace.pending_actions)

    async def test_gene_location_uses_reference_and_confirmation_applies_viewport(self):
        await self.client.post("/api/sessions", json={"session_id": "gene", "spec": load_spec()})
        first = await self.client.post(
            "/api/sessions/gene/chat",
            json={"message": "FOXJ1基因可以画吗", "provider": "deepseek", "render": False},
        )
        self.assertEqual(first.status_code, 200, first.text)
        first_payload = first.json()
        self.assertEqual(first_payload["intent"]["action"], "clarify")
        self.assertIn("76,136,332", first_payload["intent"]["reply"])
        self.assertEqual(first_payload["version_id"], "v0001")

        second = await self.client.post(
            "/api/sessions/gene/chat",
            json={"message": "确定", "provider": "deepseek", "render": False},
        )
        self.assertEqual(second.status_code, 200, second.text)
        second_payload = second.json()
        self.assertEqual(second_payload["intent"]["action"], "patch")
        self.assertEqual(second_payload["version_id"], "v0002")
        self.assertEqual(second_payload["spec"]["viewport"]["chrom"], "chr17")

    async def test_gene_annotation_adds_bundled_reference_track(self):
        created = await self.client.post("/api/sessions/from-hic", json={
            "session_id": "gene_track",
            "hic_path": "demo/data/hiPSC_nor_chr17.mcool",
            "render": False,
        })
        self.assertEqual(created.status_code, 200, created.text)
        response = await self.client.post(
            "/api/sessions/gene_track/chat",
            json={"message": "标注 FOXJ1 对应的基因", "render": False},
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["intent"]["action"], "patch")
        sources = payload["spec"]["data_sources"]
        self.assertTrue(any(source["id"] == "reference_genes_hg38" for source in sources))
        genes = [layer for panel in payload["spec"]["panels"] for layer in panel["layers"] if layer["kind"] == "genes"]
        self.assertEqual(len(genes), 1)

    async def test_gene_annotation_moves_chr1_window_to_gene_and_supports_other_bundled_genes(self):
        created = await self.client.post("/api/sessions/from-hic", json={
            "session_id": "case_gene_window",
            "hic_path": "demo/cases/2121401/data/51_5_1000.mcool",
            "chrom": "chr1",
            "render": False,
        })
        self.assertEqual(created.status_code, 200, created.text)
        response = await self.client.post(
            "/api/sessions/case_gene_window/chat",
            json={"message": "标注 ACOX1", "render": False},
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["spec"]["viewport"]["chrom"], "chr17")
        self.assertEqual(payload["spec"]["viewport"]["focus_label"], "ACOX1")
        self.assertIn("ACOX1", payload["intent"]["reply"])

    async def test_gene_drawing_command_uses_authoritative_myc_location_and_adds_track(self):
        created = await self.client.post("/api/sessions/from-hic", json={
            "session_id": "draw_myc",
            "hic_path": "demo/cases/2121401/data/51_5_1000.mcool",
            "chrom": "chr1",
            "render": False,
        })
        self.assertEqual(created.status_code, 200, created.text)
        response = await self.client.post(
            "/api/sessions/draw_myc/chat",
            json={"message": "改成MYC基因", "provider": "deepseek", "render": False},
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["intent"]["action"], "patch")
        self.assertEqual(payload["intent"]["planner"], "reference:hg38")
        self.assertEqual(payload["spec"]["viewport"]["chrom"], "chr8")
        self.assertEqual(payload["spec"]["viewport"]["focus_label"], "MYC")
        self.assertLess(payload["spec"]["viewport"]["start"], 127_735_433)
        self.assertGreater(payload["spec"]["viewport"]["end"], 127_742_951)
        genes = [
            layer for panel in payload["spec"]["panels"] for layer in panel["layers"]
            if layer["kind"] == "genes"
        ]
        self.assertEqual(len(genes), 1)
        self.assertEqual(genes[0]["label"], "MYC")

    async def test_mistyped_gene_is_clarified_without_changing_figure(self):
        created = await self.client.post("/api/sessions/from-hic", json={
            "session_id": "mistyped_gene",
            "hic_path": "demo/cases/2121401/data/51_5_1000.mcool",
            "chrom": "chr1",
            "render": False,
        })
        self.assertEqual(created.status_code, 200, created.text)
        before = created.json()
        response = await self.client.post(
            "/api/sessions/mistyped_gene/chat",
            json={"message": "画MCY", "provider": "deepseek", "render": False},
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["intent"]["action"], "clarify")
        self.assertEqual(payload["intent"]["planner"], "reference:hg38")
        self.assertIn("MYC", payload["intent"]["reply"])
        self.assertEqual(payload["version_id"], before["version_id"])
        self.assertEqual(payload["spec"]["viewport"], before["spec"]["viewport"])

    async def test_arbitrary_gene_uses_complete_reference_region_track(self):
        created = await self.client.post("/api/sessions/from-hic", json={
            "session_id": "complete_reference_gene",
            "hic_path": "demo/cases/2121401/data/51_5_1000.mcool",
            "chrom": "chr1",
            "render": False,
        })
        self.assertEqual(created.status_code, 200, created.text)
        response = await self.client.post(
            "/api/sessions/complete_reference_gene/chat",
            json={"message": "标注 TP53 基因", "render": False},
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["intent"]["action"], "patch")
        self.assertEqual(payload["spec"]["viewport"]["chrom"], "chr17")
        self.assertEqual(payload["spec"]["viewport"]["focus_label"], "TP53")
        source = next(item for item in payload["spec"]["data_sources"] if item["id"] == "reference_genes_hg38")
        self.assertIn("reference_cache", source["path"])
        self.assertTrue(Path(source["path"]).is_file())
        self.assertIn("Ensembl 110", source["label"])

    async def test_user_can_replace_single_gene_track_with_all_genes_in_viewport(self):
        created = await self.client.post("/api/sessions/from-hic", json={
            "session_id": "region_genes",
            "hic_path": "demo/cases/2121401/data/51_5_1000.mcool",
            "chrom": "chr8", "start": 127_235_433, "end": 128_242_951,
            "render": False,
        })
        self.assertEqual(created.status_code, 200, created.text)
        single = await self.client.post(
            "/api/sessions/region_genes/chat", json={"message": "标注 MYC", "render": False},
        )
        self.assertEqual(single.status_code, 200, single.text)
        response = await self.client.post(
            "/api/sessions/region_genes/chat",
            json={"message": "把这段上其他的基因也标出来吧", "render": False},
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["intent"]["planner"], "reference:hg38")
        source = next(item for item in payload["spec"]["data_sources"] if item["id"] == "reference_genes_hg38")
        self.assertIn("regions", source["path"])
        self.assertEqual(
            next(layer for panel in payload["spec"]["panels"] for layer in panel["layers"] if layer["kind"] == "genes")["label"],
            "区域内全部基因",
        )
        self.assertEqual(
            next(layer for panel in payload["spec"]["panels"] for layer in panel["layers"] if layer["kind"] == "genes")["height_cm"],
            3.5,
        )
        self.assertEqual(
            next(panel for panel in payload["spec"]["panels"] if panel["id"] == "annotation_panel")["height_cm"],
            3.5,
        )

        back_to_single = await self.client.post(
            "/api/sessions/region_genes/chat",
            json={"message": "只画 BRCA1 基因", "render": False},
        )
        self.assertEqual(back_to_single.status_code, 200, back_to_single.text)
        single_payload = back_to_single.json()
        single_source = next(
            item for item in single_payload["spec"]["data_sources"]
            if item["id"] == "reference_genes_hg38"
        )
        single_layer = next(
            layer for panel in single_payload["spec"]["panels"] for layer in panel["layers"]
            if layer["kind"] == "genes"
        )
        self.assertNotIn("/regions/", single_source["path"].replace("\\", "/"))
        self.assertEqual(single_source["label"], "Genes · Ensembl 110 / hg38")
        self.assertEqual(single_payload["spec"]["viewport"]["focus_label"], "BRCA1")
        self.assertEqual(single_layer["label"], "BRCA1")
        self.assertEqual(single_layer["height_cm"], 0.5)
        self.assertEqual(
            next(panel for panel in single_payload["spec"]["panels"] if panel["id"] == "annotation_panel")["height_cm"],
            0.5,
        )

    async def test_annotation_followup_questions_answer_capabilities_without_redrawing(self):
        created = await self.client.post("/api/sessions/from-hic", json={
            "session_id": "annotation_questions",
            "hic_path": "demo/cases/2121401/data/51_5_1000.mcool",
            "render": False,
        })
        self.assertEqual(created.status_code, 200, created.text)
        added = await self.client.post(
            "/api/sessions/annotation_questions/chat",
            json={"message": "标注 FOXJ1", "render": False},
        )
        self.assertEqual(added.status_code, 200, added.text)
        version = added.json()["version_id"]

        other_genes = await self.client.post(
            "/api/sessions/annotation_questions/chat",
            json={"message": "还有其他可以标注的吗", "render": True},
        )
        payload = other_genes.json()
        self.assertEqual(payload["intent"]["action"], "answer")
        self.assertEqual(payload["version_id"], version)
        self.assertIsNone(payload["job"])
        self.assertIn("62,754 条基因记录", payload["intent"]["reply"])
        self.assertIn("TP53", payload["intent"]["reply"])

        other_tracks = await self.client.post(
            "/api/sessions/annotation_questions/chat",
            json={"message": "除了基因注释轨道呢", "render": True},
        )
        payload = other_tracks.json()
        self.assertEqual(payload["intent"]["action"], "answer")
        self.assertEqual(payload["version_id"], version)
        self.assertIsNone(payload["job"])
        self.assertIn("BigWig", payload["intent"]["reply"])
        self.assertIn("Loop", payload["intent"]["reply"])

    async def test_create_from_hic_uses_inspected_defaults(self):
        response = await self.client.post("/api/sessions/from-hic", json={
            "session_id": "from_hic",
            "hic_path": "demo/data/hiPSC_nor_chr17.mcool",
            "start": 75_400_000,
            "end": 76_340_000,
            "render": False,
        })
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["spec"]["viewport"]["chrom"], "chr17")
        self.assertEqual(payload["spec"]["analysis"]["resolution"], 10_000)
        self.assertEqual(payload["inspection"]["metadata"]["inspection_level"], "full")
        self.assertEqual(payload["spec"]["metadata"]["reference"]["id"], "hg38")

    async def test_coordinate_only_reference_is_preserved_and_never_falls_back_to_hg38(self):
        response = await self.client.post("/api/sessions/from-hic", json={
            "session_id": "from_hic_hg19",
            "hic_path": "demo/data/hiPSC_nor_chr17.mcool",
            "reference_build": "hg19",
            "chrom": "chr17",
            "start": 75_400_000,
            "end": 76_340_000,
            "render": False,
        })
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        reference = payload["spec"]["metadata"]["reference"]
        self.assertEqual((reference["id"], reference["assembly"]), ("hg19", "GRCh37"))
        self.assertFalse(reference["complete"])

        chat = await self.client.post(
            "/api/sessions/from_hic_hg19/chat",
            json={"message": "标注 MYC 基因", "render": False},
        )
        self.assertEqual(chat.status_code, 200, chat.text)
        result = chat.json()
        self.assertEqual(result["intent"]["action"], "clarify")
        self.assertEqual(result["intent"]["planner"], "reference:hg19")
        self.assertIn("匹配 hg19 的 GTF/GFF", result["intent"]["reply"])
        self.assertFalse(any(
            source.get("id") == "reference_genes_hg38"
            for source in result["spec"]["data_sources"]
        ))

    async def test_create_from_hic_accepts_ready_figure_type(self):
        response = await self.client.post("/api/sessions/from-hic", json={
            "session_id": "square_hic",
            "hic_path": "demo/data/hiPSC_nor_chr17.mcool",
            "start": 75_400_000,
            "end": 76_340_000,
            "figure_type": "hic_square",
            "render": False,
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["spec"]["figure_type"], "hic_square")

    async def test_create_compartment_session_discovers_e1_and_resolution(self):
        source = PROJECT_ROOT / "demo/cases/2121401/data/51_5_1000.mcool"
        if not source.exists():
            self.skipTest("local case 2121401 is not installed")
        response = await self.client.post("/api/sessions/from-hic", json={
            "session_id": "case_compartment",
            "hic_path": "demo/cases/2121401/data/51_5_1000.mcool",
            "chrom": "chr1",
            "start": 10_000_000,
            "end": 30_000_000,
            "figure_type": "compartment",
            "render": False,
        })
        self.assertEqual(response.status_code, 200, response.text)
        spec = response.json()["spec"]
        self.assertEqual(spec["analysis"]["resolution"], 100_000)
        self.assertEqual(spec["data_sources"][1]["type"], "compartment_tsv")
        self.assertIn("51_5_1000", spec["data_sources"][1]["path"])

    async def test_switching_to_compartment_selects_broad_informative_region(self):
        source = PROJECT_ROOT / "demo/cases/2121401/data/51_5_1000.mcool"
        if not source.exists():
            self.skipTest("local case 2121401 is not installed")
        created = await self.client.post("/api/sessions/from-hic", json={
            "session_id": "case_compartment_switch",
            "hic_path": "demo/cases/2121401/data/51_5_1000.mcool",
            "chrom": "chr1",
            "render": False,
        })
        self.assertEqual(created.status_code, 200, created.text)
        response = await self.client.post("/api/sessions/case_compartment_switch/patch", json={
            "patch": {"summary": "switch", "operations": [{
                "op": "update", "target_kind": "figure", "field": "figure_type", "value": "compartment",
            }]},
            "render": False,
        })
        self.assertEqual(response.status_code, 200, response.text)
        spec = response.json()["spec"]
        self.assertEqual(spec["analysis"]["resolution"], 100_000)
        self.assertGreaterEqual(spec["viewport"]["end"] - spec["viewport"]["start"], 20_000_000)

    async def test_invalid_session_is_404(self):
        self.assertEqual((await self.client.get("/api/sessions/missing")).status_code, 404)

    async def test_unconfigured_provider_is_rejected_without_exposing_keys(self):
        await self.client.post("/api/sessions", json={"session_id": "provider", "spec": load_spec()})
        response = await self.client.post(
            "/api/sessions/provider/chat",
            json={"message": "让这张图更清楚", "provider": "deepseek", "render": False},
        )
        self.assertEqual(response.status_code, 422)
        self.assertIn("DEEPSEEK_API_KEY", response.json()["detail"])


if __name__ == "__main__":
    unittest.main()
