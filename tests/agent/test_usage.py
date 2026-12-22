import asyncio
import csv
import io
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock, patch

from fastapi.testclient import TestClient

from cfizz.agent.planner import DeepSeekPlanner, OpenAIPlanner, PlannerOutput, RuleFirstPlanner
from cfizz.agent.usage import UsageRecorder, current_turn, llm_attempt, normalize_usage, usage_turn_context
from cfizz.agent.web import create_app


ROOT = Path(__file__).resolve().parents[2]
MATRIX = str(ROOT / "demo/data/hiPSC_nor_chr17.mcool")
ANSWER = PlannerOutput(action="clarify", reply="Which panel?")


def response(content, usage):
    return Obj(choices=[Obj(message=Obj(content=content))], usage=usage, id="request-123", model="actual-model")


def deepseek(create):
    return DeepSeekPlanner(client=Obj(chat=Obj(completions=Obj(create=create))), model="deepseek-chat")


class UsageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.recorder = UsageRecorder(self.root)
        self.spec = json.loads((ROOT / "docs/examples/figure-spec.integrated-demo.json").read_text())

    def test_normalization(self):
        deep = normalize_usage(dict(prompt_tokens=30, completion_tokens=4, prompt_cache_hit_tokens=0,
                                    completion_tokens_details={"reasoning_tokens": 3}))
        self.assertEqual((deep["cached_tokens"], deep["total_tokens"], deep["reasoning_tokens"]), (0, 34, 3))
        data = normalize_usage(Obj(usage=Obj(input_tokens=15, output_tokens=7,
                                             input_tokens_details=Obj(cached_tokens=10),
                                             output_tokens_details=Obj(reasoning_tokens=4))))
        self.assertEqual((data["total_tokens"], data["cached_tokens"], data["reasoning_tokens"]), (22, 10, 4))
        for value in [None, {}, Obj(usage=None)]:
            self.assertFalse(normalize_usage(value)["usage_available"])
            self.assertIsNone(normalize_usage(value)["total_tokens"])
        self.assertIsNone(normalize_usage({"prompt_tokens": 2})["total_tokens"])

    def test_sync_openai(self):
        api = Mock(return_value=Obj(id="resp-1", usage={"input_tokens": 5, "output_tokens": 6},
                                    output_parsed=ANSWER))
        planner = OpenAIPlanner(client=Obj(responses=Obj(parse=api)))
        with usage_turn_context(self.recorder, "s", "chat_edit") as turn:
            planner.interpret("Please edit the chart", self.spec)
        self.assertEqual(turn["total_tokens"], 11)
        self.assertEqual(self.recorder.read("attempts")[0][0]["request_id"], "resp-1")
        self.assertNotIn(turn["turn_id"], str(api.call_args.kwargs))

    def test_repair_preserves_both_responses(self):
        for usage in (None, {"prompt_tokens": 30, "completion_tokens": 5}):
            api = AsyncMock(side_effect=[
                response("invalid", {"prompt_tokens": 10, "completion_tokens": 2}),
                response(ANSWER.model_dump_json(), usage)])
            with usage_turn_context(self.recorder, str(bool(usage)), "chat_edit") as turn:
                asyncio.run(deepseek(api).interpret_async("Please edit", self.spec))
            attempts, bad = self.recorder.read("attempts", str(bool(usage)))
            self.assertEqual(bad, 0)
            self.assertEqual([a["attempt"] for a in attempts], [1, 2])
            self.assertEqual([a["repair"] for a in attempts], [False, True])
            self.assertEqual({a["turn_id"] for a in attempts}, {turn["turn_id"]})
            self.assertEqual(turn["total_tokens"], 47 if usage else 12)
            self.assertEqual(turn["usage_complete"], bool(usage))
            self.assertEqual(turn["api_calls"], 2)

    def test_local_and_failure(self):
        api = Mock(side_effect=TimeoutError("sk-private-value"))
        planner = RuleFirstPlanner(deepseek(api))
        with usage_turn_context(self.recorder, "s", "chat_edit") as local:
            planner.interpret("undo", self.spec)
        self.assertEqual(local["total_tokens"], 0)
        api.assert_not_called()
        with usage_turn_context(self.recorder, "s", "chat_edit") as failed:
            planner.interpret("Make this more legible", self.spec)
        self.assertTrue(failed["fallback_to_local"])
        self.assertFalse(failed["usage_available"])
        self.assertIsNone(failed["total_tokens"])
        self.assertEqual(self.recorder.read("attempts")[0][0]["error_type"], "TimeoutError")
        self.assertIsNone(current_turn())

    def test_concurrent_storage(self):
        planner = deepseek(Mock())
        def worker(number):
            with usage_turn_context(self.recorder, str(number), "chat_edit"):
                with llm_attempt(planner) as call:
                    call["response"] = {"usage": {"total_tokens": number}}
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(worker, range(80)))
        for kind in ["attempts", "turns"]:
            rows, bad = self.recorder.read(kind)
            self.assertEqual((len(rows), bad), (80, 0))
            self.assertEqual(len({r["turn_id"] for r in rows}), 80)
            self.assertTrue(all(int(r["session_id"]) == r["total_tokens"] for r in rows))

    def test_write_failure(self):
        self.recorder.directory.touch()
        with self.assertLogs("cfizz.agent.usage", "WARNING"):
            with usage_turn_context(self.recorder, "s", "chat_edit") as turn:
                with llm_attempt(deepseek(Mock())) as call:
                    call["response"] = {"usage": {"total_tokens": 42}}
        self.assertEqual(turn["total_tokens"], 42)

    def test_web_persistence_and_export(self):
        app = create_app(str(ROOT), str(self.root))
        model_plan = dict(figure_type="hic_triangle", chrom="chr17", start=75400000, end=76340000,
                          resolution=10000, formats=["png"])
        api = AsyncMock(return_value=response(json.dumps(model_plan), {"prompt_tokens": 45, "completion_tokens": 5}))
        app.state.workspace.planner_registry.planners["deepseek"] = RuleFirstPlanner(deepseek(api))
        base = "/api/sessions/s"
        msg = "Plot a triangular Hi-C heatmap at chr17:75.4–76.34 Mb at 10 kb"
        payload = dict(provider="deepseek", message=msg, dataset_selection=dict(selected_paths=[MATRIX]), render=False)
        with TestClient(app) as client:
            client.post("/api/sessions/blank", json=dict(session_id="s")).raise_for_status()
            preview = client.post(base + "/chat", json=payload).raise_for_status().json()
            self.assertEqual(preview["usage"]["operation_kind"], "new_figure")
            self.assertEqual(preview["usage"]["total_tokens"], 50)
            applied = client.post(base + "/chat", json=dict(payload, confirm_scientific_change=True)).json()
            self.assertEqual(applied["usage"]["total_tokens"], 0)
            self.assertEqual(api.await_count, 1)
            edit = {"operations": [dict(op="update", target_kind="layout", field="width_cm", value=12)]}
            client.post(base + "/patch", json=dict(patch=edit, render=False)).raise_for_status()
            client.post(base + "/chat", json=dict(provider="local", render=False,
                        message="=test, sk-sensitive-123456 /tmp/private/file.txt")).raise_for_status()
        path = self.recorder.directory / "turns.jsonl"
        for secret in ("sk-sensitive", "/tmp/private", str(self.root)):
            self.assertNotIn(secret, path.read_text())
        with path.open("a") as stream:
            stream.write("bad line\n")
        with TestClient(create_app(str(ROOT), str(self.root))) as client:
            result = client.get(base + "/usage").raise_for_status().json()
            self.assertEqual(result["skipped_lines"], 1)
            self.assertEqual(result["totals"]["total_tokens"], 50)
            self.assertEqual(len(result["turns"]), 5)
            self.assertEqual(len(result["attempts"]), 1)
            self.assertEqual(result["attempts"][0]["returned_model"], "actual-model")
            ui = result["turns"][3]
            self.assertEqual((ui["operation_kind"], ui["total_tokens"]), ("ui_patch", 0))
            self.assertNotEqual(ui["version_before"], ui["version_after"])
            date = ui["timestamp_start"][:10]
            summary = client.get(f"/api/usage/summary?provider=deepseek&session_id=s&from={date}&to={date}").json()
            self.assertEqual(summary["totals"]["api_calls"], 1)
            self.assertEqual(summary["by_model"][0]["total_tokens"], 50)
            self.assertEqual(client.get("/api/sessions/unknown/usage").json()["turns"], [])
            csv_data = client.get("/api/usage/export.csv?session_id=s").content.decode("utf-8-sig")
            rows = list(csv.DictReader(io.StringIO(csv_data)))
            self.assertEqual(len(rows), 5)
            self.assertTrue(rows[-1]["message"].startswith("'="))
            self.assertEqual(rows[1]["total_tokens"], "50")
