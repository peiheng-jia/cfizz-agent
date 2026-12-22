"""FastAPI application for the local left-chat/right-figure workspace."""

from __future__ import annotations

from collections import OrderedDict
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import replace
from functools import wraps
import json
import inspect
import os
from pathlib import Path, PurePosixPath
import re
import signal
import shutil
import subprocess
import sys
import threading
import uuid
from typing import Any, Dict, Literal, Optional
from urllib.parse import unquote

from fastapi import Query, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response, JSONResponse
from pydantic import BaseModel, Field, SecretStr
from starlette.concurrency import run_in_threadpool

from . import API_REVISION, __version__

from .bundled import DEMO_DATA_ROOT, RESOURCE_ROOT, load_demo_spec
from .companions import (
    companion_resolution,
    discover_companion,
    suggest_compartment_viewport,
    suggest_feature_viewport,
    suggest_selected_viewport,
)
from .dataset import (
    DatasetScan,
    _capabilities,
    _parse_region_query,
    build_integrated_spec,
    build_workflow_spec,
    build_track_patch,
    prepare_workflow_selection,
    resolve_dataset_query,
    scan_dataset,
    select_dataset_files,
    _suggest_workflow_bindings,
    _source_type_supports_role,
)
from .creation import creation_request, layout_operations, plan_creation
from .figure_spec import FigureSpecValidator
from .figure_types import (
    ARCHIVED_REGION_TYPES,
    DIRECT_FIGURE_TYPE_IDS,
    FIGURE_TYPE_BY_ID,
    READY_FIGURE_TYPE_IDS,
    figure_type_catalog,
    function_catalog,
    supports_integrated_tracks,
)
from .inspection import DataInspector
from .insulation_windows import (
    common_insulation_windows,
    select_insulation_window,
    format_insulation_windows,
    require_insulation_window,
)
from .intent import IntentResult, SimpleIntentInterpreter
from .localization import localize_intent, english_message
from .jobs import RenderJobManager, RenderOutcome, spec_digest
from .planner import build_planner_registry_from_env
from .overlays import OverlaySelection, overlay_patch
from .parameters import (
    ParameterCatalog,
    ParameterEdit,
    visualization_parameter_catalog,
)
from .references import ReferenceRegistry, normalize_chromosome
from .session import FigureSession, FileFigureSessionStore
from .usage import UsageRecorder, aggregate, current_turn, export_csv, grouped, usage_turn_context


DATASET_UPLOAD_SUFFIXES = {
    ".cool", ".mcool", ".bw", ".bigwig", ".gtf", ".gff", ".gff3",
    ".bed", ".bedpe", ".tsv", ".txt", ".npy",
}
MAX_UPLOAD_CHUNK_BYTES = 64 * 1024 * 1024
DEFAULT_MAX_UPLOAD_FILE_BYTES = 50 * 1024 * 1024 * 1024


class CreateSessionBody(BaseModel):
    session_id: str = Field(min_length=1)
    spec: Dict[str, Any]


class DemoSessionBody(BaseModel):
    session_id: str = "foxj1_demo"


class BlankSessionBody(BaseModel):
    """Create the lightweight session used by a newly opened chat pane."""

    session_id: str = Field(min_length=1)


class FromHicBody(BaseModel):
    session_id: str = Field(min_length=1)
    hic_path: str = Field(min_length=1)
    title: Optional[str] = None
    chrom: Optional[str] = None
    start: Optional[int] = Field(default=None, ge=0)
    end: Optional[int] = Field(default=None, gt=0)
    region: Optional[str] = Field(default=None, max_length=160)
    reference_build: str = "hg38"
    figure_type: str = "hic_triangle"
    render: bool = True


class PatchBody(BaseModel):
    patch: Dict[str, Any]
    render: bool = True


class ParameterUpdateBody(ParameterEdit):
    """Typed, allow-listed update for one current visualization parameter."""

    render: bool = True
    confirm_scientific_change: bool = False


class WorkflowBody(BaseModel):
    figure_type: str = Field(min_length=1, max_length=120)
    source_ids: list[str] = Field(default_factory=list)
    dataset_path: Optional[str] = None
    source_paths: list[str] = Field(default_factory=list)
    selected_paths: list[str] = Field(default_factory=list)
    gene: Optional[str] = Field(default=None, max_length=160)
    reference_build: str = "hg38"
    resolution: Optional[int] = Field(default=None, gt=0)
    options: Dict[str, Any] = Field(default_factory=dict)
    file_overrides: Dict[str, Dict[str, str]] = Field(default_factory=dict)
    workflow_bindings: list[Dict[str, Any]] = Field(default_factory=list)
    pairings_confirmed: bool = False
    render: bool = True


class ChatPairing(BaseModel):
    """The exact pairing displayed in the analysis pane for this revision."""

    figure_type: str
    version_id: str
    selected_paths: list[str] = Field(min_length=1, max_length=200)
    workflow_bindings: list[Dict[str, Any]] = Field(min_length=1, max_length=200)
    gene: Optional[str] = Field(default=None, max_length=160)
    resolution: Optional[int] = Field(default=None, gt=0)


class ChatDatasetSelection(BaseModel):
    """Browser-selected files used for chat workflow binding.

    Paths remain local to the CFIZZ server and are never included in the
    external model prompt.  The normal scanner, authorization boundary and
    workflow contract validate them again before any render is prepared.
    """

    dataset_path: Optional[str] = Field(default=None, max_length=4096)
    source_paths: list[str] = Field(default_factory=list, max_length=32)
    selected_paths: list[str] = Field(default_factory=list, max_length=200)
    reference_build: str = Field(default="hg38", max_length=80)
    file_overrides: Dict[str, Dict[str, str]] = Field(default_factory=dict)
    pairing: Optional[ChatPairing] = None


class ChatBody(BaseModel):
    message: str = Field(min_length=1)
    language: Literal["zh-CN", "en"] = "zh-CN"
    provider: Optional[str] = None
    workspace_context: Dict[str, Any] = Field(default_factory=dict)
    dataset_selection: Optional[ChatDatasetSelection] = None
    confirm_scientific_change: bool = False
    render: bool = True


class PlannerConfigBody(BaseModel):
    provider: Literal["openai", "deepseek"]
    api_key: SecretStr
    model: Optional[str] = Field(default=None, max_length=120)


class DatasetScanBody(BaseModel):
    session_id: Optional[str] = None
    path: str = Field(min_length=1)
    source_paths: list[str] = Field(default_factory=list)
    gene: Optional[str] = Field(default=None, max_length=120)
    reference_build: str = "hg38"
    selected_paths: Optional[list[str]] = None
    file_overrides: Dict[str, Dict[str, str]] = Field(default_factory=dict)
    refresh: bool = False


class DatasetAuthorizeBody(BaseModel):
    session_id: Optional[str] = None
    path: str = Field(min_length=1)


class DatasetSessionBody(DatasetScanBody):
    session_id: str = Field(min_length=1)
    figure_type: str = "hic_triangle"
    window: int = Field(default=500_000, ge=1_000, le=100_000_000)
    resolution: Optional[int] = Field(default=None, gt=0)
    workflow_bindings: list[Dict[str, Any]] = Field(default_factory=list)
    pairings_confirmed: bool = False
    render: bool = True
    preview_only: bool = False


def _archived_region_reply(figure_type, language="zh-CN"):
    alternative = ARCHIVED_REGION_TYPES[figure_type]
    if language == "en":
        return (f"Differential region plots are temporarily unavailable. "
                f"Use {alternative} for a standard comparison without differential event calls.")
    return (f"差异区域图暂未开放。可用“{FIGURE_TYPE_BY_ID[alternative]['label']}”查看普通多样本对比，"
            "该图不会判定差异事件。")


def _unrendered_track_notice(spec):
    """Report visible tracks omitted by matrix-only workflows."""
    if spec.get("figure_type") not in {
        "hic_square", "hic_multi", "compartment", "compartment_multi", "compartment_diff_region",
        "loop_heatmap", "loop_multi", "loop_integrated", "loop_integrated_multi", "loop_diff_region",
    }:
        return {}
    labels = [
        str(layer.get("label") or layer.get("source_id") or layer["kind"])
        for panel in spec.get("panels", []) if panel.get("visible", True)
        for layer in panel.get("layers", []) if layer.get("visible", True)
        and layer.get("kind") in {"genes", "intervals", "bigwig"}
    ]
    if not labels:
        return {}
    return {
        "unrendered_track_count": len(labels),
        "unrendered_track_labels": labels,
        "track_renderer_note": "该图不显示以下轨道：" + "、".join(labels) + "。需要同时显示时，请选择 Hi-C 多组学整合图。",
    }


class WorkspaceService:
    """Application service joining sessions, intent parsing, and render jobs."""

    def __init__(self, project_root: Path, runtime_root: Path):
        self.project_root = project_root.resolve()
        self.runtime_root = runtime_root.resolve()
        self.session_root = self.runtime_root / "sessions"
        self.artifact_root = self.runtime_root / "artifacts"
        self.upload_root = Path(
            os.environ.get("CFIZZ_AGENT_UPLOAD_ROOT", self.runtime_root / "uploads")
        ).expanduser().resolve()
        self.upload_root.mkdir(parents=True, exist_ok=True)
        try:
            self.max_upload_file_bytes = int(
                os.environ.get("CFIZZ_AGENT_MAX_UPLOAD_FILE_BYTES", DEFAULT_MAX_UPLOAD_FILE_BYTES)
            )
        except ValueError:
            self.max_upload_file_bytes = DEFAULT_MAX_UPLOAD_FILE_BYTES
        self.max_upload_file_bytes = max(MAX_UPLOAD_CHUNK_BYTES, self.max_upload_file_bytes)
        self.store = FileFigureSessionStore(str(self.session_root))
        configured_roots = os.environ.get("CFIZZ_AGENT_DATA_ROOTS")
        # Region-sized reference tracks are generated inside the private runtime
        # directory.  Treat that directory as an internal trusted data root so
        # the normal FigureSpec path validator can render them.
        data_roots = [
            str(self.project_root),
            str(self.runtime_root),
            str(self.upload_root),
            str(DEMO_DATA_ROOT),
            str(RESOURCE_ROOT),
        ]
        if configured_roots:
            data_roots.extend(item for item in configured_roots.split(os.pathsep) if item)
        self.inspector = DataInspector(data_roots)
        self.references = ReferenceRegistry(self.project_root, self.runtime_root / "reference_cache")
        self.validator = FigureSpecValidator(self.inspector)
        self.planner_registry = build_planner_registry_from_env()
        self.sessions: Dict[str, FigureSession] = {}
        self.creation_receipts = {}
        self.pending_actions: Dict[str, Dict[str, Any]] = {}
        self.dialogue_history: Dict[str, list[Dict[str, str]]] = {}
        self._lock = threading.RLock()
        self._dataset_scan_cache: OrderedDict[tuple[Any, ...], DatasetScan] = OrderedDict()
        self._dataset_scan_inflight: Dict[tuple[Any, ...], threading.Event] = {}
        self._dataset_scan_cache_lock = threading.RLock()
        self._dataset_scan_generation = 0
        self._dataset_scan_cache_limit = 32
        self.jobs = RenderJobManager(self._render, max_workers=1)

    def scan_dataset_sources(
        self,
        primary_path: str,
        source_paths: Optional[list[str]] = None,
        *,
        gene: Optional[str] = None,
        selected_paths: Optional[list[str]] = None,
        build: str = "hg38",
        file_overrides: Optional[Dict[str, Dict[str, str]]] = None,
        refresh: bool = False,
    ) -> DatasetScan:
        """Scan roots once and share the result across previews and builds.

        The browser first scans each imported source, then asks for viewport
        previews and finally creates a session.  Those requests previously
        reopened every BigWig/mcool and sampled every text file.  This bounded
        cache, plus single-flight coordination for identical concurrent
        requests, makes all later steps reuse the authoritative first scan.
        """
        roots = _dataset_source_paths(primary_path, source_paths)
        if refresh:
            self.invalidate_dataset_scan_cache(roots)
        root_key = tuple(self._dataset_scan_root_key(path) for path in roots)
        overrides_key = json.dumps(
            file_overrides or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )

        while True:
            with self._dataset_scan_cache_lock:
                generation = self._dataset_scan_generation
                key = (
                    generation,
                    root_key,
                    str(build or "hg38").strip().casefold(),
                    overrides_key,
                )
                cached = self._dataset_scan_cache.get(key)
                if cached is not None:
                    self._dataset_scan_cache.move_to_end(key)
                    break
                pending = self._dataset_scan_inflight.get(key)
                if pending is None:
                    pending = threading.Event()
                    self._dataset_scan_inflight[key] = pending
                    owner = True
                else:
                    owner = False
            if owner:
                break
            pending.wait()

        if cached is not None:
            return resolve_dataset_query(cached, self.references, gene, build, selected_paths=selected_paths)

        try:
            scan = _scan_dataset_sources(
                roots[0],
                roots[1:],
                self.inspector,
                self.references,
                gene=None,
                build=build,
                file_overrides=file_overrides,
            )
        except Exception:
            with self._dataset_scan_cache_lock:
                self._dataset_scan_inflight.pop(key, None)
                pending.set()
            raise

        with self._dataset_scan_cache_lock:
            if generation == self._dataset_scan_generation:
                self._dataset_scan_cache[key] = scan
                self._dataset_scan_cache.move_to_end(key)
                while len(self._dataset_scan_cache) > self._dataset_scan_cache_limit:
                    self._dataset_scan_cache.popitem(last=False)
            self._dataset_scan_inflight.pop(key, None)
            pending.set()
        return resolve_dataset_query(scan, self.references, gene, build, selected_paths=selected_paths)

    def invalidate_dataset_scan_cache(self, roots: Optional[list[str]] = None) -> None:
        """Invalidate scans after an explicit refresh or a completed upload."""
        with self._dataset_scan_cache_lock:
            self._dataset_scan_generation += 1
            self._dataset_scan_cache.clear()
        for root in roots or []:
            self.inspector.invalidate_cache(root)

    def _dataset_scan_root_key(self, raw_path: str) -> str:
        candidate = self.inspector.platform_path(raw_path).expanduser()
        if not candidate.is_absolute():
            candidate = self.project_root / candidate
        try:
            candidate = candidate.resolve()
        except OSError:
            candidate = candidate.absolute()
        return str(candidate).replace("\\", "/").rstrip("/").casefold()

    def create(self, session_id: str, spec: Dict[str, Any], replace: bool = False) -> FigureSession:
        with self._lock:
            if not replace and (session_id in self.sessions or (self.session_root / f"{session_id}.json").exists()):
                raise ValueError(f"会话 {session_id!r} 已存在。")
            session = FigureSession(session_id, spec, validator=self.validator)
            self.sessions[session_id] = session
            self.store.save(session)
            self.pending_actions.pop(session_id, None)
            self.creation_receipts.pop(session_id, None)
            return session

    def get(self, session_id: str) -> FigureSession:
        with self._lock:
            if session_id not in self.sessions:
                self.sessions[session_id] = self.store.load(session_id, validator=self.validator)
            session = self.sessions[session_id]
            self._restore_session_data_roots(session)
            return session

    def save(self, session: FigureSession) -> None:
        self.store.save(session)
        # A pending choice belongs to the revision that asked the question.
        self.pending_actions.pop(session.session_id, None)
        self.creation_receipts.pop(session.session_id, None)

    def submit_render(self, session: FigureSession, *, layout_edit: bool = False):
        figure_type = session.current_spec.get("figure_type")
        if figure_type in ARCHIVED_REGION_TYPES:
            raise HTTPException(410, _archived_region_reply(figure_type))
        self._restore_session_data_roots(session)
        return self.jobs.submit(session.session_id, session.current.version_id, session.current_spec, layout_edit=layout_edit)

    def _restore_session_data_roots(self, session: FigureSession) -> None:
        """Re-authorize existing source directories from a persisted session.

        Browser-authorized directories are process-local.  A service restart
        must not make an otherwise valid saved figure impossible to render.
        Only parents of files that still exist are restored.
        """
        for source in session.current_spec.get("data_sources", []):
            raw_path = source.get("path") if isinstance(source, dict) else None
            if not raw_path:
                continue
            candidate = self.inspector.platform_path(str(raw_path)).expanduser()
            if not candidate.is_absolute():
                candidate = self.project_root / candidate
            try:
                resolved = candidate.resolve()
                if resolved.is_file():
                    self.inspector.authorize_root(str(resolved.parent))
            except (OSError, PermissionError, ValueError):
                # The validator will report a precise missing/unreadable file
                # error later; root restoration itself is best-effort.
                continue

    def _render(
        self,
        session_id: str,
        version_id: str,
        spec: Dict[str, Any],
        *,
        progress_callback=None,
        cancel_event: Optional[threading.Event] = None,
    ) -> RenderOutcome:
        """Render one figure in an isolated, cancellable child process."""
        cancel_event = cancel_event or threading.Event()
        token = uuid.uuid4().hex
        output_dir = self.artifact_root / session_id / version_id
        output_dir.parent.mkdir(parents=True, exist_ok=True)
        staging_dir = output_dir.parent / f".render-{token}"
        task_dir = self.runtime_root / "render_jobs" / token
        task_dir.mkdir(parents=True, exist_ok=True)
        request_path = task_dir / "request.json"
        result_path = task_dir / "result.json"
        progress_path = task_dir / "progress.json"
        log_path = task_dir / "worker.log"
        render_spec = deepcopy(spec)
        formats = render_spec.setdefault("export", {}).setdefault("formats", ["svg", "png", "pdf"])
        request_path.write_text(
            json.dumps(
                {
                    "spec": render_spec,
                    "output_dir": str(staging_dir),
                    "oe_cache_root": str(self.runtime_root / "cache" / "compartment"),
                    "allowed_roots": [str(path) for path in self.inspector.allowed_roots],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        command = [
            sys.executable,
            "-m",
            "cfizz.agent.render_worker",
            str(request_path),
            str(result_path),
            str(progress_path),
        ]
        process_options: Dict[str, Any] = {}
        if os.name == "nt":
            process_options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            process_options["start_new_session"] = True
        process: Optional[subprocess.Popen] = None
        progress_mtime = -1
        try:
            if progress_callback:
                progress_callback("starting_worker", 3)
            with log_path.open("w", encoding="utf-8") as log_handle:
                process = subprocess.Popen(
                    command,
                    cwd=str(self.project_root),
                    stdout=log_handle,
                    stderr=subprocess.STDOUT,
                    **process_options,
                )
                while process.poll() is None:
                    if cancel_event.is_set():
                        self._terminate_render_process(process)
                        return RenderOutcome(False, [], None)
                    try:
                        current_mtime = progress_path.stat().st_mtime_ns
                        if current_mtime != progress_mtime:
                            progress_mtime = current_mtime
                            progress = json.loads(progress_path.read_text(encoding="utf-8"))
                            if progress_callback:
                                progress_callback(
                                    str(progress.get("stage") or "reading_and_rendering"),
                                    int(progress.get("progress") or 0),
                                )
                    except (FileNotFoundError, json.JSONDecodeError, OSError, TypeError, ValueError):
                        pass
                    cancel_event.wait(0.25)

            if cancel_event.is_set():
                return RenderOutcome(False, [], None)
            if not result_path.exists():
                detail = self._render_log_tail(log_path)
                return RenderOutcome(
                    False,
                    [],
                    f"绘图子进程异常退出（代码 {process.returncode}）。{detail}".strip(),
                )
            result = json.loads(result_path.read_text(encoding="utf-8"))
            if not result.get("success"):
                return RenderOutcome(False, [], str(result.get("error") or "绘图失败。"))

            if (spec.get("figure_type") in {"tad_insulation", "tad_multi"}
                    and result.get("entrypoint") != FIGURE_TYPE_BY_ID[spec["figure_type"]]["entrypoint"]):
                return RenderOutcome(False, [], "TAD insulation renderer mismatch. No files were published.")
            staged_artifacts = [Path(path).resolve() for path in result.get("artifacts", [])]
            staging_root = staging_dir.resolve()
            relative_artifacts: list[Path] = []
            for artifact in staged_artifacts:
                try:
                    relative = artifact.relative_to(staging_root)
                    if artifact.suffix.lower()[1:] in formats and artifact.is_file() and artifact.stat().st_size:
                        relative_artifacts.append(relative)
                except ValueError:
                    return RenderOutcome(False, [], "绘图子进程返回了不在临时产物目录中的文件。")
            missing = set(formats) - {path.suffix.lower()[1:] for path in relative_artifacts}
            if missing:
                return RenderOutcome(False, [], "缺少导出文件：" + ", ".join(sorted(missing)))
            # Some CFIZZ workflows always emit three formats in staging.
            for path in staging_dir.rglob("*"):
                suffix = path.suffix.lower()[1:]
                if suffix in {"svg", "png", "pdf"} and suffix not in formats and path.is_file():
                    path.unlink()
            if progress_callback:
                progress_callback("publishing_artifacts", 98)
            (staging_dir / "render_manifest.json").write_text(
                json.dumps({
                    "session_id": session_id,
                    "version_id": version_id,
                    "spec_hash": spec_digest(spec),
                    "figure_type": spec.get("figure_type"),
                    "entrypoint": result.get("entrypoint"),
                    "renderer": result.get("renderer"),
                    "resolution": result.get("resolution"),
                    "tad_parameters": result.get("tad_parameters", {}),
                    "comparison": spec.get("metadata", {}).get("comparison"),
                    **_unrendered_track_notice(spec),
                    "formats": formats,
                    "preserve_canvas": bool(render_spec["export"].get("preserve_canvas", False))
                    and result.get("entrypoint") in {"cfizz.api.quick_plot_integrated", "cfizz.api.plot_track_files"},
                    "oe_cache": result.get("oe_cache", []),
                    "axis_ranges": result.get("axis_ranges", {}),
                    "source_labels": [
                        source.get("sample") or source.get("label") or Path(str(source.get("path") or "")).name
                        for source in spec.get("data_sources", []) if isinstance(source, dict)
                    ],
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            with self._lock:
                session = self.sessions.get(session_id)
                if session is not None and not session.version_matches(version_id, spec):
                    return RenderOutcome(False, [], "Figure revision was replaced. No files were published.")
                self._publish_staged_render(staging_dir, output_dir, token)
            artifacts = [str((output_dir / relative).resolve()) for relative in relative_artifacts]
            return RenderOutcome(True, artifacts, None, warnings=result.get("warnings", []), oe_cache=result.get("oe_cache", []),
                                 axis_ranges=result.get("axis_ranges", {}), resolution=result.get("resolution"))
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            if cancel_event.is_set():
                return RenderOutcome(False, [], None)
            return RenderOutcome(False, [], f"绘图任务失败：{exc}")
        finally:
            if process is not None and process.poll() is None:
                self._terminate_render_process(process)
            if staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)
            shutil.rmtree(task_dir, ignore_errors=True)

    @staticmethod
    def _terminate_render_process(process: subprocess.Popen) -> None:
        """Terminate the worker and any analysis subprocesses it created."""
        if process.poll() is not None:
            return
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                    timeout=5,
                )
            else:
                os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            try:
                if os.name == "nt":
                    process.kill()
                else:
                    os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                pass

    @staticmethod
    def _render_log_tail(log_path: Path) -> str:
        try:
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return ""
        return " ".join(lines[-3:])[-1000:]

    @staticmethod
    def _publish_staged_render(staging_dir: Path, output_dir: Path, token: str) -> None:
        """Replace a version only after every staged artifact is complete."""
        backup_dir = output_dir.parent / f".previous-{token}"
        had_previous = output_dir.exists()
        if had_previous:
            output_dir.replace(backup_dir)
        try:
            staging_dir.replace(output_dir)
        except Exception:
            if had_previous and backup_dir.exists() and not output_dir.exists():
                backup_dir.replace(output_dir)
            raise
        finally:
            if backup_dir.exists():
                shutil.rmtree(backup_dir, ignore_errors=True)

    def artifact_url(self, path: str) -> str:
        resolved = Path(path).resolve()
        try:
            relative = resolved.relative_to(self.artifact_root)
        except ValueError as exc:
            raise ValueError("渲染产物不在服务目录中。") from exc
        return "/artifacts/" + relative.as_posix()

    def session_payload(self, session: FigureSession) -> Dict[str, Any]:
        spec = session.current_spec
        notice = _unrendered_track_notice(spec)
        if notice:
            spec.setdefault("metadata", {}).update(notice)
        elif supports_integrated_tracks(spec.get("figure_type")):
            for key in ("unrendered_track_count", "unrendered_track_labels", "track_renderer_note"):
                spec.get("metadata", {}).pop(key, None)
        archive = {}
        if spec.get("figure_type") in ARCHIVED_REGION_TYPES:
            directory = self.artifact_root / session.session_id / session.current.version_id
            archive["archived_artifact_urls"] = []
            if not self.render_evidence(session)["manifest_mismatch"]:
                archive["archived_artifact_urls"] = [
                    self.artifact_url(str(path)) for path in directory.rglob("*")
                    if path.suffix.lower() in {".png", ".svg", ".pdf"} and path.is_file() and path.stat().st_size
                ]
        return {
            **archive,
            "session_id": session.session_id,
            "version_id": session.current.version_id,
            "spec_hash": spec_digest(session.current.spec),
            "spec": spec,
            "history": session.history(),
            "can_undo": session.can_undo,
            "can_redo": session.can_redo,
        }

    def render_evidence(self, session: FigureSession) -> Dict[str, Any]:
        """Describe the files and latest job for the current revision."""
        version_id = session.current.version_id
        artifact_dir = self.artifact_root / session.session_id / version_id
        saved = {path.suffix.lower() for path in artifact_dir.rglob("*")
                 if path.suffix.lower() in {".png", ".svg", ".pdf"} and path.is_file() and path.stat().st_size}
        manifest_path = artifact_dir / "render_manifest.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            manifest = {}
        if not isinstance(manifest, dict):
            manifest = {}
        figure_type = session.current_spec.get("figure_type")
        mismatch = any(
            manifest.get(key) not in (None, expected)
            for key, expected in (("session_id", session.session_id), ("version_id", version_id),
                                  ("figure_type", figure_type))
        )
        if "spec_hash" in manifest:
            mismatch |= manifest["spec_hash"] != spec_digest(session.current.spec)
        if figure_type == "tad_insulation" and manifest:
            mismatch |= manifest.get("entrypoint") != FIGURE_TYPE_BY_ID[figure_type]["entrypoint"]
        source_labels = manifest.get("source_labels")
        if not isinstance(source_labels, list):
            source_labels = []
        renderer = manifest.get("renderer")
        callable_name = renderer.get("callable") if isinstance(renderer, dict) else None
        job = self.jobs.latest_for_session(session.session_id, version_id)
        if job and job.spec_hash and job.spec_hash != spec_digest(session.current.spec):
            job = None
        return {
            "version_id": version_id,
            "figure_type": session.current_spec.get("figure_type"),
            "png_exists": ".png" in saved and not mismatch,
            "formats": [] if mismatch else [fmt for fmt in ("PNG", "SVG", "PDF") if "." + fmt.lower() in saved],
            "manifest_mismatch": mismatch,
            "entrypoint": callable_name or manifest.get("entrypoint"),
            "source_labels": source_labels,
            "job_status": job.status if job else None,
            "job_error": job.error if job else None,
        }

    def remember_dialogue(self, session_id: str, user_message: str, assistant_reply: str) -> None:
        history = self.dialogue_history.setdefault(session_id, [])
        history.extend([
            {"role": "user", "content": user_message},
            {"role": "assistant", "content": assistant_reply},
        ])
        # Keep enough turns for follow-ups such as “use both of those files”
        # without sending an unbounded transcript to an external planner.
        del history[:-40]


def create_app(project_root: Optional[str] = None, runtime_root: Optional[str] = None) -> FastAPI:
    # In a source checkout the repository root is three levels above this
    # module.  In a wheel that path is site-packages, which is not writable
    # and must not become the default data/runtime directory.  The CLI sets
    # these environment variables explicitly; the fallback also makes
    # ``python -m`` and programmatic use safe after installation.
    checkout_root = Path(__file__).resolve().parents[3]
    default_root = os.environ.get("CFIZZ_AGENT_PROJECT_ROOT")
    if not default_root:
        default_root = str(checkout_root if (checkout_root / "pyproject.toml").is_file() else Path.cwd())
    root = Path(project_root or default_root)
    runtime = Path(runtime_root or os.environ.get("CFIZZ_AGENT_RUNTIME", root / "agent_runtime"))
    static_root = Path(__file__).resolve().parent / "static"
    runtime.mkdir(parents=True, exist_ok=True)
    (runtime / "artifacts").mkdir(parents=True, exist_ok=True)

    service = WorkspaceService(root, runtime)

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        yield
        service.jobs.shutdown(wait=False)

    app = FastAPI(title="CFIZZ Agent", version=__version__, lifespan=lifespan)
    app.state.workspace = service

    usage = UsageRecorder(runtime)

    def record_operation(kind):
        def decorate(endpoint):
            @wraps(endpoint)
            async def tracked(*args, **kwargs):
                # Internal preview calls belong to the outer chat turn.
                if current_turn() is not None:
                    return await endpoint(*args, **kwargs)
                body = kwargs.get("body")
                if getattr(body, "preview_only", False):
                    return await endpoint(*args, **kwargs)
                sid = kwargs.get("session_id") or getattr(body, "session_id", None) or ""
                if kind == "upload" and kwargs.get("request"):
                    sid = kwargs["request"].headers.get("x-session-id", "")
                if kind == "cancel":
                    try:
                        sid = service.jobs.get(kwargs["job_id"]).session_id
                    except KeyError:
                        pass
                session = service.sessions.get(sid)
                version = session.current.version_id if session else None
                with usage_turn_context(usage, sid, kind, version, getattr(body, "message", None)) as turn:
                    result = await endpoint(*args, **kwargs)
                    if isinstance(result, dict):
                        intent = result.get("intent") or {}
                        job = result.get("job") or {}
                        turn.update(version_after=result.get("version_id", turn["version_before"]),
                                    job_id=job.get("job_id", result.get("job_id")),
                                    intent_action=intent.get("action", kind), reply=intent.get("reply"),
                                    planner_final=intent.get("planner", "local"))
                if kind == "chat_edit" and isinstance(result, dict):
                    result["usage"] = {k: v for k, v in turn.items() if k not in ("message", "reply")}
                return result
            return tracked
        return decorate

    @app.get("/api/sessions/{session_id}/usage")
    def session_usage(session_id: str):
        turns, bad_turns = usage.read("turns", session_id)
        attempts, bad_calls = usage.read("attempts", session_id)
        return dict(session_id=session_id, turns=turns, attempts=attempts, totals=aggregate(turns),
                    by_model=grouped(turns, "model"), skipped_lines=bad_turns + bad_calls)

    @app.get("/api/usage/summary")
    def usage_summary(session_id: Optional[str] = None, provider: Optional[str] = None,
                      start: Optional[str] = Query(None, alias="from"), to: Optional[str] = None):
        rows, bad = usage.read("turns", session_id, start, to, provider)
        return dict(totals=aggregate(rows), skipped_lines=bad,
                    **{"by_" + field: grouped(rows, field)
                       for field in ("session_id", "date", "model", "provider", "operation_kind")})

    @app.get("/api/usage/export.csv")
    def usage_export(session_id: Optional[str] = None, provider: Optional[str] = None,
                     start: Optional[str] = Query(None, alias="from"), to: Optional[str] = None):
        rows, _ = usage.read("turns", session_id, start, to, provider)
        return Response(export_csv(rows), media_type="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="token-usage.csv"'})

    @app.middleware("http")
    async def localize_api_diagnostics(request: Request, call_next):
        response = await call_next(request)
        if (
            request.url.path.startswith("/api/")
            and request.headers.get("accept-language", "").lower().startswith("en")
            and response.headers.get("content-type", "").startswith("application/json")
        ):
            from .diagnostics import localize_diagnostics
            body = b"".join([chunk async for chunk in response.body_iterator])
            payload = localize_diagnostics(json.loads(body), translate_text=False)
            if isinstance(payload, dict) and isinstance(payload.get("spec"), dict):
                metadata = payload["spec"].get("metadata", {})
                if metadata.get("unrendered_track_labels"):
                    labels = ", ".join(metadata["unrendered_track_labels"])
                    metadata["track_renderer_note"] = (
                        f"This figure omits {labels}. Choose Integrated Hi-C multi-omics view to include these tracks."
                    )
            if isinstance(payload, dict) and isinstance(payload.get("history"), list):
                for row in payload["history"]:
                    if isinstance(row, dict) and "summary_i18n" in row:
                        row["summary"] = row["summary_i18n"]["en"]
            headers = dict(response.headers)
            headers.pop("content-length", None)
            return JSONResponse(payload, status_code=response.status_code, headers=headers, background=response.background)
        return response

    @app.exception_handler(HTTPException)
    async def localized_http_error(request: Request, exc: HTTPException):
        detail = exc.detail
        if request.headers.get("accept-language", "").lower().startswith("en"):
            from .diagnostics import localize_diagnostics
            detail = localize_diagnostics(detail)
        return JSONResponse(status_code=exc.status_code, content={"detail": detail}, headers=exc.headers)
    @app.get("/", include_in_schema=False)
    async def index():
        return HTMLResponse((static_root / "index.html").read_text(encoding="utf-8"))

    @app.get("/assets/{asset_name}", include_in_schema=False)
    async def asset(asset_name: str):
        allowed = {
            "app.css": "text/css; charset=utf-8",
            "app.js": "text/javascript; charset=utf-8",
            "cfizz-brand-mark.png": "image/png",
        }
        if asset_name not in allowed:
            raise HTTPException(404, "找不到静态资源。")
        return Response((static_root / asset_name).read_bytes(), media_type=allowed[asset_name])

    @app.get("/artifacts/{artifact_path:path}", include_in_schema=False)
    async def artifact(artifact_path: str, download: bool = False):
        resolved = (service.artifact_root / artifact_path).resolve()
        try:
            resolved.relative_to(service.artifact_root)
        except ValueError as exc:
            raise HTTPException(404, "找不到渲染产物。") from exc
        if not resolved.is_file() or resolved.suffix.lower() not in {".png", ".svg", ".pdf"}:
            raise HTTPException(404, "找不到渲染产物。")
        if resolved.stat().st_size > 100 * 1024 * 1024:
            raise HTTPException(413, "该产物过大，请通过文件系统直接导出。")
        media_type = {".png": "image/png", ".svg": "image/svg+xml", ".pdf": "application/pdf"}[resolved.suffix.lower()]
        parts = resolved.relative_to(service.artifact_root).parts
        if download and len(parts) >= 3:
            with usage_turn_context(usage, parts[0], "export", parts[1]) as turn:
                turn["intent_action"] = resolved.suffix[1:].lower()
                return Response(resolved.read_bytes(), media_type=media_type)
        return Response(resolved.read_bytes(), media_type=media_type)

    @app.get("/api/health")
    async def health():
        return {"status": "ok", "service": "cfizz-agent", "version": __version__, "api_revision": API_REVISION}

    @app.get("/api/planner")
    async def planner_status():
        return service.planner_registry.default.status()

    @app.get("/api/planners")
    async def planner_catalog():
        return service.planner_registry.status()

    @app.post("/api/planners/configure")
    async def configure_planner(body: PlannerConfigBody):
        try:
            service.planner_registry.configure_runtime(
                provider=body.provider,
                api_key=body.api_key.get_secret_value(),
                model=body.model,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {
            "message": f"{service.planner_registry.LABELS[body.provider]} 已在当前服务进程中启用。",
            **service.planner_registry.status(),
        }

    @app.delete("/api/planners/{provider}")
    async def remove_planner(provider: str):
        try:
            service.planner_registry.remove_runtime(provider)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"message": "API 配置已从内存中移除。", **service.planner_registry.status()}

    @app.get("/api/figure-types")
    async def figure_types(language: Literal["zh-CN", "en"] = "zh-CN"):
        return {"figure_types": figure_type_catalog(language), "functions": function_catalog()}

    @app.get("/api/visualization-parameters")
    async def visualization_parameters(figure_type: Optional[str] = None):
        """Describe supported controls without requiring an active session."""
        try:
            catalog = visualization_parameter_catalog(figure_type)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"figure_types": catalog}

    @app.get("/api/references")
    async def references():
        return {"references": service.references.catalog()}

    @app.post("/api/datasets/scan")
    @record_operation("scan")
    async def scan_data_directory(body: DatasetScanBody):
        try:
            scan = await run_in_threadpool(
                service.scan_dataset_sources,
                body.path,
                body.source_paths,
                gene=body.gene,
                selected_paths=body.selected_paths,
                build=body.reference_build,
                file_overrides=body.file_overrides,
                refresh=body.refresh,
            )
        except (OSError, PermissionError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        return scan.to_dict()

    @app.post("/api/datasets/authorize")
    @record_operation("authorize")
    async def authorize_data_directory(body: DatasetAuthorizeBody):
        try:
            requested = service.inspector.platform_path(body.path).expanduser()
            authorized = service.inspector.authorize_root(str(requested.parent if requested.is_file() else requested))
        except (OSError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"authorized_root": str(authorized), "message": "目录已授权给当前服务进程，可重新扫描。"}

    @app.post("/api/datasets/upload")
    @record_operation("upload")
    async def upload_dataset_file(request: Request):
        """Save a browser-selected companion file into the scanned data folder.

        Uploads are intentionally scoped to an already authorized directory:
        the user must scan/load that directory first.  Files are streamed to a
        temporary sibling and atomically replaced, so a failed upload cannot
        leave a partial TSV/BED/BigWig that the workflow might discover.
        """
        # Browsers encode non-ASCII names before putting them in the custom
        # header; decode once, then strip any path components defensively.
        filename = Path(unquote(request.headers.get("x-filename", ""))).name.strip()
        target_raw = unquote(request.headers.get("x-target-path", "")).strip()
        if not filename or filename in {".", ".."}:
            raise HTTPException(422, "上传文件名不能为空。")
        if Path(filename).suffix.lower() not in DATASET_UPLOAD_SUFFIXES:
            raise HTTPException(422, "暂不支持该文件类型；请上传 cool、mcool、BigWig、GTF、BED、BEDPE、TSV、TXT 或 NPY。")
        if not target_raw:
            raise HTTPException(422, "请先扫描数据目录，再上传补充文件。")
        target = service.inspector.platform_path(target_raw).expanduser()
        if not target.is_absolute():
            target = service.project_root / target
        target = target.resolve()
        if target.exists() and target.is_file():
            parent = target.parent
        elif target.exists() and target.is_dir():
            parent = target
        else:
            raise HTTPException(422, "上传目标目录不存在；请先扫描一个已存在的数据目录。")
        try:
            parent = service.inspector.resolve_path(str(parent))
        except (OSError, PermissionError) as exc:
            raise HTTPException(403, str(exc)) from exc

        destination = (parent / filename).resolve()
        try:
            destination.relative_to(parent)
        except ValueError as exc:  # defensive, Path(filename).name already strips traversal
            raise HTTPException(422, "上传文件名无效。") from exc
        temporary = parent / f".{filename}.upload-{uuid.uuid4().hex}.tmp"
        maximum_bytes = 2 * 1024 * 1024 * 1024
        written = 0
        try:
            with temporary.open("wb") as handle:
                async for chunk in request.stream():
                    written += len(chunk)
                    if written > maximum_bytes:
                        raise HTTPException(413, "上传文件超过 2 GiB 限制。")
                    handle.write(chunk)
            os.replace(temporary, destination)
            service.invalidate_dataset_scan_cache([str(parent)])
        except HTTPException:
            temporary.unlink(missing_ok=True)
            raise
        except OSError as exc:
            temporary.unlink(missing_ok=True)
            raise HTTPException(422, f"保存上传文件失败：{exc}") from exc
        return {"path": str(destination), "filename": filename, "size_bytes": written, "message": "补充文件已上传，可重新扫描目录。"}

    @app.post("/api/datasets/uploads/{session_id}/{upload_id}/files")
    async def upload_local_dataset_chunk(session_id: str, upload_id: str, request: Request):
        """Receive one resumable browser-upload chunk inside a private batch.

        The browser sends files sequentially in small raw-body requests.  A
        server-controlled session/batch root preserves folder structure while
        preventing absolute paths, traversal, unsupported file types, and
        writes outside the configured upload directory.
        """
        relative_raw = unquote(request.headers.get("x-relative-path", "")).strip()
        try:
            batch_root, destination = _local_upload_destination(
                service, session_id, upload_id, relative_raw
            )
            file_size = _upload_header_integer(request, "x-file-size", minimum=0)
            offset = _upload_header_integer(request, "x-chunk-offset", minimum=0)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if file_size > service.max_upload_file_bytes:
            limit_gib = service.max_upload_file_bytes / (1024 ** 3)
            raise HTTPException(413, f"单个上传文件不能超过 {limit_gib:g} GiB。")
        if offset > file_size:
            raise HTTPException(422, "上传分块偏移超过文件大小。")
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                announced_chunk_size = int(content_length)
            except ValueError as exc:
                raise HTTPException(422, "上传分块大小无效。") from exc
            if announced_chunk_size > MAX_UPLOAD_CHUNK_BYTES:
                raise HTTPException(413, "单个上传分块不能超过 64 MiB。")
            if offset + announced_chunk_size > file_size:
                raise HTTPException(422, "上传分块超出声明的文件大小。")

        batch_root.mkdir(parents=True, exist_ok=True)
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            destination.parent.resolve().relative_to(batch_root.resolve())
        except ValueError as exc:
            raise HTTPException(422, "上传路径超出当前批次目录。") from exc

        partial = destination.with_name(f".{destination.name}.cfizz-upload-part")
        if destination.exists():
            if destination.is_file() and destination.stat().st_size == file_size:
                return {
                    "path": str(destination), "relative_path": relative_raw,
                    "received_bytes": file_size, "size_bytes": file_size,
                    "complete": True,
                }
            raise HTTPException(409, "同名文件已经存在且大小不同，请重新选择文件。")

        existing_size = partial.stat().st_size if partial.exists() else 0
        if existing_size < offset:
            raise HTTPException(409, f"上传分块不连续；服务器已有 {existing_size} 字节，请从该位置继续。")
        free_bytes = shutil.disk_usage(service.upload_root).free
        reserve_bytes = 256 * 1024 * 1024
        required_bytes = file_size - offset
        if free_bytes < required_bytes + reserve_bytes:
            raise HTTPException(507, "服务器磁盘空间不足，无法继续上传。")

        written = 0
        try:
            mode = "r+b" if partial.exists() else "w+b"
            with partial.open(mode) as handle:
                handle.seek(offset)
                handle.truncate(offset)
                async for chunk in request.stream():
                    written += len(chunk)
                    if written > MAX_UPLOAD_CHUNK_BYTES:
                        raise HTTPException(413, "单个上传分块不能超过 64 MiB。")
                    if offset + written > file_size:
                        raise HTTPException(422, "上传数据超过声明的文件大小。")
                    handle.write(chunk)
                handle.flush()
                os.fsync(handle.fileno())
        except HTTPException:
            if partial.exists():
                with partial.open("r+b") as handle:
                    handle.truncate(offset)
            raise
        except OSError as exc:
            if partial.exists():
                with partial.open("r+b") as handle:
                    handle.truncate(offset)
            raise HTTPException(422, f"保存上传分块失败：{exc}") from exc

        received = offset + written
        complete = received == file_size
        if complete:
            os.replace(partial, destination)
        return {
            "path": str(destination), "relative_path": relative_raw,
            "received_bytes": received, "size_bytes": file_size,
            "complete": complete,
        }

    @app.post("/api/datasets/uploads/{session_id}/{upload_id}/complete")
    @record_operation("upload")
    async def complete_local_dataset_upload(session_id: str, upload_id: str):
        try:
            batch_root = _local_upload_batch_root(service, session_id, upload_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if not batch_root.exists() or not batch_root.is_dir():
            raise HTTPException(404, "找不到本次上传。")
        if any(path.is_file() for path in batch_root.rglob("*.cfizz-upload-part")):
            raise HTTPException(409, "仍有文件尚未上传完成。")
        files = [
            path for path in batch_root.rglob("*")
            if path.is_file() and path.suffix.lower() in DATASET_UPLOAD_SUFFIXES
        ]
        if not files:
            raise HTTPException(422, "没有收到可识别的数据文件。")
        try:
            service.inspector.authorize_root(str(batch_root))
        except (OSError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        service.invalidate_dataset_scan_cache([str(batch_root)])
        return {
            "path": str(batch_root),
            "file_count": len(files),
            "size_bytes": sum(path.stat().st_size for path in files),
            "message": "本机文件已上传，正在扫描数据类型。",
        }

    @app.post("/api/sessions/from-dataset")
    @record_operation("new_figure")
    async def create_from_dataset(body: DatasetSessionBody):
        if body.figure_type in ARCHIVED_REGION_TYPES:
            raise HTTPException(410, _archived_region_reply(body.figure_type))
        try:
            scan = await run_in_threadpool(
                service.scan_dataset_sources,
                body.path,
                body.source_paths,
                gene=body.gene,
                selected_paths=body.selected_paths,
                build=body.reference_build,
                file_overrides=body.file_overrides,
                refresh=body.refresh,
            )
            selected_paths = body.selected_paths
            requires_hic = _workflow_requires_hic(body.figure_type)
            # API callers that omit a selection retain the historical
            # single-sample default: use the first discovered Hi-C file while
            # keeping companion tracks.  The web picker always sends explicit
            # paths, so multi-sample choices there remain user-controlled.
            item = FIGURE_TYPE_BY_ID.get(body.figure_type)
            rule = (item or {}).get("input_cardinality", {}).get("hic")
            if selected_paths is None:
                if requires_hic:
                    hic_files = [file for file in scan.files if file.usable and file.role == "hic"]
                    integrated_type = supports_integrated_tracks(body.figure_type)
                    hic_selection = hic_files[:1] if rule and rule.get("max") == 1 else hic_files
                    # An omitted selection is still a selection.  Only include
                    # roles declared by this figure's contract and source formats
                    # accepted by those roles.  The old fallback appended every
                    # non-Hi-C file, allowing a boundary/insulation TSV to leak
                    # into an ``intervals`` layer and fail in FigureSpec validation.
                    contract = (item or {}).get("input_contract") or {}
                    allowed_roles = {
                        str(role) for role in contract.get("allowed_roles")
                        or (contract.get("roles") or {}).keys()
                    }
                    companions = [
                        file for file in scan.files
                        if file.usable
                        and file.role in allowed_roles
                        and file.role != "hic"
                        and _source_type_supports_role(file.type, file.role)
                    ]
                    selected_paths = [file.path for file in hic_selection]
                    if integrated_type:
                        selected_paths.extend(file.path for file in companions)
                else:
                    # Analysis-only workflows (for example differential TAD,
                    # compartment, and loop result comparisons) do not need a
                    # cooler matrix.  Select only their declared roles and
                    # honour the contract's maximum so an omitted API selection
                    # cannot accidentally turn into a many-file request.
                    selected_paths = _default_workflow_selection_paths(scan, body.figure_type)
            selected_scan = select_dataset_files(scan, selected_paths)
            selected_scan, normalized_bindings = prepare_workflow_selection(
                selected_scan,
                body.figure_type,
                body.workflow_bindings,
                body.pairings_confirmed,
            )
            workflow_resolution = body.resolution
            if body.figure_type == "compartment_multi":
                e1_files = [file for file in selected_scan.files if file.usable and file.role == "compartment"]
                grids = {_feature_grid_resolution(file.path, service.inspector) for file in e1_files}
                if None in grids or len(grids) != 1:
                    raise ValueError("各样本 E1 文件必须具有一致且可识别的网格分辨率。")
                workflow_resolution = grids.pop()
            if not requires_hic:
                # ``scan_dataset`` reports a useful inventory warning when a
                # directory has no matrix.  Once the workflow contract has
                # validated a result-only selection, that warning is no
                # longer an execution error and must not leak into the
                # session's user-facing status.
                selected_scan = replace(
                    selected_scan,
                    missing=[
                        message for message in selected_scan.missing
                        if "cool" not in message.lower() and "mcool" not in message.lower()
                    ],
                )
                spec = build_workflow_spec(
                    selected_scan,
                    body.session_id,
                    body.figure_type,
                    service.references,
                    gene=body.gene,
                    build=body.reference_build,
                    window=body.window,
                    resolution=workflow_resolution,
                )
            else:
                spec = build_integrated_spec(
                    selected_scan,
                    body.session_id,
                    service.references,
                    gene=body.gene,
                    build=body.reference_build,
                    window=body.window,
                    resolution=workflow_resolution,
                )
            if normalized_bindings:
                spec.setdefault("metadata", {})["workflow_bindings"] = normalized_bindings
            if requires_hic and not body.gene:
                _auto_default_viewport(spec, body.figure_type, service.inspector)
            selected_track_count = sum(
                item.usable and item.role in {"signal", "intervals", "gene_annotation"}
                for item in selected_scan.files
            )
            # Keep the user's checked files in the FigureSpec for provenance,
            # but record when the selected official CFIZZ renderer cannot put
            # those tracks in the same figure.  The UI can explain this rather
            # than preventing the underlying Hi-C figure from being created.
            if selected_track_count and not supports_integrated_tracks(body.figure_type):
                metadata = spec.setdefault("metadata", {})
                metadata["unrendered_track_count"] = int(selected_track_count)
                metadata["track_renderer_note"] = (
                    f"{FIGURE_TYPE_BY_ID.get(body.figure_type, {}).get('label', body.figure_type)} 的 CFIZZ 官方接口不带整合轨道面板；"
                    "已按所选图类型生成 Hi-C 图，轨道数据保留在会话中，可切换到 Hi-C 多组学整合图后使用。"
                )
            if body.figure_type == "hic_triangle":
                session = (
                    FigureSession(body.session_id, spec, validator=service.validator)
                    if body.preview_only
                    else service.create(body.session_id, spec, replace=True)
                )
            else:
                # A workflow button may be used immediately after a directory
                # scan, before a triangle session exists.  Build the standard
                # integrated spec first, then resolve the requested catalogue
                # workflow against all sources discovered in that directory.
                if body.figure_type not in READY_FIGURE_TYPE_IDS:
                    raise ValueError("该 CFIZZ 工作流未登记或当前不可执行。")
                session = FigureSession(body.session_id, spec, validator=service.validator)
                intent = IntentResult(
                    "workflow",
                    f"准备执行 CFIZZ 工作流：{FIGURE_TYPE_BY_ID[body.figure_type]['label']}。",
                    {"workflow_request": {
                        "figure_type": body.figure_type,
                        "source_ids": [source.get("id") for source in spec.get("data_sources", [])],
                        "options": {},
                    }},
                    planner="ui:workflow",
                )
                resolved = _resolve_ai_workflow_intent(session, intent)
                if resolved.action != "patch" or not resolved.patch:
                    raise ValueError(resolved.reply)
                session.apply_patch(_augment_compartment_patch(resolved.patch, session.current_spec, service.inspector))
                if not body.preview_only:
                    with service._lock:
                        service.sessions[body.session_id] = session
                        service.save(session)
                        service.pending_actions.pop(body.session_id, None)
        except (OSError, PermissionError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        if body.preview_only:
            return {
                "spec": session.current_spec,
                "dataset_scan": scan.to_dict(),
                "job": None,
                "preview_only": True,
            }
        job = service.submit_render(session).to_dict() if body.render else None
        return {**service.session_payload(session), "dataset_scan": scan.to_dict(), "job": job}

    @app.post("/api/differential-regions")
    @app.post("/api/compartment-regions")
    async def archived_regions():
        raise HTTPException(410, "差异区域图暂未开放。可以使用普通多样本对比查看所选区域。")

    @app.post("/api/sessions/{session_id}/overlays")
    @record_operation("overlays")
    async def add_overlays(session_id: str, body: OverlaySelection):
        session = _session_or_404(service, session_id)
        try:
            patch = await run_in_threadpool(overlay_patch, service.inspector, session.current_spec, body)
            with service._lock:
                if session is not service.get(session_id) or session.current.version_id != body.version_id:
                    raise HTTPException(409, "图形版本已变化，请重新打开标注对话框。")
                job = None
                if patch["operations"]:
                    session.apply_patch(patch)
                    service.save(session)
                    service.pending_actions.pop(session_id, None)
                    if body.render:
                        job = service.submit_render(session).to_dict()
                return {**service.session_payload(session), "job": job}
        except PermissionError as exc:
            raise HTTPException(403, "请先从右侧导入标注文件。") from exc
        except (OSError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/sessions/{session_id}/tracks/from-dataset")
    @record_operation("add_tracks")
    async def add_tracks_from_dataset(session_id: str, body: DatasetScanBody):
        session = _session_or_404(service, session_id)
        current_figure_type = session.current_spec.get("figure_type")
        if not supports_integrated_tracks(current_figure_type):
            item = FIGURE_TYPE_BY_ID.get(str(current_figure_type)) or {}
            raise HTTPException(
                422,
                f"{item.get('label', current_figure_type)} 使用的 CFIZZ 官方接口没有整合轨道面板；"
                "这不是三角形限制。请切换到“Hi-C 多组学整合图”（或支持整合轨道的 TAD 区域图）后再添加轨道。",
            )
        try:
            for source_path in _dataset_source_paths(body.path, body.source_paths):
                resolved = service.inspector.platform_path(source_path).expanduser()
                if resolved.exists() and resolved.is_dir():
                    service.inspector.authorize_root(str(resolved))
            scan = await run_in_threadpool(
                service.scan_dataset_sources,
                body.path,
                body.source_paths,
                gene=body.gene,
                selected_paths=body.selected_paths,
                build=body.reference_build,
                file_overrides=body.file_overrides,
                refresh=body.refresh,
            )
            selected_scan = select_dataset_files(scan, body.selected_paths)
            patch = build_track_patch(selected_scan, session.current_spec, service.inspector, {"signal", "intervals"})
            added = patch.pop("added")
            skipped = patch.pop("skipped_incompatible", [])
            already_present = bool(patch.pop("already_present", False))
            summary = patch.pop("summary", "")
            if patch.get("operations"):
                with service._lock:
                    revision = session.apply_patch(patch)
                    service.save(session)
            else:
                # A repeated selection is an informational no-op.  Do not
                # append an empty revision or turn it into a 422 error.
                revision = session.current
        except (OSError, PermissionError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        job = service.submit_render(session).to_dict() if patch.get("operations") else None
        return {
            **service.session_payload(session), "revision": revision.to_dict(), "dataset_scan": scan.to_dict(),
            "added": added, "skipped_incompatible": skipped, "already_present": already_present,
            "summary": summary, "job": job,
        }

    @app.post("/api/sessions")
    @record_operation("create_session")
    async def create_session(body: CreateSessionBody):
        try:
            session = service.create(body.session_id, body.spec)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return service.session_payload(session)

    @app.post("/api/sessions/demo")
    @record_operation("demo")
    async def create_demo(body: DemoSessionBody):
        try:
            spec = load_demo_spec()
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise HTTPException(500, f"内置 FOXJ1 示例不完整：{exc}") from exc
        session = service.create(body.session_id, spec, replace=True)
        job = service.submit_render(session)
        return {**service.session_payload(session), "job": job.to_dict()}

    @app.post("/api/sessions/blank")
    @record_operation("blank")
    async def create_blank(body: BlankSessionBody):
        """Open chat without inventing a figure or triggering a render.

        The browser can therefore accept a first message such as
        ``/data/case1 画多样本 Hi-C``.  The chat workflow then replaces this
        draft with a validated, data-backed FigureSpec after confirmation.
        """
        try:
            session = service.create(body.session_id, _blank_chat_spec(body.session_id), replace=True)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return service.session_payload(session)

    @app.post("/api/sessions/from-hic")
    @record_operation("new_figure")
    async def create_from_hic(body: FromHicBody):
        try:
            reference = service.references._build(body.reference_build).to_dict()
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if body.figure_type not in DIRECT_FIGURE_TYPE_IDS:
            raise HTTPException(422, "该图类型需要额外输入，当前不能仅凭一个 cool/mcool 文件生成。")
        try:
            _validate_hic_count(body.figure_type, 1)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        inspection = service.inspector.inspect(body.hic_path)
        if not inspection.usable:
            raise HTTPException(422, inspection.error or "Hi-C 文件不可用。")
        if inspection.type not in {"cool", "mcool"}:
            raise HTTPException(422, "请选择 .cool 或 .mcool 文件。")
        metadata = inspection.metadata
        chromsizes = metadata.get("chromsizes", {})
        chrom = body.chrom or next(iter(chromsizes), None)
        if chrom is None:
            raise HTTPException(422, "无法读取染色体信息，请确认已安装 cooler。")
        if chrom not in chromsizes:
            raise HTTPException(422, f"文件中没有染色体 {chrom}。")
        query_region = _parse_region_query(body.region)
        if body.region and query_region is None:
            location = service.references.locate_gene(body.region, body.reference_build)
            if location is None:
                raise HTTPException(422, f"无法识别“{body.region}”。请输入基因名，或范围如 chr1:1-2Mb。")
            query_region = (location.chrom, max(0, location.start - 500_000), location.end + 500_000)
        if query_region:
            requested_chrom, start, end = query_region
            chrom = normalize_chromosome(requested_chrom, chromsizes) or requested_chrom
            if chrom not in chromsizes:
                raise HTTPException(422, f"文件中没有染色体 {requested_chrom}。")
            end = min(chromsizes[chrom], end)
        else:
            start = 0 if body.start is None else body.start
            end = min(chromsizes[chrom], start + 2_000_000) if body.end is None else body.end
        resolutions = metadata.get("resolutions", [])
        if not resolutions:
            raise HTTPException(422, "无法读取 Hi-C 分辨率。")
        resolution = service.validator.choose_resolution(end - start, resolutions)
        companion = None
        companion_kind = None
        if body.figure_type in {"tad_insulation", "compartment", "loop_heatmap", "loop_apa"}:
            companion_kind = (
                "insulation" if body.figure_type == "tad_insulation"
                else "compartment" if body.figure_type == "compartment"
                else "loops"
            )
            companion = discover_companion(inspection.path, companion_kind)
            if companion is None:
                requirement = (
                    "CFIZZ insulation TSV" if companion_kind == "insulation"
                    else "预计算 E1 TSV" if companion_kind == "compartment"
                    else "Loop BEDPE/TSV"
                )
                raise HTTPException(422, f"没有找到与该矩阵匹配的{requirement}。请将配套结果放在样本附近的 output 目录。")
            if companion.resolution is not None:
                if companion.resolution not in resolutions:
                    raise HTTPException(422, f"配套结果使用 {companion.resolution} bp，但矩阵没有该分辨率。")
                resolution = companion.resolution
        spec = _single_hic_spec(
            body.session_id, body.title, inspection.path, inspection.type,
            chrom, start, end, resolution, body.figure_type, reference,
        )
        if companion is not None:
            spec["data_sources"].append({
                "id": (
                    "insulation_result" if companion_kind == "insulation"
                    else "compartment_result" if companion_kind == "compartment"
                    else "loop_calls"
                ),
                "type": (
                    "insulation_tsv" if companion_kind == "insulation"
                    else "compartment_tsv" if companion_kind == "compartment"
                    else "loop_tsv"
                ),
                "path": str(companion.path),
                "label": (
                    "Insulation" if companion_kind == "insulation"
                    else "E1" if companion_kind == "compartment"
                    else "Loops"
                ),
                "resolution": companion.resolution,
            })
        if companion_kind == "insulation":
            spec["panels"][0]["layers"][0].setdefault("style", {}).update(_tad_style_defaults([companion.path]))
        if body.start is None and body.end is None and not body.region:
            _auto_default_viewport(spec, body.figure_type, service.inspector)
        try:
            session = service.create(body.session_id, spec)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        job = service.submit_render(session).to_dict() if body.render else None
        return {**service.session_payload(session), "inspection": inspection.to_dict(), "job": job}

    @app.get("/api/sessions/{session_id}")
    async def get_session(session_id: str):
        return service.session_payload(_session_or_404(service, session_id))

    @app.get("/api/sessions/{session_id}/parameters")
    async def get_session_parameters(session_id: str):
        session = _session_or_404(service, session_id)
        return {
            "session_id": session.session_id,
            "version_id": session.current.version_id,
            "figure_type": session.current_spec.get("figure_type"),
            "parameters": _parameter_catalog(service, session.current_spec).model_catalog(),
        }

    @app.post("/api/sessions/{session_id}/parameters")
    @record_operation("ui_parameter")
    async def update_session_parameter(session_id: str, body: ParameterUpdateBody):
        """Safely update one catalogued parameter and optionally re-render."""
        session = _session_or_404(service, session_id)
        try:
            operation, scientific = _parameter_catalog(service, session.current_spec).compile(
                ParameterEdit(
                    target_kind=body.target_kind,
                    target_id=body.target_id,
                    parameter=body.parameter,
                    operation=body.operation,
                    value=body.value,
                )
            )
            if scientific and not body.confirm_scientific_change:
                raise HTTPException(
                    409,
                    detail={
                        "message": "该参数会改变科学计算结果，请确认后再提交。",
                        "requires_confirmation": True,
                        "parameter": body.parameter,
                    },
                )
            patch = {
                "summary": f"更新可视化参数 {body.parameter}",
                "operations": [operation],
            }
            window_issue = _check_insulation_window_patch(service, session.current_spec, patch)
            if window_issue:
                raise ValueError(window_issue)
            with service._lock:
                revision = session.apply_patch(patch)
                service.save(session)
        except HTTPException:
            raise
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        job = service.submit_render(session).to_dict() if body.render else None
        return {
            **service.session_payload(session),
            "revision": revision.to_dict(),
            "parameters": _parameter_catalog(service, session.current_spec).model_catalog(),
            "job": job,
        }

    @app.post("/api/sessions/{session_id}/patch")
    @record_operation("ui_patch")
    async def apply_patch(session_id: str, body: PatchBody):
        session = _session_or_404(service, session_id)
        patch = _augment_compartment_patch(body.patch, session.current_spec, service.inspector)
        try:
            window_issue = _check_insulation_window_patch(service, session.current_spec, patch)
            if window_issue:
                raise ValueError(window_issue)
            with service._lock:
                revision = session.apply_patch(patch)
                service.save(session)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        operations = patch.get("operations", [])
        layout_edit = bool(operations) and all(
            op.get("target_kind") == "layout" or
            (op.get("target_kind"), op.get("field")) in {("analysis", "shared_color_scale"), ("analysis", "mask_diagonal"), ("export", "formats"), ("export", "preserve_canvas")}
            for op in operations
        )
        job = service.submit_render(session, layout_edit=layout_edit).to_dict() if body.render else None
        return {**service.session_payload(session), "revision": revision.to_dict(), "job": job}

    @app.post("/api/sessions/{session_id}/workflow")
    @record_operation("workflow")
    async def run_workflow(session_id: str, body: WorkflowBody):
        """Run an explicitly selected catalogue workflow without exposing an
        implementation prompt in the conversation UI."""
        session = _session_or_404(service, session_id)
        if body.figure_type in ARCHIVED_REGION_TYPES:
            raise HTTPException(410, _archived_region_reply(body.figure_type))
        item = FIGURE_TYPE_BY_ID.get(body.figure_type)
        if item is None or not item.get("ready"):
            raise HTTPException(422, "该 CFIZZ 工作流未登记或当前不可执行。")
        requires_hic = _workflow_requires_hic(body.figure_type)
        # A workflow owns its input selection.  Rebuild a temporary standard
        # spec from exactly those files, then commit the resolved workflow as
        # one undoable revision.  This avoids silently falling back to sources
        # that merely belonged to the previously displayed figure.
        if (body.dataset_path or body.source_paths) and body.selected_paths:
            try:
                primary_path = body.dataset_path or body.source_paths[0]
                scan = await run_in_threadpool(
                    service.scan_dataset_sources,
                    primary_path,
                    body.source_paths,
                    gene=body.gene,
                    selected_paths=body.selected_paths,
                    build=body.reference_build,
                    file_overrides=body.file_overrides,
                )
                selected_scan = select_dataset_files(scan, body.selected_paths)
                selected_scan, normalized_bindings = prepare_workflow_selection(
                    selected_scan,
                    body.figure_type,
                    body.workflow_bindings,
                    body.pairings_confirmed,
                )
                selected_resolution = body.resolution
                if body.figure_type == "compartment_multi":
                    grids = {
                        _feature_grid_resolution(file.path, service.inspector)
                        for file in selected_scan.files if file.usable and file.role == "compartment"
                    }
                    if None in grids or len(grids) != 1:
                        raise ValueError("各样本 E1 文件必须具有一致且可识别的网格分辨率。")
                    selected_resolution = grids.pop()
                if not requires_hic:
                    selected_scan = replace(
                        selected_scan,
                        missing=[
                            message for message in selected_scan.missing
                            if "cool" not in message.lower() and "mcool" not in message.lower()
                        ],
                    )
                    base_spec = build_workflow_spec(
                        selected_scan,
                        session_id,
                        body.figure_type,
                        service.references,
                        gene=body.gene,
                        build=body.reference_build,
                        resolution=selected_resolution,
                    )
                else:
                    base_spec = build_integrated_spec(
                        selected_scan,
                        session_id,
                        service.references,
                        gene=body.gene,
                        build=body.reference_build,
                        resolution=selected_resolution,
                    )
                if normalized_bindings:
                    base_spec.setdefault("metadata", {})["workflow_bindings"] = normalized_bindings
                inherited = _inherit_workflow_view(
                    session.current_spec, base_spec, body.figure_type,
                    keep_region=not body.gene, keep_resolution=body.resolution in (None, "auto"),
                )
                if requires_hic and not body.gene and not inherited:
                    _auto_default_viewport(base_spec, body.figure_type, service.inspector)
            except (OSError, PermissionError, ValueError) as exc:
                raise HTTPException(422, str(exc)) from exc
            working_session = FigureSession(f"{session_id}_workflow", base_spec, validator=service.validator)
            workflow_source_ids = [
                str(source.get("id"))
                for source in base_spec.get("data_sources", [])
                if source.get("id")
            ]
        else:
            working_session = session
            workflow_source_ids = body.source_ids
        intent = IntentResult(
            "workflow",
            f"准备执行 CFIZZ 工作流：{item['label']}。",
            {"workflow_request": {"figure_type": body.figure_type, "source_ids": workflow_source_ids, "options": body.options}},
            planner="ui:workflow",
        )
        resolved = _resolve_ai_workflow_intent(working_session, intent)
        if resolved.action != "patch" or not resolved.patch:
            raise HTTPException(422, resolved.reply)
        try:
            if body.figure_type == "tad_multi" and "window_size" in body.options:
                window_spec = working_session.current_spec
                window_spec["figure_type"] = body.figure_type
                window_spec["workflow_source_ids"] = workflow_source_ids
                requested = body.options["window_size"]
                if not isinstance(requested, int) or isinstance(requested, bool):
                    raise ValueError("TAD 窗口大小必须是整数 bp。")
                require_insulation_window(_active_insulation_paths(service, window_spec), requested)
            with service._lock:
                patch = _augment_compartment_patch(resolved.patch, working_session.current_spec, service.inspector)
                if working_session is session:
                    revision = session.apply_patch(patch)
                else:
                    working_session.apply_patch(patch)
                    revision = session.replace_spec(
                        working_session.current_spec,
                        summary=f"使用所选文件生成 {item['label']}",
                    )
                service.save(session)
                service.pending_actions.pop(session_id, None)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        job = service.submit_render(session).to_dict() if body.render else None
        return {**service.session_payload(session), "revision": revision.to_dict(), "intent": resolved.to_dict(), "job": job}

    async def confirm_chat_pairing(session: FigureSession, body: ChatBody):
        selection = body.dataset_selection
        pairing = selection.pairing if selection else None
        english = body.language == "en"
        if not pairing:
            reply = ("No pairing is awaiting confirmation. Choose a figure on the right to review its inputs."
                     if english else "当前没有待确认的配对。请在右侧选择图形，核对配对文件后再确认。")
            service.remember_dialogue(session.session_id, body.message, reply)
            return {**service.session_payload(session), "job": None,
                    "intent": IntentResult("clarify", reply, planner="chat:pairing").to_dict()}

        item = FIGURE_TYPE_BY_ID.get(pairing.figure_type)
        if not item or not (item["input_contract"].get("pairing") or {}).get("requires_confirmation"):
            raise HTTPException(422, "该图形没有待确认的样本配对。")
        if (pairing.version_id != session.current.version_id
                or not set(pairing.selected_paths).issubset(selection.selected_paths)
                or not (selection.source_paths or selection.dataset_path)):
            raise HTTPException(409, "文件或图形版本已更改，请在右侧重新核对配对。")
        # Reuse the same scan, role and companion checks as the confirmation button.
        result = await run_workflow(session.session_id, WorkflowBody(
            **selection.model_dump(exclude={"pairing", "selected_paths"}),
            **pairing.model_dump(exclude={"version_id"}), pairings_confirmed=True, render=body.render,
        ))
        pairs = result["spec"]["metadata"]["workflow_bindings"]
        names = "; ".join(f"{Path(row['anchor_path']).name} → "
                          + ", ".join(Path(path).name for path in row["companions"].values()) for row in pairs)
        reply = (f"Confirmed sample pairings: {names}." if english else f"已确认样本配对：{names}。")
        if result["job"]:
            reply += " Rendering started." if english else f"正在生成“{item['label']}”。"
        result["intent"].update(reply=reply, planner="chat:pairing")
        service.remember_dialogue(session.session_id, body.message, reply)
        return result

    async def create_in_chat(session, body, fallback):
        """Use the same input contracts and preview builder as the data panel."""
        if current_turn() is not None:
            current_turn()["operation_kind"] = "new_figure"
        selection = body.dataset_selection
        english = body.language == "en"
        sid = session.session_id
        key = (body.message, body.provider, body.language, selection.model_dump())
        version = session.current.version_id

        def answer(intent, job=None):
            service.remember_dialogue(sid, body.message, intent.reply)
            return {**service.session_payload(session), "intent": intent.to_dict(), "job": job}

        def clarify(en, zh):
            return answer(IntentResult("clarify", en if english else zh, planner="chat:creation"))

        if body.confirm_scientific_change:
            with service._lock:
                pending = service.pending_actions.get(sid, {})
                if pending.get("creation_key") != key or pending.get("version") != version:
                    return clarify("The selection or request changed. Submit it again.",
                                   "数据选择或请求已变更，请重新发送绘图需求。")
                spec = pending["spec"]
                check = service.validator.validate(spec, inspect_files=True)
                if check.errors:
                    raise ValueError(check.errors[0].message)
                session.replace_spec(spec, summary=pending["summary"])
                service.save(session)
                job = service.submit_render(session).to_dict() if body.render else None
                result = answer(IntentResult("workflow_apply", pending["summary"], planner=pending["planner"]), job)
                service.creation_receipts[sid] = (key, session.current.version_id, job, result["intent"])
                return result

        service.pending_actions.pop(sid, None)
        paths = [str(service.inspector.resolve_path(p)) for p in selection.selected_paths]
        if not paths:
            return clarify("Select the input files in the workspace.", "请在工作区选择用于绘图的文件。")
        if any(not Path(path).is_file() for path in paths) or len(set(paths)) != len(paths):
            return clarify("Select distinct, readable files.", "请选择可读取且不重复的文件。")
        scan = await run_in_threadpool(
            service.scan_dataset_sources, paths[0], paths[1:], build=selection.reference_build,
            file_overrides=selection.file_overrides)
        if len(scan.files) != len(paths) or any(not f.usable for f in scan.files):
            return clarify("Check the selected input files.", "请检查所选文件的格式和可读性。")
        planner = service.planner_registry.get(body.provider)
        plan, route, workspace = await plan_creation(
            body.message, scan, selection.reference_build, body.language, planner, fallback)
        if plan is None:
            return answer(IntentResult("clarify", route, planner="deepseek:creation"))
        item = FIGURE_TYPE_BY_ID[plan.figure_type]
        roles = {}
        for file in scan.files:
            roles.setdefault(file.role, []).append(file)
        pairing = item["input_contract"].get("pairing")
        bindings = []
        anchors = roles.get("hic", [])
        if pairing:
            bindings = _suggest_workflow_bindings(anchors, roles, pairing["companion_roles"])
            if not anchors or len(bindings) != len(anchors):
                return clarify("Check sample pairings. A companion file is missing or ambiguous.",
                               "无法唯一配对，请检查每个样本对应的结果文件。")
        elif len(anchors) == 1:
            for role in ("compartment", "loops", "insulation"):
                if roles.get(role) and not _suggest_workflow_bindings(anchors, roles, [role]):
                    return clarify("Check the sample identity of the companion file.",
                                   "请检查结果文件和 Hi-C 文件的样本是否一致。")
        preview = await create_from_dataset(DatasetSessionBody(
            session_id=sid, path=paths[0], source_paths=paths[1:], selected_paths=paths,
            reference_build=selection.reference_build, file_overrides=selection.file_overrides,
            figure_type=plan.figure_type, resolution=plan.resolution, workflow_bindings=bindings,
            pairings_confirmed=bool(bindings), preview_only=True, render=False))
        spec = preview["spec"]
        region = f"{plan.chrom}:{plan.start:,}-{plan.end:,}"
        spec["viewport"].update(chrom=plan.chrom, start=plan.start, end=plan.end, focus_label=region)
        spec.setdefault("metadata", {})["viewport_selection"] = "explicit_user_region"
        if plan.resolution and spec["analysis"]["resolution"] != plan.resolution:
            return clarify("Requested resolution does not match the data grid.", "请求的分辨率与数据网格不一致。")
        if plan.balance is not None:
            spec["analysis"]["balance"] = plan.balance
        if plan.formats:
            spec["export"]["formats"] = plan.formats
        if plan.edits:
            edit = _insulation_window_intent(service, spec, plan.edits, body.language)
            if edit is None:
                edit = await planner.interpret_async(plan.edits, spec, workspace_context=workspace)
            if edit.action != "patch" or not edit.patch:
                return answer(IntentResult("clarify", edit.reply, planner=edit.planner))
            issue = _check_insulation_window_patch(service, spec, edit.patch)
            if issue:
                raise ValueError(issue)
            staged = FigureSession(sid, spec, validator=service.validator)
            staged.apply_patch(edit.patch)
            spec = staged.current_spec
        operations = layout_operations(body.message, spec, local=route == "rules:creation")
        if operations:
            staged = FigureSession(sid, spec, validator=service.validator)
            staged.apply_patch({"summary": "Layout", "operations": operations})
            spec = staged.current_spec
        if (spec["viewport"]["chrom"], spec["viewport"]["start"], spec["viewport"]["end"]) != (
            plan.chrom, plan.start, plan.end
        ) or (plan.resolution and spec["analysis"]["resolution"] != plan.resolution):
            return clarify("A style edit changed the requested region or resolution.",
                           "样式修改影响了指定区域或分辨率，请分别描述建图和样式要求。")
        if set(paths) != {s["path"] for s in spec["data_sources"]} or spec["figure_type"] != plan.figure_type:
            return clarify("Check the files for this plot type.", "请检查所选文件与图型是否匹配。")
        check = service.validator.validate(spec, inspect_files=True)
        if check.errors:
            raise ValueError(check.errors[0].message)
        sizes = service.references.chromosome_sizes(selection.reference_build)
        for inspection in check.inspections.values():
            grid = inspection.metadata.get("chromsizes", {})
            if not grid:
                continue
            if any(size != sizes.setdefault(chrom, size) for chrom, size in grid.items()):
                return clarify("Check the reference genome and chromosome lengths.", "请核对参考基因组和染色体长度。")
            if plan.end > grid.get(plan.chrom, 0):
                return clarify("Region outside the input chromosome.", "区域超过了输入文件的染色体范围。")
        spec = check.resolved_spec
        label = next(i["label"] for i in figure_type_catalog(body.language) if i["id"] == plan.figure_type)
        names = ", ".join(f.name for f in scan.files)
        summary = f"{label} · {region}"
        if anchors:
            summary += f" · {spec['analysis']['resolution']} bp"
        summary += f"\n{names}\n" + ", ".join(spec["export"]["formats"]).upper()
        for binding in bindings:
            companions = ", ".join(Path(v).name for v in binding["companions"].values())
            summary += f"\n{binding['sample']} → {companions}"
        if session.current.version_id != version or service.sessions.get(sid) is not session:
            return clarify("The session changed. Retry.", "当前会话已更改，请重试。")
        service.pending_actions[sid] = dict(kind="creation", creation_key=key, version=version,
                                            spec=spec, summary=summary, planner=route)
        return answer(IntentResult("workflow", summary, requires_confirmation=True, planner=route))

    @app.post("/api/sessions/{session_id}/chat")
    @record_operation("chat_edit")
    async def chat(session_id: str, body: ChatBody):
        session = _session_or_404(service, session_id)
        if _pairing_confirmation_text(body.message):
            return await confirm_chat_pairing(session, body)
        history = service.dialogue_history.get(session_id, [])
        confirmed_resolution = _confirmed_resolution(body.message)
        confirmation = _confirmation_text(body.message)
        cancellation = _cancellation_text(body.message)
        stored_pending = service.pending_actions.get(session_id)
        pending = None
        current_type = session.current_spec.get("figure_type")
        change_region = re.fullmatch(
            r"(?:换个位置看看|换个位置|换个区块|换个区域|another region|another event)[。！! ]*",
            body.message.strip(), re.I,
        )
        requested_type = current_type if change_region else _chat_workflow_type(body.message)
        if requested_type in ARCHIVED_REGION_TYPES:
            reply = _archived_region_reply(requested_type, body.language)
            service.remember_dialogue(session_id, body.message, reply)
            return {**service.session_payload(session), "job": None,
                    "intent": IntentResult("clarify", reply, planner="chat:archived-region").to_dict()}
        # A blank figure has no sources to patch. Resolve the selected inputs
        # before any viewport, gene or resolution shortcut can consume the turn.
        if body.dataset_selection and creation_request(body.message) and not SimpleIntentInterpreter._parse_removed_figure_type(body.message):
            receipt = service.creation_receipts.get(session_id)
            if receipt and body.confirm_scientific_change:
                key, version, job, applied = receipt
                if version == session.current.version_id and key == (body.message, body.provider, body.language, body.dataset_selection.model_dump()):
                    return {**service.session_payload(session), "intent": applied, "job": job}
            if session.current_spec.get("metadata", {}).get("draft"):
                try:
                    return await create_in_chat(session, body, requested_type)
                except (HTTPException, ValueError, OSError) as exc:
                    detail = str(exc.detail if isinstance(exc, HTTPException) else exc)
                    reply = english_message(detail) if body.language == "en" else detail
                    service.remember_dialogue(session_id, body.message, reply)
                    return {**service.session_payload(session), "job": None,
                            "intent": IntentResult("clarify", reply, planner="chat:creation").to_dict()}
        if change_region and current_type == "tad_multi":
            intent = _adjacent_region_edit(service, session, body.language)
        else:
            intent = _gene_resolution_edit(service, session, body.message, body.language)
        if intent is not None:
            service.pending_actions.pop(session_id, None)
        elif isinstance(stored_pending, dict) and stored_pending.get("kind") == "workflow_choice":
            if cancellation:
                service.pending_actions.pop(session_id, None)
                intent = IntentResult("answer", "Figure selection cancelled; the current figure was not changed." if body.language == "en" else "已取消这次绘图选择，没有修改当前图。", planner="chat:workflow")
            elif confirmed_resolution:
                stored_pending["request"]["resolution"] = confirmed_resolution
                names = ", ".join(option["sample"] for option in stored_pending["options"])
                intent = IntentResult("clarify", f"Resolution set to {confirmed_resolution:,} bp. Choose a sample: {names}."
                                      if body.language == "en" else f"已记下 {confirmed_resolution:,} bp 分辨率，请选择样本：{names}。",
                                      planner="chat:workflow")
            elif re.fullmatch(r"(?:(?:多样本比对\s*)?两个都(?:要|用|画)(?:\s*不是选择其中一个)?|都要|全部(?:样本)?|多样本|both(?: samples)?|all samples)[。！! ]*", body.message.strip(), re.I):
                request = deepcopy(stored_pending["request"])
                multi = {
                    "hic_square": "hic_multi", "hic_triangle": "hic_triangle_multi",
                    "tad_insulation": "tad_multi", "compartment": "compartment_multi",
                    "loop_heatmap": "loop_multi", "loop_integrated": "loop_integrated_multi",
                }.get(request["figure_type"])
                options = stored_pending["options"]
                if not multi or (len(options) != 2 and re.search("两个|both", body.message, re.I)):
                    intent = IntentResult("clarify", "Specify the samples or cancel." if body.language == "en" else "请指定样本，或回复“取消”。", planner="chat:workflow")
                else:
                    request["figure_type"] = multi
                    request["explicit_paths"] = [option["path"] for option in options]
                    service.pending_actions.pop(session_id, None)
                    intent = _chat_workflow_confirmation(service, session, request, language=body.language)
            else:
                replacement_edit = _specific_gene_track_intent(
                    service,
                    session,
                    body.message,
                    body.dataset_selection.model_dump() if body.dataset_selection else None,
                )
                if replacement_edit is None and not _has_compound_figure_request(body.message):
                    replacement_edit = _explicit_region_change_intent(service, session, body.message)
                if replacement_edit is not None:
                    service.pending_actions.pop(session_id, None)
                    intent = replacement_edit
                else:
                    replacement_request = _chat_workflow_request(
                        body.message,
                        history,
                        session,
                        allow_without_draw_words=True,
                        workspace_selection=body.dataset_selection.model_dump() if body.dataset_selection else None,
                    )
                    if replacement_request is not None:
                        # A new drawing instruction supersedes an unresolved
                        # one-of-many choice instead of answering a stale prompt.
                        service.pending_actions.pop(session_id, None)
                        intent = _chat_workflow_confirmation(service, session, replacement_request, language=body.language)
                    else:
                        chosen_path = _chat_resolve_workflow_choice(stored_pending, body.message)
                        if chosen_path:
                            service.pending_actions.pop(session_id, None)
                            choice_request = deepcopy(stored_pending.get("request") or {})
                            choice_request["explicit_paths"] = [chosen_path]
                            intent = _chat_workflow_confirmation(service, session, choice_request, language=body.language)
                        # Unrecognized replies fall through to normal edit/planner routing.
        elif confirmation or cancellation:
            pending = service.pending_actions.pop(session_id, None)
        # Explicit drawing requests start immediately.  The only conversational
        # pause is a real one-of-many input choice; once the user names that
        # sample/file, the workflow is applied and rendered in the same turn.
        if cancellation and pending is not None and "patch" in pending:
            intent = IntentResult("answer", "Cancelled. The current figure is unchanged." if body.language == "en"
                                  else "已取消，当前图保持不变。", planner="reference:gene")
        if confirmed_resolution and intent is None and not (stored_pending or {}).get("kind"):
            patch = deepcopy(pending["patch"]) if pending else {"operations": []}
            patch["operations"].append({"op": "update", "target_kind": "analysis", "field": "resolution",
                                        "value": confirmed_resolution})
            reply = (pending["apply_reply"] + " " if pending else "") + f"热图分辨率设为 {confirmed_resolution:,} bp。"
            intent = IntentResult("patch", reply, patch, planner="chat:resolution")
        if intent is None and not confirmation and not cancellation:
            intent = _specific_gene_track_intent(
                service,
                session,
                body.message,
                body.dataset_selection.model_dump() if body.dataset_selection else None,
            )
        if intent is None and not confirmation and not cancellation and not _has_compound_figure_request(body.message):
            intent = _explicit_region_change_intent(
                service,
                session,
                body.message,
            )
        if intent is None and not confirmation and not cancellation:
            intent = _insulation_window_intent(service, session.current_spec, body.message, body.language)
        if intent is None and not confirmation and not cancellation:
            intent = _render_diagnostic_intent(service, session, body.message, {**body.workspace_context, "language": body.language})
        if intent is None and not confirmation and not cancellation:
            intent = _explicit_overlay_binding_intent(service, session, body.message)
        if intent is None and not confirmation and not cancellation:
            intent = _integrated_overlay_intent(service, session, body.message, body.workspace_context)
        if intent is None and pending is not None and pending.get("kind") == "workflow":
            if cancellation:
                intent = IntentResult("answer", "CFIZZ workflow cancelled; the current figure was not changed." if body.language == "en" else "已取消这次 CFIZZ 工作流，没有修改当前图。", planner="chat:workflow")
            elif confirmation and confirmed_resolution:
                candidate = deepcopy(pending["spec"])
                candidate["analysis"]["resolution"] = confirmed_resolution
                result = service.validator.validate(candidate, inspect_files=True)
                if result.errors:
                    service.pending_actions[session_id] = pending
                    intent = IntentResult("clarify", result.errors[0].message, planner="chat:workflow")
                else:
                    reply = (f"Confirmed at {confirmed_resolution:,} bp." if body.language == "en" else
                             f"已确认配对，按 {confirmed_resolution:,} bp 分辨率绘制。")
                    intent = IntentResult("workflow_apply", reply, {"workflow_pending": {**pending, "spec": candidate}},
                                          planner="chat:workflow")
            elif confirmation:
                intent = IntentResult(
                    "workflow_apply",
                    pending["apply_reply"],
                    {"workflow_pending": pending},
                    planner="chat:workflow",
                )
        elif intent is None and not confirmation and not cancellation:
            removed_figure = SimpleIntentInterpreter._parse_removed_figure_type(body.message)
            if removed_figure is not None:
                label, alternative = removed_figure
                intent = IntentResult(
                    "clarify",
                    ("This figure type is no longer available in CFIZZ Agent. Use the CFIZZ CLI or Python API for this analysis."
                     if body.language == "en" else f"“{label}”已从 CFIZZ Agent 的可生成图类型中取消。{alternative}"),
                    planner="catalog:removed-figure",
                )
            else:
                request = None if _has_compound_figure_request(body.message) else _chat_workflow_request(
                    body.message, history, session,
                    workspace_selection=body.dataset_selection.model_dump() if body.dataset_selection else None,
                )
                if request is not None:
                    intent = _chat_workflow_confirmation(service, session, request, language=body.language)

        if intent is None:
            intent = _hic_comparison_intent(service, session, body.message, history=history)
        if intent is None:
            intent = _directory_track_intent(service, session, body.message, history=history)
        if intent is None and pending is not None:
            intent = IntentResult(
                "patch",
                pending["apply_reply"],
                pending["patch"],
                planner="reference:gene",
            )

        planner = None
        planner_error = None
        if intent is None:
            try:
                planner = service.planner_registry.get(body.provider)
            except ValueError as exc:
                planner_error = exc

            # With a configured AI provider, the model sees the complete
            # sentence first and may emit a typed reference request.  The
            # local handlers remain the offline/unavailable-provider fallback.
            ai_first = planner is not None and planner.status().get("mode") == "ai-assisted"
            if not ai_first:
                intent = _region_gene_annotation_intent(service, session, body.message)
                if intent is None:
                    intent = _annotation_question_intent(service, session, body.message)
                if intent is None:
                    intent = _gene_annotation_intent(service, session, body.message)
                if intent is None:
                    intent = _reference_gene_intent(service, session, body.message)

        if intent is None:
            if planner_error is not None:
                raise HTTPException(422, str(planner_error)) from planner_error
            if body.message.strip():
                service.pending_actions.pop(session_id, None)
            async_interpret = getattr(planner, "interpret_async", None)
            history = service.dialogue_history.get(session_id, [])
            planning_spec = _planning_spec_with_insulation_windows(service, session.current_spec, body.message)
            planner_workspace = deepcopy(body.workspace_context)
            planner_workspace["language"] = body.language
            planner_workspace["render_evidence"] = service.render_evidence(session)
            if async_interpret is not None:
                kwargs = {"history": history} if _method_accepts_history(async_interpret) else {}
                if _method_accepts_workspace_context(async_interpret):
                    kwargs["workspace_context"] = planner_workspace
                intent = await async_interpret(body.message, planning_spec, **kwargs)
            else:
                kwargs = {"history": history} if _method_accepts_history(planner.interpret) else {}
                if _method_accepts_workspace_context(planner.interpret):
                    kwargs["workspace_context"] = planner_workspace
                intent = planner.interpret(body.message, planning_spec, **kwargs)

        # The model may unnecessarily turn an explicit, fully specified gene
        # drawing command into a multiple-choice question.  Keep AI-first
        # semantic handling, but do not expose that uncertainty to the user
        # when the local hg38 reference can validate and execute the request.
        # A workflow preview is deliberately a clarification: it contains the
        # exact files, pairing and CFIZZ entrypoint that will be used after the
        # user confirms.  Do not let the later gene/reference convenience
        # fallbacks reinterpret words such as “Hi-C” in that preview request
        # and turn it into an immediate annotation patch.
        if intent.action == "clarify" and intent.planner not in {"chat:workflow", "insulation:columns"}:
            local_gene_intent = _region_gene_annotation_intent(service, session, body.message)
            if local_gene_intent is None:
                local_gene_intent = _gene_annotation_intent(service, session, body.message)
            if local_gene_intent is not None and local_gene_intent.action != "clarify":
                intent = IntentResult(
                    local_gene_intent.action,
                    local_gene_intent.reply,
                    local_gene_intent.patch,
                    requires_confirmation=local_gene_intent.requires_confirmation,
                    planner=f"{intent.planner}→{local_gene_intent.planner}:explicit-fallback",
                )

        # A misconfigured OpenAI-compatible endpoint can return a literal
        # ``Not Found`` body as if it were a successful assistant answer.  It
        # is not useful to the user and used to appear as a sequence of blank
        # error messages in the chat.  Convert it into an actionable local
        # explanation instead of treating it as a valid answer.
        if intent.action in {"answer", "clarify"} and _is_unhelpful_ai_reply(intent.reply):
            intent = IntentResult(
                "clarify",
                ("The AI service returned Not Found. Check the API URL and model name, then retry, or switch to local rules."
                 if body.language == "en" else "AI 服务没有返回可用的理解结果（接口返回 Not Found）。请检查 API 地址和模型名称后重试；也可以先切换到本地规则。"),
                planner=f"{intent.planner}:invalid-response",
            )

        # A plot request must bind against the right-pane selection as it is
        # now.  A figure-type patch or a plain "redraw" used to reuse the
        # FigureSpec's old sources, even when the user had changed files in
        # the workspace after the previous render.
        if body.dataset_selection is not None and intent.action in {"patch", "render"} and not _has_compound_figure_request(body.message):
            selected_figure_type = str(session.current_spec.get("figure_type") or "") if intent.action == "render" else ""
            if intent.action == "patch":
                for operation in (intent.patch or {}).get("operations", []):
                    if (
                        isinstance(operation, dict)
                        and operation.get("op") == "update"
                        and operation.get("target_kind") == "figure"
                        and operation.get("field") == "figure_type"
                    ):
                        selected_figure_type = str(operation.get("value") or "")
                        break
            if selected_figure_type in FIGURE_TYPE_BY_ID:
                workspace_selection = body.dataset_selection.model_dump()
                selected_paths = workspace_selection.get("selected_paths") or []
                if not selected_paths:
                    intent = IntentResult(
                        "clarify",
                        ("No analysis files are selected in the right pane. Select the files to use, then render again."
                         if body.language == "en" else "右侧当前没有选中的分析文件。请先选择要使用的文件，再重新绘图；我不会继续使用上一次的旧文件。"),
                        planner=f"{intent.planner}:current-selection-required",
                    )
                else:
                    current_request = _chat_workflow_request(
                        body.message,
                        history,
                        session,
                        figure_type_override=selected_figure_type,
                        allow_without_draw_words=True,
                        workspace_selection=workspace_selection,
                    )
                    if current_request is not None:
                        intent = _chat_workflow_confirmation(service, session, current_request, language=body.language)

        # The external planner receives redacted paths for privacy, so it
        # cannot itself bind a local file.  When it nevertheless identifies a
        # registered CFIZZ workflow, reuse the local path extractor and send
        # the request through the same preview/confirmation state machine as
        # deterministic aliases.  This lets API users say “画某某图” in
        # natural language without bypassing contract validation.
        if intent.action == "workflow":
            ai_workflow_type = str((intent.patch or {}).get("workflow_request", {}).get("figure_type") or "")
            explicit_paths, dataset_path = _chat_extract_paths(body.message)
            if ai_workflow_type and (explicit_paths or dataset_path or body.dataset_selection is not None):
                chat_request = _chat_workflow_request(
                    body.message,
                    history,
                    session,
                    figure_type_override=ai_workflow_type,
                    allow_without_draw_words=True,
                    workspace_selection=body.dataset_selection.model_dump() if body.dataset_selection else None,
                )
                if chat_request is not None:
                    intent = _chat_workflow_confirmation(service, session, chat_request, language=body.language)

        if intent.action == "reference":
            intent = _resolve_ai_reference_intent(service, session, intent)
        if intent.action == "workflow":
            intent = _resolve_ai_workflow_intent(session, intent)
        # A text-only model can inspect the FigureSpec but cannot verify the
        # pixels produced by a renderer.  In particular it used to see a
        # stored genes layer and claim that it was visible even when the
        # selected official CFIZZ matrix API has no track panel.  Renderer
        # capability is authoritative and overrides that unsupported claim.
        compact_message = re.sub(r"\s+", "", body.message).lower()
        asks_gene_track = (
            any(token in compact_message for token in ("基因轨道", "基因注释", "标注基因", "标上", "geneannotation", "genetrack"))
            and any(token in compact_message for token in ("画", "显示", "标", "添加", "加上", "可以", "能"))
        )
        if asks_gene_track and not supports_integrated_tracks(session.current_spec.get("figure_type")):
            capability = _gene_annotation_intent(service, session, body.message)
            if capability is not None and capability.planner == "reference:renderer-capability":
                intent = capability
        # Validate conversational resolution changes before asking for
        # confirmation. This reports the shared grids of all selected Hi-C
        # matrices instead of allowing a later renderer failure.
        if intent.action == "patch":
            resolution_issue = _check_resolution_patch(service, session, intent.patch)
            if resolution_issue is not None:
                if confirmed_resolution and pending:
                    service.pending_actions[session_id] = pending
                intent = IntentResult("clarify", resolution_issue, planner=f"{intent.planner}:resolution-check")
            else:
                window_issue = _check_insulation_window_patch(service, session.current_spec, intent.patch)
                if window_issue:
                    intent = IntentResult("clarify", window_issue, planner=f"{intent.planner}:insulation-window-check")
        if intent.action == "answer" and _explicit_export_request(body.message) and not (session.current_spec.get("metadata") or {}).get("draft"):
            if _has_compound_figure_request(body.message):
                intent = IntentResult("clarify", "This request also changes the figure, but the edit plan is incomplete. Retry; the figure was not changed or exported." if body.language == "en" else "这条请求还包含图形修改，但尚未得到完整修改计划。请重试；当前图没有被修改或导出。", planner=f"{intent.planner}:incomplete-export")
            else:
                intent = IntentResult("render", "Rendering and exporting with the current figure settings." if body.language == "en" else "按当前图的参数重新绘图并导出。", planner=f"{intent.planner}:export")
        intent = localize_intent(intent, body.language)
        if intent.action in {"clarify", "answer"}:
            service.remember_dialogue(session_id, body.message, intent.reply)
            return {"intent": intent.to_dict(), **service.session_payload(session), "job": None}
        if intent.requires_confirmation and not body.confirm_scientific_change:
            service.remember_dialogue(session_id, body.message, intent.reply)
            return {"intent": intent.to_dict(), **service.session_payload(session), "job": None}
        try:
            with service._lock:
                if intent.action == "undo":
                    session.undo()
                elif intent.action == "redo":
                    session.redo()
                elif intent.action == "workflow_apply":
                    pending_workflow = (intent.patch or {}).get("workflow_pending")
                    if not isinstance(pending_workflow, dict) or not isinstance(pending_workflow.get("spec"), dict):
                        raise ValueError("聊天工作流确认已过期，请重新描述数据路径和图类型。")
                    revision = session.replace_spec(
                        deepcopy(pending_workflow["spec"]),
                        summary=str(pending_workflow.get("summary") or "使用聊天确认的数据生成 CFIZZ 图"),
                    )
                elif intent.action == "patch" and intent.patch:
                    session.apply_patch(_augment_compartment_patch(intent.patch, session.current_spec, service.inspector))
                elif intent.action != "render":
                    raise ValueError(f"不支持动作 {intent.action!r}。")
                service.save(session)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        # A draft session is a chat workspace, not a renderable figure.  Do
        # not enqueue a job until a real workflow or Hi-C source has replaced
        # the draft spec.
        is_draft = bool((session.current_spec.get("metadata") or {}).get("draft"))
        history_only = intent.action in {"undo", "redo"} and session.current_spec["figure_type"] in ARCHIVED_REGION_TYPES
        job = service.submit_render(session).to_dict() if body.render and not is_draft and not history_only else None
        service.remember_dialogue(session_id, body.message, intent.reply)
        return {"intent": intent.to_dict(), **service.session_payload(session), "job": job}

    def history_payload(session):
        payload = service.session_payload(session)
        # Keep old figures viewable without running the retired analysis.
        payload["job"] = None if "archived_artifact_urls" in payload else service.submit_render(session).to_dict()
        return payload

    @app.post("/api/sessions/{session_id}/undo")
    @record_operation("undo")
    async def undo(session_id: str):
        session = _session_or_404(service, session_id)
        try:
            with service._lock:
                session.undo()
                service.save(session)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return history_payload(session)

    @app.post("/api/sessions/{session_id}/redo")
    @record_operation("redo")
    async def redo(session_id: str):
        session = _session_or_404(service, session_id)
        try:
            with service._lock:
                session.redo()
                service.save(session)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return history_payload(session)

    @app.post("/api/sessions/{session_id}/restore/{version_id}")
    @record_operation("restore")
    async def restore(session_id: str, version_id: str):
        session = _session_or_404(service, session_id)
        try:
            with service._lock:
                session.restore(version_id)
                service.save(session)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return history_payload(session)

    @app.post("/api/sessions/{session_id}/render")
    @record_operation("render")
    async def render(session_id: str):
        job = service.submit_render(_session_or_404(service, session_id))
        return job.to_dict()

    @app.get("/api/jobs/{job_id}")
    async def get_job(job_id: str, request: Request):
        try:
            job = service.jobs.get(job_id)
        except KeyError as exc:
            raise HTTPException(404, "找不到渲染任务。") from exc
        payload = job.to_dict()
        payload["artifact_urls"] = [service.artifact_url(path) for path in job.artifacts]
        if request.headers.get("accept-language", "").lower().startswith("en"):
            from .diagnostics import localize_diagnostics
            payload = localize_diagnostics(payload)
        return payload

    @app.post("/api/jobs/{job_id}/cancel")
    @record_operation("cancel")
    async def cancel_job(job_id: str):
        try:
            job = service.jobs.cancel(job_id)
        except KeyError as exc:
            raise HTTPException(404, "找不到渲染任务。") from exc
        payload = job.to_dict()
        payload["artifact_urls"] = [service.artifact_url(path) for path in job.artifacts]
        return payload

    return app


def _dataset_source_paths(primary_path: str, source_paths: Optional[list[str]] = None) -> list[str]:
    """Return stable, de-duplicated roots for one multi-source selection."""
    roots: list[str] = []
    seen: set[str] = set()
    for raw_path in [primary_path, *(source_paths or [])]:
        value = str(raw_path or "").strip()
        if not value:
            continue
        key = value.replace("\\", "/").rstrip("/").casefold()
        if key in seen:
            continue
        seen.add(key)
        roots.append(value)
    if not roots:
        raise ValueError("请至少提供一个数据源路径。")
    return roots


def _scan_dataset_sources(
    primary_path: str,
    source_paths: Optional[list[str]],
    inspector: DataInspector,
    references: ReferenceRegistry,
    *,
    gene: Optional[str] = None,
    build: str = "hg38",
    file_overrides: Optional[Dict[str, Dict[str, str]]] = None,
) -> DatasetScan:
    """Scan one or more authorized roots as a single explicit inventory.

    Files remain at their original absolute paths.  Merging only changes the
    selection inventory, so FigureSpec provenance and path validation still
    refer to the exact source file chosen by the user.
    """
    scans = [
        scan_dataset(
            path,
            inspector,
            references,
            gene=gene,
            build=build,
            file_overrides=file_overrides,
        )
        for path in _dataset_source_paths(primary_path, source_paths)
    ]
    if len(scans) == 1:
        return scans[0]

    files = []
    seen_files: set[str] = set()
    for scan in scans:
        for item in scan.files:
            key = str(item.path).replace("\\", "/").rstrip("/").casefold()
            if key in seen_files:
                continue
            seen_files.add(key)
            files.append(item)

    hic_scans = [
        scan for scan in scans
        if any(item.usable and item.role == "hic" for item in scan.files)
    ]
    chromosome_sets = [set(scan.chromosomes) for scan in hic_scans if scan.chromosomes]
    if chromosome_sets:
        shared_chromosomes = set.intersection(*chromosome_sets)
        chromosomes = [chrom for chrom in hic_scans[0].chromosomes if chrom in shared_chromosomes]
    else:
        chromosomes = []

    resolution_sets = [set(map(int, scan.resolutions)) for scan in hic_scans if scan.resolutions]
    resolutions = sorted(set.intersection(*resolution_sets)) if resolution_sets else []
    gene_location = next((scan.gene for scan in scans if scan.gene), None)
    reference_scan = next(
        (scan for scan in scans if scan.reference.get("user_annotation")),
        scans[0],
    )

    roles = {item.role for item in files if item.usable}
    missing = list(dict.fromkeys(message for scan in scans for message in scan.missing))
    if "hic" in roles:
        missing = [message for message in missing if "cool" not in message.lower() and "mcool" not in message.lower()]
    if gene_location:
        missing = [message for message in missing if "未在当前 GTF" not in message]

    warnings = list(dict.fromkeys(message for scan in scans for message in scan.warnings))
    if "signal" in roles:
        warnings = [message for message in warnings if "未发现 BigWig" not in message]
    if "gene_annotation" in roles:
        warnings = [
            message for message in warnings
            if "未发现 GTF" not in message and "均未发现基因注释" not in message
        ]

    return DatasetScan(
        root=" | ".join(scan.root for scan in scans),
        files=files,
        reference=dict(reference_scan.reference),
        gene=gene_location,
        chromosomes=chromosomes,
        resolutions=resolutions,
        capabilities=_capabilities(files),
        missing=missing,
        warnings=warnings,
    )


def _session_or_404(service: WorkspaceService, session_id: str) -> FigureSession:
    try:
        session = service.get(session_id)
        state = current_turn()
        if state is not None and state["version_before"] is None:
            state.update(version_before=session.current.version_id, version_after=session.current.version_id)
        return session
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(404, str(exc)) from exc


def _upload_header_integer(request: Request, name: str, minimum: int = 0) -> int:
    raw = request.headers.get(name)
    if raw is None:
        raise ValueError(f"缺少上传请求头 {name}。")
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"上传请求头 {name} 必须是整数。") from exc
    if value < minimum:
        raise ValueError(f"上传请求头 {name} 不能小于 {minimum}。")
    return value


def _local_upload_batch_root(service: WorkspaceService, session_id: str, upload_id: str) -> Path:
    if len(session_id) > 120:
        raise ValueError("上传会话标识过长。")
    safe_session_id = FigureSession._validate_id(session_id)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{7,79}", upload_id):
        raise ValueError("上传批次标识无效。")
    root = (service.upload_root / safe_session_id / upload_id).resolve()
    try:
        root.relative_to(service.upload_root)
    except ValueError as exc:
        raise ValueError("上传批次目录无效。") from exc
    return root


def _local_upload_destination(
    service: WorkspaceService,
    session_id: str,
    upload_id: str,
    relative_raw: str,
) -> tuple[Path, Path]:
    batch_root = _local_upload_batch_root(service, session_id, upload_id)
    normalized = relative_raw.replace("\\", "/").strip("/")
    if not normalized or len(normalized) > 1024:
        raise ValueError("上传文件的相对路径为空或过长。")
    relative = PurePosixPath(normalized)
    parts = relative.parts
    if (
        relative.is_absolute()
        or not parts
        or len(parts) > 32
        or any(part in {"", ".", ".."} for part in parts)
        or any(len(part) > 255 or any(ord(char) < 32 for char in part) for part in parts)
    ):
        raise ValueError("上传文件路径无效。")
    if Path(parts[-1]).suffix.lower() not in DATASET_UPLOAD_SUFFIXES:
        raise ValueError("暂不支持该文件类型；请选择 cool、mcool、BigWig、GTF、GFF、BED、BEDPE、TSV、TXT 或 NPY 文件。")
    destination = batch_root.joinpath(*parts).resolve()
    try:
        destination.relative_to(batch_root)
    except ValueError as exc:
        raise ValueError("上传文件路径超出当前批次目录。") from exc
    return batch_root, destination


def _method_accepts_history(method: Any) -> bool:
    try:
        parameters = inspect.signature(method).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(parameter.name == "history" or parameter.kind == inspect.Parameter.VAR_KEYWORD for parameter in parameters)


def _method_accepts_workspace_context(method: Any) -> bool:
    try:
        parameters = inspect.signature(method).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(parameter.name == "workspace_context" or parameter.kind == inspect.Parameter.VAR_KEYWORD for parameter in parameters)


def _is_unhelpful_ai_reply(reply: Any) -> bool:
    """Recognise transport-looking text accidentally returned as an answer."""
    compact = re.sub(r"\s+", " ", str(reply or "")).strip().lower()
    return compact in {"not found", "404", "404 not found", "error", "internal server error"}


_INSULATION_WINDOW_FIGURES = {"tad_insulation", "tad_score", "tad_multi", "tad_diff_region", "tracks_integrated"}


def _render_diagnostic_intent(
    service: WorkspaceService,
    session: FigureSession,
    message: str,
    workspace_context: Dict[str, Any],
) -> Optional[IntentResult]:
    """Answer image/result disputes from render evidence, not a model guess."""
    compact = re.sub(r"\s+", "", message).casefold()
    if not re.search(r"没画出来|没有画出来|画不出来|没生成|没有生成|图.*不对|图.*不一致|图.*不是|不是.{0,16}(?:图|结果)|你再看看|看错了|画的是什么|画出来了吗|didyou(?:draw|render)|wrongfigure|what(?:didyou|isthis)(?:draw|render|figure)", compact):
        return None
    evidence = service.render_evidence(session)
    if evidence.get("manifest_mismatch"):
        return IntentResult(
            "answer",
            "The saved output does not match this revision. Render the current version again before using it."
            if workspace_context.get("language") == "en" else
            "保存的出图记录与当前版本不一致，无法确认这张图对应当前设置。请重新生成当前版本后再使用。",
            planner="reference:render-evidence",
        )
    figure_type = str(evidence["figure_type"] or "")
    item = FIGURE_TYPE_BY_ID.get(figure_type) or {}
    label = str(item.get("label") or figure_type or "未知图形")
    version_id = str(evidence["version_id"])
    preview = workspace_context.get("displayed_preview") if isinstance(workspace_context, dict) else None
    if not isinstance(preview, dict):
        preview = {}
    preview_version = str(preview.get("version_id") or "")
    if not re.fullmatch(r"v\d{4,8}", preview_version):
        preview_version = ""
    preview_session = str(preview.get("session_id") or "")[:120]
    stale_preview = bool(preview_version) and (
        preview_session != session.session_id or preview_version != version_id
        or preview.get("spec_hash") not in (None, spec_digest(session.current.spec))
    )
    saved_formats = ", ".join(evidence["formats"])
    if workspace_context.get("language") == "en":
        english_item = next((value for value in figure_type_catalog("en") if value["id"] == figure_type), None)
        english_label = english_item["label"] if english_item else figure_type or "unknown figure"
        if stale_preview:
            reply = f"The displayed preview belongs to {preview_version}; the current figure is {version_id} ({english_label})."
        elif saved_formats:
            reply = f"Version {version_id} of {english_label} was saved in {saved_formats} format."
        else:
            reply = f"Version {version_id} is configured as {english_label}. No saved figure was found."
        if evidence["job_status"] == "failed":
            error = str(evidence["job_error"] or "no details provided")[:500]
            if re.search(r"[\u3400-\u9fff]", error):
                error = "check the selected input files and rendering parameters"
            reply += f" The latest render failed: {error}."
        elif evidence["job_status"] in {"queued", "running", "cancelling"}:
            reply += f" The render job is {evidence['job_status']}."
        elif evidence["job_status"] == "cancelled":
            reply += " The latest render was cancelled."
        return IntentResult("answer", reply, planner="render:verified")
    parts = []
    if stale_preview:
        prior_label = ""
        if preview_session == session.session_id:
            prior_revision = next((
                revision for revision in session.to_dict().get("revisions", [])
                if revision.get("version_id") == preview_version
            ), None)
            if prior_revision:
                prior_type = str((prior_revision.get("spec") or {}).get("figure_type") or "")
                prior_item = FIGURE_TYPE_BY_ID.get(prior_type) or {}
                prior_label = f"的“{prior_item.get('label') or prior_type}”"
        parts.append(f"画布显示的是此前的 {preview_version}{prior_label}，当前配置是 {version_id} 的“{label}”。")
    if saved_formats:
        parts.append(f"当前 {version_id} 的“{label}”已保存为 {saved_formats}。")
        if stale_preview:
            parts.append("请刷新画布以查看当前版本。")
    else:
        expected = "、".join(fmt.upper() for fmt in ("png", "svg", "pdf") if fmt in session.current.spec["export"]["formats"])
        parts.append(f"当前尚无该版本成功保存的 {expected} 文件。")
    if saved_formats and evidence.get("entrypoint"):
        names = [str(value) for value in evidence.get("source_labels", [])[:4] if value]
        inputs = f"。使用的样本包括{'、'.join(names)}" if names else ""
        parts.append(f"本版渲染记录调用了 {evidence['entrypoint']}{inputs}。")
    status = evidence["job_status"]
    if status in {"queued", "running", "cancelling"}:
        parts.append({"queued": "绘图任务仍在排队。", "running": "绘图任务仍在运行。", "cancelling": "绘图任务正在取消。"}[status])
    elif status == "failed":
        parts.append(f"最近一次绘图失败：{str(evidence['job_error'] or '服务端未提供具体错误')[:500]}")
    elif status == "cancelled":
        parts.append("最近一次绘图已取消。")
    elif status == "succeeded" and not evidence["png_exists"]:
        parts.append("任务记录为成功，但 PNG 文件已不存在，需要重新生成并检查产物。")
    if stale_preview:
        parts.append("请以新版本任务完成后更新的画布为准；旧预览不应被当作新图。")
    return IntentResult("answer", " ".join(parts), planner="render:verified")


def _explicit_overlay_binding_intent(
    service: WorkspaceService,
    session: FigureSession,
    message: str,
) -> Optional[IntentResult]:
    """Apply explicit sample → overlay-file pairs to the current Hi-C figure.

    This is a narrow edit path: it only binds files already present in the
    current FigureSpec and keeps its viewport, tracks, and other settings.
    """
    spec = session.current_spec
    figure_type = str(spec.get("figure_type") or "")
    if figure_type not in {"tracks_integrated", "hic_multiome"}:
        return None
    arrows = list(re.finditer(r"(?P<left>[^,，;；\n]+?)\s*(?:→|->|=>)\s*(?P<right>[^,，;；\n]+)", message))
    if not arrows:
        return None
    compact = re.sub(r"\s+", "", message).casefold()
    roles = []
    if "loop" in compact or "环" in compact:
        roles.append(("loops", "loops_path", "Loop"))
    if any(token in compact for token in ("insulation", "tad", "绝缘", "边界")):
        roles.append(("insulation", "insulation_path", "insulation/TAD"))
    if not roles:
        return None

    def sample_key(value: Any) -> str:
        name = Path(str(value or "")).name
        name = re.sub(r"\.(?:txt|tsv|bedpe|bed|gz)$", "", name, flags=re.IGNORECASE)
        name = re.sub(
            r"(?i)(?:[._-]hic)?[._-]\d+(?:k|kb|bp)?[._-](?:loops?|insulation|boundaries?)$", "", name
        )
        name = re.sub(r"(?i)(?:[._-](?:hic)?[._-]?(?:loops?|insulation|boundaries?))$", "", name)
        return re.sub(r"[^a-z0-9]+", "", name.casefold())

    layers = [
        layer for panel in spec.get("panels", []) for layer in panel.get("layers", [])
        if layer.get("kind") == "hic" and layer.get("visible", True)
    ]
    sources = {str(source.get("id")): source for source in spec.get("data_sources", []) if isinstance(source, dict)}
    selected = set(spec.get("workflow_source_ids") or [])
    operations = []
    summaries = []
    for role, field, label in roles:
        candidates = [
            source for source in sources.values()
            if source.get("role") == role and (not selected or source.get("id") in selected)
        ]
        used_layers = set()
        for arrow in arrows:
            left = arrow.group("left").strip().strip(" `'\"“”‘’")
            right = arrow.group("right").strip().strip(" `'\"“”‘’")
            mentioned = [
                source for source in candidates
                if Path(str(source.get("path") or "")).name.casefold() in right.casefold()
                or Path(str(source.get("path") or "")).stem.casefold() in right.casefold()
            ]
            if len(mentioned) != 1:
                continue
            candidate = mentioned[0]
            layer_matches = []
            for layer in layers:
                source = sources.get(str(layer.get("source_id"))) or {}
                aliases = {sample_key(source.get("sample")), sample_key(source.get("label")), sample_key(Path(str(source.get("path") or "")).stem)}
                requested = sample_key(left)
                if requested and requested in aliases:
                    layer_matches.append(layer)
            if len(layer_matches) != 1 or layer_matches[0].get("id") in used_layers:
                continue
            layer = layer_matches[0]
            report = service.inspector.inspect(str(candidate["path"]), candidate.get("type"))
            if not report.usable:
                return IntentResult("clarify", f"{Path(candidate['path']).name} 无法读取：{report.error}", planner="overlay:explicit-binding")
            if role == "loops" and (report.metadata.get("columns") or not report.metadata.get("bedpe_coordinate_rows")):
                return IntentResult("clarify", f"{Path(candidate['path']).name} 缺少可用的无表头 BEDPE 六列坐标，不能作为 Loop 标注。", planner="overlay:explicit-binding")
            if role == "insulation":
                windows = common_insulation_windows((report.path,))
                if not windows:
                    return IntentResult("clarify", f"{Path(candidate['path']).name} 缺少可用的 insulation score 与 boundary 列。", planner="overlay:explicit-binding")
                current = (layer.get("style") or {}).get("window_size")
                if current not in windows:
                    window = 100_000 if 100_000 in windows else windows[0]
                    operations.append({"op": "update", "target_kind": "layer", "target_id": layer["id"], "field": "style.window_size", "value": window})
            operations.append({"op": "update", "target_kind": "layer", "target_id": layer["id"], "field": f"style.{field}", "value": report.path})
            used_layers.add(layer.get("id"))
            sample = (sources.get(str(layer.get("source_id"))) or {}).get("sample") or left
            summaries.append(f"{sample} → {Path(candidate['path']).name}")
        if not summaries:
            continue

    if not operations:
        return None
    return IntentResult(
        "patch",
        f"已按明确配对绑定 {label if len(roles) == 1 else 'Loop/TAD'} 文件：{'；'.join(summaries)}。当前图的区域、其他轨道和样式保持不变，正在重新绘图。",
        {"summary": "按明确样本配对更新当前 Hi-C 标注", "operations": operations},
        planner="overlay:explicit-binding",
    )


def _integrated_overlay_intent(
    service: WorkspaceService,
    session: FigureSession,
    message: str,
    workspace_context: Dict[str, Any],
) -> Optional[IntentResult]:
    """Plan heatmap overlays from the actual renderer inputs and inspected files."""
    compact = re.sub(r"\s+", "", message).casefold()
    if SimpleIntentInterpreter._parse_removed_figure_type(compact) is not None:
        return None
    if re.search(r"画|绘制|生成|plot|draw", compact) and not any(
        word in compact for word in ("当前", "这个图", "现在这个模式", "叠加", "添加", "加上")
    ):
        return None
    want_loops = "loop" in compact or "环标" in compact
    want_tad = "tad" in compact or "边界标" in compact or "绝缘" in compact
    if not (want_loops or want_tad):
        return None
    if not any(word in compact for word in ("热图", "当前图", "这个图", "现在这个模式", "叠加", "加上", "添加", "标注")):
        return None
    spec = session.current_spec
    item = FIGURE_TYPE_BY_ID.get(str(spec.get("figure_type"))) or {}
    function_inputs = item.get("function_inputs") or {}
    supported = function_inputs.get("hic_overlays") or {}
    if not supported:
        return None
    requested = [role for role, wanted in (("loops", want_loops), ("insulation", want_tad)) if wanted]
    question = bool(re.search(r"能否|能不能|可以|能在|支持吗|是否|为什么|为何|怎么|画不出来|吗|\?|？", message))
    hics = [
        layer for panel in spec.get("panels", []) for layer in panel.get("layers", [])
        if layer.get("kind") == "hic" and layer.get("visible", True)
    ]
    sources = {source.get("id"): source for source in spec.get("data_sources", [])}
    details = []
    operations = []
    missing = []
    for role in requested:
        key = "loops_path" if role == "loops" else "insulation_path"
        label = "Loop" if role == "loops" else "TAD"
        candidates = [source for source in sources.values() if source.get("role") == role]
        already = all((layer.get("style") or {}).get(key) for layer in hics) if hics else False
        if already:
            details.append(f"{label} 已绑定")
            continue
        if len(hics) != 1 or len(candidates) != 1:
            if not candidates:
                imported = [
                    str(file.get("name")) for file in (workspace_context.get("files") or [])
                    if isinstance(file, dict) and file.get("role") == role and file.get("name")
                ]
                if imported:
                    missing.append(f"{label} 文件已导入（{'、'.join(imported[:3])}），请点“添加 TAD / Loop 标注”，逐样本确认配对后点击“应用标注”")
                else:
                    missing.append(f"需要一份对应样本的 {'无表头 BEDPE 六列坐标文件' if role == 'loops' else '含绝缘分数和边界窗口列的 insulation TSV'}")
            else:
                missing.append(f"{label} 有 {len(candidates)} 个候选文件，请点“添加 TAD / Loop 标注”，逐样本确认配对后点击“应用标注”")
            continue
        source = candidates[0]
        report = service.inspector.inspect(source["path"], source.get("type"))
        name = Path(source["path"]).name
        if not report.usable:
            missing.append(f"{name} 无法读取：{report.error}")
            continue
        if role == "loops":
            if report.metadata.get("columns") or not report.metadata.get("bedpe_coordinate_rows"):
                missing.append(f"{name} 没有可读取的无表头 BEDPE 六列坐标")
                continue
            details.append(f"Loop：{name}，检测到 BEDPE 坐标")
        else:
            windows = common_insulation_windows((report.path,))
            if not windows:
                missing.append(f"{name} 缺少同一窗口的 insulation score 与 is_boundary 列")
                continue
            details.append(f"TAD：{name}，可用窗口 {format_insulation_windows(windows)}")
            for layer in hics:
                current_window = (layer.get("style") or {}).get("window_size")
                chosen_window = current_window if current_window in windows else (100_000 if 100_000 in windows else windows[0])
                operations.append({"op": "update", "target_kind": "layer", "target_id": layer["id"], "field": "style.window_size", "value": chosen_window})
        for layer in hics:
            operations.append({"op": "update", "target_kind": "layer", "target_id": layer["id"], "field": f"style.{key}", "value": report.path})
    prefix = "可以在当前 Hi-C 热图上叠加 Loop 和 TAD，同时保留现有轨道。" if len(requested) == 2 else "当前整合绘图函数支持在 Hi-C 热图上叠加该标注，并保留现有轨道。"
    explanation = " ".join([prefix, "；".join(details) + "。" if details else "", "；".join(missing) + "。" if missing else ""]).strip()
    if question or missing or not operations:
        return IntentResult("answer" if question or not missing else "clarify", explanation, planner="renderer:input-capabilities")
    return IntentResult(
        "patch", explanation + "将按这些已检查的文件重新绘图。",
        {"summary": "为当前 Hi-C 热图叠加标注", "operations": operations},
        planner="renderer:input-capabilities",
    )


def _tad_style_defaults(paths):
    return {
        "window_size": select_insulation_window(paths),
        "boundary_cmap": "Blues", "boundary_alpha": 0.9, "triangle_ratio": 1,
    }


def _active_insulation_paths(service: WorkspaceService, spec: Dict[str, Any]) -> tuple[str, ...]:
    if spec.get("figure_type") not in _INSULATION_WINDOW_FIGURES:
        return ()
    selected = set(spec.get("workflow_source_ids") or [])
    sources = [
        source for source in spec.get("data_sources", [])
        if isinstance(source, dict) and (not selected or source.get("id") in selected)
    ]
    paths = [source["path"] for source in sources if source.get("type") == "insulation_tsv" and source.get("path")]
    for panel in spec.get("panels", []):
        for layer in panel.get("layers", []):
            path = (layer.get("style") or {}).get("insulation_path")
            if path:
                paths.append(path)
    if not paths and spec.get("figure_type") == "tad_insulation":
        for source in sources:
            if source.get("type") in {"cool", "mcool"}:
                companion = discover_companion(service.inspector.resolve_path(source["path"]), "insulation")
                if companion:
                    paths.append(str(companion.path))
    return tuple(dict.fromkeys(str(service.inspector.resolve_path(path)) for path in paths))


def _insulation_window_options(service: WorkspaceService, spec: Dict[str, Any]) -> Optional[tuple[int, ...]]:
    if spec.get("figure_type") not in _INSULATION_WINDOW_FIGURES:
        return None
    paths = _active_insulation_paths(service, spec)
    if not paths and spec.get("figure_type") == "tracks_integrated":
        return None
    return common_insulation_windows(paths)


def _parameter_catalog(service: WorkspaceService, spec: Dict[str, Any]) -> ParameterCatalog:
    return ParameterCatalog(spec, insulation_windows=_insulation_window_options(service, spec))


def _planning_spec_with_insulation_windows(service: WorkspaceService, spec: Dict[str, Any], message: str = "") -> Dict[str, Any]:
    windows = _insulation_window_options(service, spec)
    planning_spec = deepcopy(spec)
    if windows is not None:
        planning_spec["_insulation_window_options"] = windows
    inspections = {}
    requested_region = SimpleIntentInterpreter._parse_region(message)
    for source in spec.get("data_sources", [])[:80]:
        if not isinstance(source, dict) or not source.get("id") or not source.get("path"):
            continue
        report = service.inspector.inspect(source["path"], source.get("type"))
        metadata = report.metadata
        inspections[source["id"]] = {
            "usable": report.usable,
            "inspection_level": metadata.get("inspection_level"),
            "columns": list(metadata.get("columns") or [])[:40],
            "chromosomes": list(metadata.get("chromosomes") or [])[:30],
            "bin_size": metadata.get("bin_size"),
            "coordinate_rows": metadata.get("coordinate_rows"),
            "bedpe_coordinate_rows": metadata.get("bedpe_coordinate_rows"),
            "insulation_windows": list(common_insulation_windows((report.path,))) if report.usable and source.get("role") == "insulation" else [],
            "error": None if report.usable else "文件无法读取或解析",
        }
        if (requested_region and report.usable and metadata.get("inspection_level") in {"sampled", "full"}
                and source.get("type") in {"insulation_tsv", "tad_tsv", "compartment_tsv", "loop_tsv", "bedpe"}):
            wanted = requested_region[0]
            if normalize_chromosome(wanted, metadata.get("chromosomes") or []):
                inspections[source["id"]]["requested_chromosome_present"] = True
            elif metadata.get("inspection_level") == "full":
                inspections[source["id"]]["requested_chromosome_present"] = False
            else:
                import gzip
                opener = gzip.open if str(report.path).lower().endswith(".gz") else open
                try:
                    with opener(report.path, "rt", encoding="utf-8", errors="replace") as handle:
                        inspections[source["id"]]["requested_chromosome_present"] = any(
                            line.split("\t", 1)[0].strip().casefold() == wanted.casefold()
                            for line in handle if line and not line.startswith("#")
                        )
                except OSError:
                    inspections[source["id"]]["requested_chromosome_present"] = None
    planning_spec["_source_inspections"] = inspections
    return planning_spec


def _check_insulation_window_patch(service: WorkspaceService, spec: Dict[str, Any], patch: Any) -> Optional[str]:
    if not isinstance(patch, dict):
        return None
    requested = []
    new_paths = []
    for operation in patch.get("operations", []):
        if not isinstance(operation, dict) or operation.get("op") != "update":
            continue
        field = operation.get("field")
        value = operation.get("value")
        if field in {"style.window_size", "workflow_options.window_size"}:
            requested.append(value)
        elif field == "style.insulation_path" and isinstance(value, str):
            new_paths.append(value)
        elif field in {"style", "workflow_options"} and isinstance(value, dict) and "window_size" in value:
            requested.append(value["window_size"])
    if not requested:
        return None
    paths = tuple(dict.fromkeys((*_active_insulation_paths(service, spec), *new_paths)))
    for value in requested:
        if isinstance(value, int) and not isinstance(value, bool):
            try:
                require_insulation_window(paths, value)
            except (OSError, ValueError) as exc:
                return str(exc)
    return None


def _insulation_window_intent(service: WorkspaceService, spec: Dict[str, Any], message: str, language: str = "zh-CN") -> Optional[IntentResult]:
    if spec.get("figure_type") not in _INSULATION_WINDOW_FIGURES:
        return None
    # "10 kb Hi-C + insulation file" states the matrix resolution, not
    # a requested insulation window.  Only an explicit window phrase enters
    # this shortcut; otherwise the full drawing request must continue.
    window_mentions = list(re.finditer(r"窗口|window", message, re.I))
    style_question = (
        spec.get("figure_type") in {"tad_insulation", "tad_multi", "tad_diff_region"}
        and re.search(r"tad|insulation|绝缘|边界|boundary", message, re.I)
        and re.search(r"颜色|配色|色图|透明度|colou?r|palette|opacity", message, re.I)
        and re.search(r"什么|哪些|多少|哪种|[?？]|what|which|how", message, re.I)
        and not re.search(r"改成|改为|设置|换成|change|set to", message, re.I)
    )
    if not window_mentions and not style_question:
        return None
    windows = _insulation_window_options(service, spec)
    if windows is None:
        return None
    if not windows:
        return IntentResult("clarify", "当前未绑定可用的 insulation 文件，或所选文件没有共同的 insulation score 和 is_boundary 窗口列。", planner="insulation:columns")
    measurements = list(re.finditer(r"(?<!\d)(\d+(?:\.\d+)?)\s*(kb|mb|bp)(?![a-z])", message, re.I))
    match = min(measurements, key=lambda item: min(abs(item.end() - word.start()) for word in window_mentions)) if measurements else None
    if match is not None and min(abs(match.end() - word.start()) for word in window_mentions) > 24:
        match = None
    if match:
        scale = {"bp": 1, "kb": 1_000, "mb": 1_000_000}[match.group(2).lower()]
        requested = int(float(match.group(1)) * scale)
        if requested not in windows:
            try:
                require_insulation_window(_active_insulation_paths(service, spec), requested)
            except ValueError as exc:
                return IntentResult("clarify", str(exc), planner="insulation:columns")
        return None
    current = (spec.get("workflow_options") or {}).get("window_size")
    if current is None:
        current = next((
            (layer.get("style") or {}).get("window_size")
            for panel in spec.get("panels", []) for layer in panel.get("layers", [])
            if (layer.get("style") or {}).get("window_size") is not None
        ), 100_000 if 100_000 in windows else windows[0])
    english = language == "en"
    choices = format_insulation_windows(windows)
    reply = (
        f"Current TAD window is {current / 1000:g} kb. Available windows include {choices.replace('、', ', ')}."
        if english else f"当前 TAD 窗口为 {format_insulation_windows((int(current),))}，可用窗口有 {choices}。"
    )
    kind = spec["figure_type"]
    if kind in {"tad_insulation", "tad_multi", "tad_diff_region"}:
        style = spec.get("workflow_options") or {}
        if kind == "tad_insulation":
            style = next((layer.get("style", {}) for panel in spec["panels"] for layer in panel["layers"]
                          if layer["kind"] == "hic" and layer.get("visible", True)), {})
        palette = style.get("boundary_cmap", "Blues_r" if kind == "tad_multi" else "Blues")
        opacity = style.get("boundary_alpha", 0.9)
        reply += (f" Boundary palette {palette}, opacity {opacity}." if english else
                  f"边界色图为 {palette}，不透明度为 {opacity}。")
    return IntentResult("answer", reply, planner="insulation:columns")


def _check_resolution_patch(service: WorkspaceService, session: FigureSession, patch: Any) -> Optional[str]:
    """Validate an explicit conversational resolution without mutating state."""
    if not isinstance(patch, dict):
        return None
    requested = None
    for operation in patch.get("operations", []):
        if not isinstance(operation, dict):
            continue
        if (
            operation.get("op") == "update"
            and operation.get("target_kind") == "analysis"
            and operation.get("field") == "resolution"
        ):
            requested = operation.get("value")
            break
    if not isinstance(requested, int) or isinstance(requested, bool):
        return None
    candidate = session.current_spec
    candidate.setdefault("analysis", {})["resolution"] = requested
    result = service.validator.validate(candidate, inspect_files=True)
    relevant = [
        issue for issue in result.errors
        if issue.code in {"resolution_unavailable", "no_common_resolution", "resolution_unknown"}
    ]
    if not relevant:
        return None
    issue = relevant[0]
    return f"{issue.message}{(' ' + issue.hint) if issue.hint else ''}"


def _validate_dataset_cardinality(scan: DatasetScan, figure_type: str) -> None:
    """Enforce the catalogue's input count before building any FigureSpec."""
    count = sum(file.usable and file.role == "hic" for file in scan.files)
    _validate_hic_count(figure_type, count)


def _validate_hic_count(figure_type: str, count: int) -> None:
    item = FIGURE_TYPE_BY_ID.get(str(figure_type))
    rule = ((item or {}).get("input_cardinality") or {}).get("hic")
    if not rule:
        return
    minimum = int(rule.get("min") or 0)
    maximum = rule.get("max")
    maximum = int(maximum) if maximum is not None else None
    label = item["label"]
    if maximum is not None and minimum == maximum and count != minimum:
        raise ValueError(f"“{label}”需要且只能选择 {minimum} 个 Hi-C 文件；当前选择了 {count} 个。")
    if count < minimum:
        raise ValueError(f"“{label}”至少需要选择 {minimum} 个 Hi-C 文件；当前选择了 {count} 个。")
    if maximum is not None and count > maximum:
        raise ValueError(f"“{label}”最多只能选择 {maximum} 个 Hi-C 文件；当前选择了 {count} 个。")


def _viewport_feature_kind(figure_type: str) -> Optional[str]:
    """Map a registered CFIZZ figure to the feature that defines its range."""
    figure_id = str(figure_type or "").casefold()
    if figure_id.startswith("compartment"):
        return "compartment"
    if figure_id.startswith("tad"):
        return "insulation" if "insulation" in figure_id or figure_id in {"tad_multi", "tad_score"} else "boundaries"
    if figure_id.startswith("loop"):
        return "loops"
    return None


def _selected_feature_paths(spec: Dict[str, Any], kind: str, inspector: DataInspector) -> list[str]:
    """Return only feature files already selected in this FigureSpec.

    A directory can contain many similarly named results (and often both a
    complete insulation grid and a sparse boundary export).  Viewport
    selection must therefore never call ``discover_companion`` and silently
    substitute another file.  ``build_integrated_spec`` records roles; direct
    Hi-C sessions record canonical source types, so both forms are accepted.
    """
    role_by_kind = {
        "compartment": {"compartment"},
        "insulation": {"insulation"},
        "boundaries": {"boundaries"},
        "loops": {"loops"},
    }
    type_by_kind = {
        "compartment": {"compartment_tsv"},
        "insulation": {"insulation_tsv"},
        "boundaries": {"tad_tsv"},
        "loops": {"loop_tsv", "bedpe"},
    }
    roles = role_by_kind.get(kind, {kind})
    types = type_by_kind.get(kind, set())
    paths: list[str] = []
    for source in spec.get("data_sources", []):
        if not isinstance(source, dict) or not source.get("path"):
            continue
        if source.get("role") not in roles and source.get("type") not in types:
            continue
        try:
            path = inspector.resolve_path(str(source["path"]))
        except (OSError, PermissionError, ValueError):
            path = Path(str(source["path"])).expanduser()
        if str(path) not in paths:
            paths.append(str(path))
    return paths


def _feature_grid_resolution(path: str, inspector: DataInspector) -> Optional[int]:
    """Read a result table's grid from its contents, then its filename."""
    metadata: Dict[str, Any] = {}
    try:
        inspected = inspector.inspect(path, "compartment_tsv")
        if inspected.usable:
            metadata = inspected.metadata
    except (OSError, PermissionError, ValueError):
        metadata = {}
    return companion_resolution(path, metadata)


def _workflow_requires_hic(figure_type: str) -> bool:
    """Return whether the catalogue contract requires a Hi-C matrix.

    This is deliberately derived from ``figure_types.INPUT_CONTRACTS`` rather
    than from the renderer name or a hand-maintained UI list.  Difference
    analyses such as ``tad_diff_stacked`` consume two result TSVs directly;
    treating every workflow as a Hi-C canvas was the source of the late
    ``没有可用 .cool/.mcool`` error.
    """
    item = FIGURE_TYPE_BY_ID.get(str(figure_type)) or {}
    rule = (item.get("input_contract") or {}).get("roles", {}).get("hic") or {}
    try:
        return int(rule.get("min") or 0) > 0
    except (TypeError, ValueError):
        return False


def _default_workflow_selection_paths(scan: DatasetScan, figure_type: str) -> list[str]:
    """Choose a bounded default set for a no-Hi-C workflow.

    The directory inventory may contain many resolutions/windows for the same
    analysis product.  Selecting every compatible file makes a two-input
    workflow fail its own ``max=2`` contract.  Use the machine-readable role
    limits to pick a deterministic subset; the browser still sends explicit
    paths when the user wants a different pair.
    """
    item = FIGURE_TYPE_BY_ID.get(str(figure_type)) or {}
    contract = item.get("input_contract") or {}
    roles = contract.get("roles") or {}
    allowed = {str(role) for role in contract.get("allowed_roles") or roles}
    selected: list[str] = []
    seen: set[str] = set()
    for role in roles:
        if str(role) not in allowed:
            continue
        candidates = [
            file for file in scan.files
            if file.usable and file.role == str(role)
            and _source_type_supports_role(file.type, file.role)
        ]
        rule = roles.get(role) or {}
        maximum = rule.get("max")
        if maximum is not None:
            try:
                candidates = candidates[: max(0, int(maximum))]
            except (TypeError, ValueError):
                pass
        for file in candidates:
            key = str(file.path).replace("\\", "/").casefold()
            if key in seen:
                continue
            seen.add(key)
            selected.append(file.path)
    return selected


def _chat_workflow_type(message: str) -> Optional[str]:
    """Map a natural-language drawing request to a registered CFIZZ workflow.

    This is intentionally a small, deterministic vocabulary layer.  It does
    not draw anything and it never invents a renderer: every returned ID must
    exist in :mod:`figure_types`, after which the normal workflow resolver and
    the CFIZZ adapter perform validation.  An AI planner can still handle
    requests that are too ambiguous for these aliases.
    """
    text = str(message or "").casefold()
    if SimpleIntentInterpreter._parse_removed_figure_type(text) is not None:
        return None
    for archived in ARCHIVED_REGION_TYPES:
        if archived in text:
            return archived
    explicit = SimpleIntentInterpreter._parse_explicit_workflow(text)
    if explicit:
        # The intent parser returns ``(figure_id, label)``.  Chat requests
        # carry only the registered ID; passing the tuple through would make
        # the subsequent catalogue lookup fail with a stringified tuple.
        return str(explicit[0])

    # A generic catalogue ID such as "compartment" also appears inside
    # differential workflow names. Resolve the more specific intent first.
    if (any(word in text for word in ("差异", "differential", "altered", "gain", "lost", "shift", "diff_region"))
            and any(word in text for word in ("区域", "热图", "region"))
            and not any(word in text for word in ("apa", "pileup", "saddle", "聚合", "堆叠", "scatter"))):
        for token in ("compartment", "loop", "tad"):
            if token in text:
                return token + "_diff_region"

    # Exact catalogue IDs/labels are useful for power users who copy a
    # workflow name from the data panel or documentation.
    for item in figure_type_catalog():
        figure_id = str(item.get("id") or "")
        label = str(item.get("label") or "").casefold()
        if figure_id and figure_id.casefold() in text:
            return figure_id
        if label and label in text:
            return figure_id

    multi = any(token in text for token in ("双样本", "多样本", "两样本", "两个样本", "对比", "比较", "comparison"))
    diff = any(token in text for token in ("差异", "differential", "gain", "lost", "shift"))

    if "compartment" in text or "区室" in text or "a/b" in text or "a／b" in text:
        if diff and any(token in text for token in ("散点", "scatter")):
            return "compartment_diff_scatter"
        if diff and any(token in text for token in ("区域", "热图", "region")):
            return "compartment_diff_region"
        if any(token in text for token in ("saddle", "鞍形", "鞍")):
            return "compartment_saddle"
        if multi:
            return "compartment_multi"
        return "compartment"

    if "tad" in text or "绝缘" in text or "边界" in text:
        if diff and any(token in text for token in ("分类", "堆叠", "stacked")):
            return "tad_diff_stacked"
        if diff and any(token in text for token in ("pileup", "聚合")):
            return "tad_diff_pileup"
        if diff and any(token in text for token in ("区域", "热图", "region")):
            return "tad_diff_region"
        if any(token in text for token in ("pileup", "聚合")):
            return "tad_boundary_pileup"
        if multi:
            return "tad_multi"
        return "tad_insulation"

    if "loop" in text or "环" in text:
        if any(token in text for token in ("整合布局", "integrated")) and not diff:
            return "loop_integrated_multi" if multi else "loop_integrated"
        if diff and any(token in text for token in ("apa", "聚合")):
            return "loop_diff_apa"
        if diff and any(token in text for token in ("区域", "热图", "region")):
            return "loop_diff_region"
        if diff and any(token in text for token in ("分类", "堆叠", "stacked")):
            return "loop_diff_stacked"
        if any(token in text for token in ("apa", "聚合")):
            return "loop_apa_multi" if multi else "loop_apa"
        return "loop_multi" if multi else "loop_heatmap"

    # Keep the generic multi-omics alias after the more specific Hi-C,
    # compartment, TAD and Loop branches.  Otherwise a request such as
    # “多组学 TAD 对比” was silently routed to the generic tracks view.
    if any(token in text for token in ("多组学", "multi-omics", "multiomics", "整合图", "综合图", "轨道整合")):
        return "tracks_integrated"

    if any(token in text for token in ("bigwig", "bw信号", "信号轨道")):
        return "tracks_mixed"
    if any(token in text for token in ("gtf", "gff", "基因轨道", "基因注释")) and "hic" not in text and "hi-c" not in text:
        return "tracks_mixed"
    if any(token in text for token in ("bed区间", "增强子", "peak轨道", "区间轨道")) and "hic" not in text and "hi-c" not in text:
        return "tracks_mixed"
    if any(token in text for token in ("混合轨道", "多个轨道")):
        return "tracks_mixed"

    if "hic" in text or "hi-c" in text or "热图" in text or "foxj1" in text:
        if multi and any(token in text for token in ("三角", "triangle", "foxj1")):
            return "hic_triangle_multi"
        if multi and any(token in text for token in ("方形", "square")):
            return "hic_multi"
        if multi:
            # Generic Hi-C comparison keeps the current chart geometry when
            # it is known; otherwise choose the canonical square comparison.
            return "hic_multi"
        if any(token in text for token in ("方形", "square")):
            return "hic_square"
        return "hic_triangle"
    return None


def _chat_contextual_hic_comparison_type(
    message: str,
    session: FigureSession,
    workspace_selection: Optional[Dict[str, Any]],
) -> Optional[str]:
    """Resolve a generic comparison request from the active figure and checked HIC files."""
    text = re.sub(r"\s+", "", str(message or "")).casefold()
    if not any(token in text for token in ("对比", "比较", "样本对比", "comparison")):
        return None
    if any(token in text for token in ("tad", "loop", "compartment", "区室", "边界", "绝缘")):
        return None
    selection = workspace_selection if isinstance(workspace_selection, dict) else {}
    selected_paths = [
        str(path) for path in selection.get("selected_paths", [])
        if isinstance(path, str) and path.strip()
    ]
    hic_paths = [
        path for path in selected_paths
        if re.search(r"(?i)\.(?:mcool|cool)$", re.split(r"[\\/]", path)[-1])
    ]
    if len(hic_paths) < 2:
        return None
    current = str(session.current_spec.get("figure_type") or "")
    if current in {"hic_triangle", "hic_triangle_multi"}:
        return "hic_triangle_multi"
    return "hic_multi"


def _chat_path_parent(raw_path: str) -> str:
    """Get a parent path while preserving Windows spelling on any host."""
    value = str(raw_path or "").strip().strip("'\"")
    if not value:
        return value
    if value.endswith(("/", "\\")):
        return value.rstrip("/\\")
    match = re.match(r"^(.*)[\\/]([^\\/]+)$", value)
    return match.group(1) if match else value


def _chat_extract_paths(message: str) -> tuple[list[str], Optional[str]]:
    """Extract explicit data files (or a directory) from a chat sentence.

    Chat-driven workflows may start from a companion file rather than a
    matrix: for example, a user can provide a ``boundaries.tsv`` or a
    ``signal.bw`` path.  Keep the full path as an explicit input and use its
    parent only as the scan root, so the normal contract validator still
    decides whether the file is valid for the requested CFIZZ workflow.
    """
    text = str(message or "")
    quoted = re.findall(r"['\"]([^'\"]+)['\"]", text)
    # Pasted Windows/POSIX directories are often not quoted.  Capture a
    # path-looking token up to whitespace or Chinese/ASCII sentence
    # punctuation; quoted paths above still support spaces in directory
    # names without ambiguity.
    unquoted_paths = re.findall(
        r"(?i)(?:(?:[a-z]:[\\/])|(?:/)|(?:\.\.?[\\/]))[^\s，。；,;]+",
        text,
    )
    data_pattern = re.compile(
        r"(?i)(?:(?:[a-z]:[\\/])|(?:/)|(?:\.\.?[\\/])|(?:demo[\\/])|(?:data[\\/]))"
        r"[^\s，。；,;]+?\.(?:mcool|cool|tsv|bed|bedpe|bw|bigwig|gtf|gff|gff3|npy)(?:\b|$)"
    )
    supported_suffix = re.compile(r"(?i)\.(?:mcool|cool|tsv|bed|bedpe|bw|bigwig|gtf|gff|gff3|npy)$")
    explicit: list[str] = []
    for candidate in quoted + unquoted_paths + data_pattern.findall(text):
        if supported_suffix.search(candidate.strip()):
            if candidate.strip() not in explicit:
                explicit.append(candidate.strip())

    directory: Optional[str] = None
    for candidate in quoted + unquoted_paths:
        value = candidate.strip()
        if value and not supported_suffix.search(value) and ("/" in value or "\\" in value):
            directory = value
            break
    if directory is None:
        # Relative project/data paths are common in the browser.  Keep this
        # deliberately conservative so ordinary prose is not mistaken for a
        # directory; absolute paths and quoted paths remain fully supported.
        match = re.search(
            r"(?i)((?:demo|data|cases|examples)[\\/][^\s，。；,;]+(?:[\\/][^\s，。；,;]+)*)",
            text,
        )
        if match:
            value = match.group(1).rstrip("，。；,;.)]")
            if not supported_suffix.search(value):
                directory = value
    if explicit and directory is None:
        directory = _chat_path_parent(explicit[0])
    return explicit, directory


def _chat_workflow_request(
    message: str,
    history: list[Dict[str, str]],
    session: FigureSession,
    *,
    figure_type_override: Optional[str] = None,
    allow_without_draw_words: bool = False,
    workspace_selection: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Parse a chat-only workflow request before the general AI intent path."""
    selection = workspace_selection if isinstance(workspace_selection, dict) else {}
    compact = re.sub(r"\s+", "", str(message or "")).casefold()
    figure_type = figure_type_override or _chat_workflow_type(message)
    contextual_comparison_type = _chat_contextual_hic_comparison_type(message, session, selection)
    explicit_geometry = any(token in compact for token in ("三角", "triangle", "方形", "square"))
    if contextual_comparison_type and (
        figure_type is None
        or (figure_type in {"hic_multi", "hic_triangle_multi"} and not explicit_geometry)
    ):
        figure_type = contextual_comparison_type
    explicit_paths, directory = _chat_extract_paths(message)
    draw_words = ("画", "绘制", "生成", "可视化", "出图", "plot", "draw", "visualiz", "workflow")
    # A short answer such as “TAD 图吧” or “就选三角 Hi-C 热图” is an
    # explicit catalogue choice even though it does not repeat the verb
    # “生成”.  Previously it fell through to the language model, which could
    # then bind stale sources from the current figure instead of the user's
    # analysis scope.
    choice_words = ("吧", "就这个", "就它", "选这个", "用这个", "要这个", "来一个", "来张")
    explicit_figure_choice = any(token in compact for token in choice_words)
    if figure_type is None or (
        not allow_without_draw_words
        and not (
            any(token in compact for token in draw_words)
            or explicit_figure_choice
            or "figure_type=" in compact
        )
    ):
        return None

    # The persistent data browser is the most precise source of pronouns such
    # as “这两个” because it records the files the user has actually checked.
    # Keep paths out of the model prompt, but bind them locally here.
    selected_paths = [value.strip() for value in selection.get("selected_paths", []) if isinstance(value, str) and value.strip()]
    source_paths = [value.strip() for value in selection.get("source_paths", []) if isinstance(value, str) and value.strip()]
    if directory is None and not explicit_paths and selected_paths:
        # Browser-selected paths form a candidate pool, not an exact workflow
        # binding.  A broad analysis scope can legitimately contain two Hi-C
        # matrices, loop calls and E1 tables while a single-sample figure needs
        # only one matrix.  The contract selector below projects this pool to
        # the inputs needed by the requested figure.
        directory = str(selection.get("dataset_path") or (source_paths[0] if source_paths else _chat_path_parent(selected_paths[0]))).strip()

    # “这个目录/上面的路径” can refer to the latest path-bearing user
    # message, which makes a second turn such as “然后画 TAD 图” natural.
    if directory is None and not explicit_paths:
        # A path-only turn followed by “画双样本 TAD 图” is a normal
        # conversational workflow.  First prefer explicit references, then
        # fall back to the most recent path-bearing user turn.  The pending
        # confirmation below always shows the selected root and files, so the
        # user can verify the inferred reference before anything is rendered.
        reference_tokens = ("这个目录", "该目录", "上面的路径", "刚才的路径", "当前数据")
        # Once the user has supplied a path in an earlier turn, a subsequent
        # request such as “然后画双样本三角 Hi-C 对比图” should naturally
        # reuse that path even when they do not repeat “这个目录”.  The
        # confirmation card still exposes the inferred root and exact files,
        # so this convenience never hides which inputs will be used.
        use_history = (
            any(token in compact for token in reference_tokens)
            or allow_without_draw_words
            or any(token in compact for token in draw_words)
        )
        if use_history:
            for entry in reversed(history):
                if entry.get("role") != "user":
                    continue
                old_explicit, old_directory = _chat_extract_paths(entry.get("content", ""))
                if old_explicit:
                    explicit_paths, directory = old_explicit, _chat_path_parent(old_explicit[0])
                    break
                if old_directory:
                    directory = old_directory
                    break
    if directory is None and not explicit_paths:
        # A current FigureSpec may already provide a data root.  This is only
        # a fallback for conversational follow-up; a first request still
        # needs a path so the user sees exactly what will be used.
        source_paths = [str(source.get("path")) for source in session.current_spec.get("data_sources", []) if source.get("path")]
        if source_paths and any(token in compact for token in ("当前图", "当前数据", "这个图", "继续")):
            directory = _chat_path_parent(source_paths[0])
        else:
            return None

    region = SimpleIntentInterpreter._parse_region(message)
    resolution = SimpleIntentInterpreter._parse_resolution(message)
    gene: Optional[str] = None
    gene_phrase = re.search(r"(?i)(?:基因|gene)\s*(?:是|为|叫|用|附近|区域)?\s*([A-Za-z][A-Za-z0-9_.-]{1,})", message)
    if gene_phrase:
        candidate = gene_phrase.group(1)
        if candidate.casefold() not in {"区域", "附近", "轨道", "图", "annotation"}:
            gene = candidate
    if gene is None and any(token in message for token in ("基因", "gene")):
        uppercase = re.findall(r"\b[A-Z][A-Z0-9-]{1,}\b", message)
        ignored = {"HIC", "CFIZZ", "TAD", "LOOP", "BED", "GTF", "GFF", "API", "DNA", "RNA"}
        gene = next((value for value in uppercase if value not in ignored), None)

    return {
        "figure_type": figure_type,
        "explicit_paths": explicit_paths,
        "candidate_paths": selected_paths,
        "dataset_path": directory,
        "query": region or gene,
        "gene": None if region else gene,
        "region": region,
        "resolution": resolution,
        "message": message,
        "source_paths": source_paths,
        "reference_build": str(selection.get("reference_build") or "hg38"),
        "file_overrides": selection.get("file_overrides") if isinstance(selection.get("file_overrides"), dict) else {},
    }


def _chat_file_key(path: str) -> str:
    return str(path).replace("\\", "/").rstrip("/").casefold()


def _chat_match_selected_file(scan: DatasetScan, raw_path: str, inspector: DataInspector, project_root: Path):
    value = str(raw_path or "").strip().strip("'\"")
    candidate = inspector.platform_path(value).expanduser()
    if not candidate.is_absolute():
        candidate = project_root / candidate
    try:
        resolved = candidate.resolve()
    except OSError:
        resolved = candidate
    wanted = {_chat_file_key(str(resolved)), _chat_file_key(value), _chat_file_key(Path(value).name)}
    for item in scan.files:
        keys = {_chat_file_key(item.path), _chat_file_key(item.name)}
        try:
            keys.add(_chat_file_key(str(Path(item.path).resolve())))
        except OSError:
            pass
        if wanted & keys:
            return item
    return None


_CHAT_COMPANION_KINDS = {
    "compartment": "compartment",
    "oe": "oe",
    "insulation": "insulation",
    "boundaries": "boundaries",
    "loops": "loops",
}
_CHAT_TRACK_ROLES = {"signal", "gene_annotation", "intervals"}


def _chat_sample_key(value: Any) -> str:
    """Normalize a sample label for conservative companion matching."""
    return re.sub(r"[^a-z0-9]+", "", str(value or "").casefold())


def _chat_candidate_for_anchor(
    anchor: Optional[Any],
    role: str,
    candidates: list[Any],
    selected_keys: set[str],
) -> Optional[Any]:
    """Return one unambiguous, sample-matched companion candidate.

    The browser's directory picker can show every file, but a conversational
    request must not silently choose a random resolution or another sample.
    Prefer the same companion discovered by CFIZZ's companion resolver; then
    use the sample labels emitted by :func:`scan_dataset`.  A tie is returned
    as ``None`` so the caller can ask the user to choose explicitly.
    """
    available = [
        candidate for candidate in candidates
        if _chat_file_key(candidate.path) not in selected_keys
    ]
    if not available:
        return None

    discovered_key: Optional[str] = None
    if anchor is not None and role in _CHAT_COMPANION_KINDS:
        try:
            discovered = discover_companion(anchor.path, _CHAT_COMPANION_KINDS[role])
        except (OSError, ValueError):
            discovered = None
        if discovered is not None:
            discovered_key = _chat_file_key(str(discovered.path))
            try:
                discovered_key = _chat_file_key(str(discovered.path.resolve()))
            except OSError:
                pass

    anchor_sample = _chat_sample_key(
        getattr(anchor, "sample", None) or (Path(anchor.path).stem if anchor is not None else "")
    )
    scored: list[tuple[int, Any]] = []
    for candidate in available:
        candidate_keys = {_chat_file_key(candidate.path), _chat_file_key(candidate.name)}
        try:
            candidate_keys.add(_chat_file_key(str(Path(candidate.path).resolve())))
        except OSError:
            pass
        candidate_sample = _chat_sample_key(
            getattr(candidate, "sample", None) or Path(candidate.path).stem
        )
        score = 0
        if discovered_key and discovered_key in candidate_keys:
            score += 100_000
        if anchor_sample and candidate_sample == anchor_sample:
            score += 1_000
        elif anchor_sample and candidate_sample and anchor_sample in candidate_sample:
            score += 700
        elif anchor_sample and candidate_sample and candidate_sample in anchor_sample:
            score += 500
        # These are useful tie-breakers only after the sample/discovery score;
        # they never make an unrelated sample look like a valid match.
        name = candidate.name.casefold()
        if role == "boundaries" and ".10b.boundaries" in name:
            score += 10
        if role == "loops" and ".loops." in name:
            score += 10
        scored.append((score, candidate))

    scored.sort(key=lambda value: (-value[0], value[1].name.casefold(), value[1].path.casefold()))
    if not scored or scored[0][0] <= 0:
        return None
    if len(scored) > 1 and scored[0][0] == scored[1][0]:
        return None
    return scored[0][1]


def _chat_auto_companion_allowed(figure_type: str, role: str) -> bool:
    """Whether chat may infer a regular companion for this workflow.

    Differential result files are intentionally never guessed from an HIC
    path: a normal boundary/loop table and a differential table can share the
    same suffix while representing different analyses.  The user must name
    those result files explicitly.  Ordinary single/multi-sample views can
    safely use the same CFIZZ companion discovery used by the HIC endpoint.
    """
    if "diff" in str(figure_type).casefold() or str(figure_type) in {
        "tad_diff_stacked", "loop_diff_stacked", "compartment_diff_scatter",
    }:
        return False
    return role in _CHAT_COMPANION_KINDS


def _chat_contract_error(item: Dict[str, Any], text: str) -> ValueError:
    return ValueError(f"“{item.get('label', '')}”{text}请在对话中明确给出文件路径，或回到数据面板选择文件。")


class _ChatWorkflowChoiceRequired(ValueError):
    """A single-input workflow has several valid files in the analysis scope."""

    def __init__(self, role: str, candidates: list[Any]):
        super().__init__("需要选择一个具体输入文件。")
        self.role = role
        self.candidates = candidates


def _chat_select_workflow_files(
    scan: DatasetScan,
    figure_type: str,
    explicit_paths: list[str],
    message: str,
    inspector: DataInspector,
    project_root: Path,
    candidate_paths: Optional[list[str]] = None,
) -> list[str]:
    """Select only the bounded inputs required by a chat-requested workflow."""
    item = FIGURE_TYPE_BY_ID.get(str(figure_type)) or {}
    contract = item.get("input_contract") or {}
    roles = contract.get("roles") or {}
    want_tracks = any(token in str(message).casefold() for token in ("轨道", "bigwig", "bw", "gtf", "gff", "bed", "多组学", "foxj1"))
    candidate_keys: set[str] = set()
    if candidate_paths:
        for raw_path in candidate_paths:
            matched = _chat_match_selected_file(scan, raw_path, inspector, project_root)
            if matched is not None and matched.usable:
                candidate_keys.add(_chat_file_key(matched.path))
        if not candidate_keys:
            raise ValueError("右侧当前分析范围中的文件已失效或不属于已导入数据，请在“选择文件”中重新应用选择。")
    selected_by_role: Dict[str, list[Any]] = {}
    usable_by_role: Dict[str, list[Any]] = {}
    for role in roles:
        candidates = [
            file for file in scan.files
            if file.usable and file.role == str(role) and _source_type_supports_role(file.type, file.role)
            and (not candidate_keys or _chat_file_key(file.path) in candidate_keys)
        ]
        candidates.sort(key=lambda file: (str(file.sample or "").casefold(), file.name.casefold(), file.path.casefold()))
        usable_by_role[str(role)] = candidates

    # Keep one ordered list for both explicit-path and directory-selection
    # branches. The explicit branch fills it while resolving companions;
    # the directory branch fills it from ``selected_by_role`` below.
    selected: list[str] = []

    # Explicit chat paths are authoritative, but they do not disable the
    # contract: required companions are completed only when CFIZZ can identify
    # an unambiguous same-sample file.  This is the key difference from the old
    # implementation, which passed a lone HIC path through and failed later in
    # the renderer with a missing insulation/loop/E1 input.
    if explicit_paths:
        for raw_path in explicit_paths:
            matched = _chat_match_selected_file(scan, raw_path, inspector, project_root)
            if matched is None or not matched.usable:
                raise ValueError(f"找不到可用的数据文件：{raw_path}。请确认路径属于扫描目录，或直接提供所在目录。")
            if matched.path not in selected:
                selected.append(matched.path)
                selected_by_role.setdefault(str(matched.role), []).append(matched)

        selected_keys = {_chat_file_key(path) for path in selected}
        hic_rule = roles.get("hic") or {}
        hic_min = int(hic_rule.get("min") or 0)
        hic_max = hic_rule.get("max")
        hic_items = selected_by_role.get("hic", [])
        hic_candidates = usable_by_role.get("hic", [])
        if hic_min and not hic_items:
            # A direct companion path (for example boundaries.tsv) can still
            # infer its matrix when the sample label is unique.  Never choose
            # between two unrelated HIC files without telling the user.
            hint = next(iter(selected_by_role.values()), [None])[0]
            candidate = _chat_candidate_for_anchor(hint, "hic", hic_candidates, selected_keys)
            if candidate is None:
                if len(hic_candidates) == 1:
                    candidate = hic_candidates[0]
                else:
                    raise _chat_contract_error(item, f"需要至少 {hic_min} 个 Hi-C 文件，当前路径无法唯一对应到 Hi-C。")
            selected.append(candidate.path)
            selected_by_role.setdefault("hic", []).append(candidate)
            selected_keys.add(_chat_file_key(candidate.path))
            hic_items = selected_by_role["hic"]
        if hic_min and len(hic_items) < hic_min:
            raise _chat_contract_error(item, f"至少需要 {hic_min} 个 Hi-C 文件，当前只明确选择了 {len(hic_items)} 个。")
        if hic_max is not None and len(hic_items) > int(hic_max):
            raise _chat_contract_error(item, f"最多只能选择 {int(hic_max)} 个 Hi-C 文件，当前选择了 {len(hic_items)} 个。")

        anchor_count = len(hic_items)
        for role, rule in roles.items():
            role = str(role)
            if role == "hic":
                continue
            rule = rule or {}
            minimum = int(rule.get("min") or 0)
            per_anchor = bool(rule.get("per_anchor"))
            current = len(selected_by_role.get(role, []))
            if minimum <= current:
                continue
            if not _chat_auto_companion_allowed(figure_type, role):
                label = str(rule.get("label") or role)
                raise _chat_contract_error(item, f"还需要明确选择 {label} 文件；差异分析不会自动猜测结果文件。")
            if per_anchor and anchor_count == 0:
                raise _chat_contract_error(item, f"需要先选择 Hi-C 样本，才能为每个样本配对 {role} 文件。")
            candidates = usable_by_role.get(role, [])
            anchors = hic_items if per_anchor else [hic_items[0] if hic_items else None]
            desired = anchor_count * max(1, minimum) if per_anchor else minimum - current
            added = 0
            for anchor in anchors:
                for _ in range(max(1, minimum) if per_anchor else desired):
                    candidate = _chat_candidate_for_anchor(anchor, role, candidates, selected_keys)
                    if candidate is None:
                        label = str(rule.get("label") or role)
                        raise _chat_contract_error(item, f"无法唯一找到与样本对应的 {label} 文件。")
                    selected.append(candidate.path)
                    selected_by_role.setdefault(role, []).append(candidate)
                    selected_keys.add(_chat_file_key(candidate.path))
                    added += 1
            if added < desired:
                label = str(rule.get("label") or role)
                raise _chat_contract_error(item, f"需要 {desired} 个 {label} 文件，但只找到 {added} 个可唯一配对的文件。")

        # Optional tracks are opt-in.  If the user says “加轨道/多组学” while
        # naming only the HIC path, add at most one same-sample candidate per
        # track role.  If they did not ask for tracks, leave optional roles
        # untouched so a bare Hi-C request stays a bare Hi-C request.
        if want_tracks:
            anchor = (selected_by_role.get("hic") or [None])[0]
            for role in _CHAT_TRACK_ROLES & set(roles):
                if selected_by_role.get(role):
                    continue
                candidate = _chat_candidate_for_anchor(anchor, role, usable_by_role.get(role, []), selected_keys)
                if candidate is not None:
                    selected.append(candidate.path)
                    selected_by_role.setdefault(role, []).append(candidate)
                    selected_keys.add(_chat_file_key(candidate.path))

        for group in contract.get("any_of") or []:
            group_roles = [str(role) for role in group.get("roles") or []]
            minimum = int(group.get("min") or 0)
            if sum(len(selected_by_role.get(role, [])) for role in group_roles) >= minimum:
                continue
            if want_tracks:
                anchor = (selected_by_role.get("hic") or [None])[0]
                for role in group_roles:
                    candidate = _chat_candidate_for_anchor(anchor, role, usable_by_role.get(role, []), selected_keys)
                    if candidate is None:
                        continue
                    selected.append(candidate.path)
                    selected_by_role.setdefault(role, []).append(candidate)
                    selected_keys.add(_chat_file_key(candidate.path))
                    break
            if sum(len(selected_by_role.get(role, [])) for role in group_roles) < minimum:
                labels = "、".join(str(role) for role in group_roles)
                raise _chat_contract_error(item, f"至少需要 {minimum} 个以下类型之一的文件：{labels}。")
        return selected

    hic_rule = roles.get("hic") or {}
    hic_candidates = usable_by_role.get("hic", [])
    hic_max = hic_rule.get("max")
    hic_min = int(hic_rule.get("min") or 0)
    if candidate_keys and hic_max is not None and int(hic_max) == 1 and len(hic_candidates) > 1:
        compact_message = re.sub(r"[^a-z0-9]+", "", str(message or "").casefold())
        named_candidates = []
        for candidate in hic_candidates:
            aliases = {
                re.sub(r"[^a-z0-9]+", "", str(candidate.name or "").casefold()),
                re.sub(r"[^a-z0-9]+", "", str(Path(candidate.name).stem).casefold()),
                re.sub(r"[^a-z0-9]+", "", str(candidate.sample or "").casefold()),
            }
            if any(alias and alias in compact_message for alias in aliases):
                named_candidates.append(candidate)
        if len(named_candidates) == 1:
            hic_candidates = named_candidates
            usable_by_role["hic"] = named_candidates
        else:
            raise _ChatWorkflowChoiceRequired("hic", hic_candidates)
    if hic_candidates:
        if hic_max is not None and int(hic_max) == hic_min:
            hic_count = hic_min
        elif hic_min >= 2:
            hic_count = hic_min
        else:
            hic_count = 1
        if len(hic_candidates) < hic_count:
            raise ValueError(f"“{item.get('label', figure_type)}”需要 {hic_count} 个可用 Hi-C 文件，当前目录只有 {len(hic_candidates)} 个。")
        selected_by_role["hic"] = hic_candidates[:hic_count]

    anchor_count = len(selected_by_role.get("hic", []))
    for role, rule in roles.items():
        role = str(role)
        if role == "hic":
            continue
        candidates = usable_by_role.get(role, [])
        minimum = int((rule or {}).get("min") or 0)
        per_anchor = bool((rule or {}).get("per_anchor"))
        if role in {"signal", "gene_annotation", "intervals"} and not want_tracks and minimum == 0:
            continue
        if per_anchor:
            desired = anchor_count * max(1, minimum)
        elif minimum:
            # Standalone track figures should preserve all matching tracks in
            # the user's analysis scope.  Other workflows keep the bounded
            # minimum required by their scientific contract.
            desired = len(candidates) if candidate_keys and role in _CHAT_TRACK_ROLES and "hic" not in roles else minimum
        else:
            # Optional tracks are opt-in from chat and are intentionally
            # bounded to one representative file per role unless paths are
            # explicitly named.
            if candidate_keys and role in _CHAT_TRACK_ROLES and "hic" not in roles:
                desired = len(candidates)
            else:
                desired = 1 if want_tracks and candidates else 0
        maximum = (rule or {}).get("max")
        if maximum is not None:
            desired = min(desired, int(maximum) * max(1, anchor_count) if per_anchor else int(maximum))
        if len(candidates) < desired:
            label = str((rule or {}).get("label") or role)
            raise ValueError(f"“{item.get('label', figure_type)}”需要 {desired} 个{label}文件，但目录中只有 {len(candidates)} 个可用文件。请上传或明确指定文件。")
        selected_by_role[role] = candidates[:desired]

    for role in roles:
        selected.extend(file.path for file in selected_by_role.get(str(role), []))
    if not selected:
        # Workflows without a Hi-C anchor (for example result-only
        # differential plots) still use the same contract-driven selector.
        selected = _default_workflow_selection_paths(scan, figure_type)
    if not selected:
        raise ValueError(f"目录中没有发现可用于“{item.get('label', figure_type)}”的输入文件。")
    return selected


def _chat_expand_scan_root(
    service: WorkspaceService,
    raw_root: str,
    explicit_paths: list[str],
    figure_type: str,
) -> Path:
    """Widen a chat scan to the CFIZZ experiment root when necessary.

    A user commonly pastes ``.../data/sample.mcool`` even though CFIZZ's
    generated insulation, loop, boundary, or E1 files live beside ``data``
    under ``1_3_hicviz_output``.  The UI's directory scanner sees the whole
    experiment, but a chat request used to scan only the HIC's parent and then
    reported a misleading missing-file error.  Expand only to the smallest
    common ancestor containing the HIC and discovered companions; plain Hi-C
    workflows retain their narrow scan root.
    """
    root = service.inspector.platform_path(raw_root).expanduser()
    if not root.is_absolute():
        root = service.project_root / root
    root = root.resolve()
    if root.is_file():
        root = root.parent

    item = FIGURE_TYPE_BY_ID.get(str(figure_type)) or {}
    roles = (item.get("input_contract") or {}).get("roles") or {}
    companion_roles = [
        str(role) for role, rule in roles.items()
        if str(role) in _CHAT_COMPANION_KINDS and int((rule or {}).get("min") or 0) > 0
    ]
    if not companion_roles:
        return root

    def resolved_input(raw_path: str) -> Optional[Path]:
        candidate = service.inspector.platform_path(raw_path).expanduser()
        if not candidate.is_absolute():
            candidate = service.project_root / candidate
        try:
            candidate = candidate.resolve()
        except OSError:
            return None
        return candidate if candidate.is_file() else None

    explicit_files = [path for raw_path in explicit_paths if (path := resolved_input(raw_path))]
    hic_paths = [
        path for path in explicit_files
        if path.suffix.casefold() in {".cool", ".mcool"}
    ]

    def find_hics(directory: Path) -> list[Path]:
        if not directory.exists() or not directory.is_dir():
            return []
        return sorted(
            (path for path in directory.rglob("*") if path.is_file() and path.suffix.casefold() in {".cool", ".mcool"}),
            key=lambda path: str(path).casefold(),
        )[:64]

    if not hic_paths:
        hic_paths = find_hics(root)
    # If a companion path was pasted from a nested result directory, look up
    # to three experiment parents for its HIC anchors.  This mirrors the
    # bounded search policy in companions._search_roots without scanning the
    # entire project tree.
    if not hic_paths:
        for parent in [root, *list(root.parents)[:3]]:
            candidates = find_hics(parent)
            if candidates:
                root = parent
                hic_paths = candidates
                break

    candidate_roots = [root]
    for hic_path in hic_paths:
        for role in companion_roles:
            try:
                companion = discover_companion(hic_path, _CHAT_COMPANION_KINDS[role])
            except (OSError, ValueError):
                companion = None
            if companion is not None:
                candidate_roots.append(companion.path.parent.resolve())
    try:
        common = Path(os.path.commonpath([str(path) for path in candidate_roots])).resolve()
    except (OSError, ValueError):
        common = root
    if common.is_file():
        common = common.parent
    return common


def _inherit_workflow_view(previous, spec, figure_type, *, keep_region, keep_resolution):
    """Carry edits across workflow rebuilds anchored to the same matrix."""
    def paths(figure):
        return {source["id"]: source.get("path") for source in figure["data_sources"]
                if source.get("type") in {"cool", "mcool"} and source.get("path")}

    old, new = paths(previous), paths(spec)
    if not set(old.values()).intersection(new.values()):
        return False
    if keep_region:
        spec["viewport"] = deepcopy(previous["viewport"])
        spec.setdefault("metadata", {})["viewport_selection"] = "explicit_user_region"
    if keep_resolution and not figure_type.startswith("compartment"):
        spec["analysis"]["resolution"] = previous["analysis"]["resolution"]
    if previous.get("figure_type") == figure_type:
        # build_integrated_spec starts with a generic figure type. Restore
        # the matched workflow before compiling its registered options.
        spec["figure_type"] = figure_type
        # Keep explicit display settings on rebuild. A different insulation
        # file can expose a different set of window columns.
        def insulation_files(figure):
            return {src.get("path") for src in figure["data_sources"] if src.get("type") == "insulation_tsv"}

        same_insulation = insulation_files(previous) == insulation_files(spec)
        options = deepcopy(previous.get("workflow_options") or {})
        if not same_insulation:
            options.pop("window_size", None)
        if options:
            spec["workflow_options"] = {**options, **(spec.get("workflow_options") or {})}
        for key in ("shared_color_scale", "mask_diagonal"):
            if key in previous["analysis"]:
                spec["analysis"][key] = previous["analysis"][key]
        for field in ("layout", "export"):
            if field in previous:
                spec[field] = deepcopy(previous[field])
        def layers(figure):
            sources = {src["id"]: src.get("path") for src in figure["data_sources"]}
            for panel in figure["panels"]:
                for layer in panel.get("layers", []):
                    path = sources.get(layer.get("source_id"))
                    if path:
                        yield (layer["kind"], path), layer
        prior = dict(layers(previous))
        for key, layer in layers(spec):
            if key not in prior:
                continue
            style = deepcopy(prior[key].get("style", {}))
            if not same_insulation or style.get("insulation_path") != layer.get("style", {}).get("insulation_path"):
                style.pop("window_size", None)
            for field in ("loops_path", "insulation_path"):
                if field in layer.get("style", {}) or not any(
                    src.get("path") == style.get(field) for src in spec["data_sources"]
                ):
                    style.pop(field, None)
            layer.setdefault("style", {}).update(style)
            if "label" in prior[key]:
                layer["label"] = prior[key]["label"]
    return keep_region


def _chat_prepare_workflow(
    service: WorkspaceService,
    session: FigureSession,
    request: Dict[str, Any],
) -> tuple[Dict[str, Any], list[str], list[Dict[str, Any]], Dict[str, Any]]:
    """Build a temporary spec exactly as the fixed workflow endpoint does."""
    figure_type = str(request["figure_type"])
    item = FIGURE_TYPE_BY_ID.get(figure_type)
    if item is None or not item.get("ready"):
        raise ValueError("该 CFIZZ 工作流未登记或当前不可执行。")
    raw_root = str(request.get("dataset_path") or "").strip()
    root = _chat_expand_scan_root(
        service, raw_root, list(request.get("explicit_paths") or []), figure_type,
    )
    source_paths = [str(root), *[str(value) for value in request.get("source_paths") or [] if value]]
    for source_path in _dataset_source_paths(str(root), source_paths):
        resolved_source = service.inspector.platform_path(source_path).expanduser()
        if not resolved_source.is_absolute():
            resolved_source = service.project_root / resolved_source
        try:
            resolved_source = resolved_source.resolve()
        except OSError:
            pass
        if resolved_source.exists():
            service.inspector.authorize_root(str(resolved_source if resolved_source.is_dir() else resolved_source.parent))
    reference_build = str(request.get("reference_build") or "hg38")
    scan = service.scan_dataset_sources(
        str(root),
        source_paths,
        build=reference_build,
        file_overrides=request.get("file_overrides") if isinstance(request.get("file_overrides"), dict) else {},
    )
    selected_paths = _chat_select_workflow_files(
        scan, figure_type, list(request.get("explicit_paths") or []), request.get("message", ""),
        service.inspector, service.project_root,
        candidate_paths=list(request.get("candidate_paths") or []),
    )
    selected_scan = select_dataset_files(scan, selected_paths)
    selected_scan = resolve_dataset_query(selected_scan, service.references, request.get("gene"), reference_build)
    bindings: list[Dict[str, Any]] = []
    pairing = ((item.get("input_contract") or {}).get("pairing") or {})
    if pairing:
        anchor_role = str(pairing.get("anchor_role") or "hic")
        companion_roles = [str(value) for value in pairing.get("companion_roles") or []]
        anchors = [file for file in selected_scan.files if file.usable and file.role == anchor_role]
        by_role: Dict[str, list[Any]] = {}
        for file in selected_scan.files:
            if file.usable:
                by_role.setdefault(file.role, []).append(file)
        bindings = _suggest_workflow_bindings(anchors, by_role, companion_roles)
        if len(bindings) != len(anchors):
            # Let the canonical validator produce the detailed “sample X is
            # missing role Y” message instead of silently pairing by order.
            prepare_workflow_selection(selected_scan, figure_type, [], False)
        selected_scan, normalized = prepare_workflow_selection(selected_scan, figure_type, bindings, True)
        bindings = normalized
    else:
        selected_scan, bindings = prepare_workflow_selection(selected_scan, figure_type, [], False)

    workflow_resolution = request.get("resolution")
    if figure_type == "compartment_multi":
        grids = {
            _feature_grid_resolution(file.path, service.inspector)
            for file in selected_scan.files if file.usable and file.role == "compartment"
        }
        if None in grids or len(grids) != 1:
            raise ValueError("各样本 E1 文件必须具有一致且可识别的网格分辨率。")
        workflow_resolution = grids.pop()
    requires_hic = _workflow_requires_hic(figure_type)
    if not requires_hic:
        selected_scan = replace(
            selected_scan,
            missing=[message for message in selected_scan.missing if "cool" not in message.lower() and "mcool" not in message.lower()],
        )
        spec = build_workflow_spec(
            selected_scan, session.session_id, figure_type, service.references,
            gene=request.get("gene"), build=reference_build, resolution=workflow_resolution,
        )
    else:
        spec = build_integrated_spec(
            selected_scan, session.session_id, service.references,
            gene=request.get("gene"), build=reference_build, resolution=workflow_resolution,
        )
    if bindings:
        spec.setdefault("metadata", {})["workflow_bindings"] = bindings
    if request.get("gene") and not request.get("region") and _gene_span(request.get("message", "")):
        location = service.references.locate_gene(request["gene"], reference_build)
        if location:
            start, end = _gene_bounds(location.start, location.end, request["message"])
            spec["viewport"].update(start=start, end=end)
    inherited = _inherit_workflow_view(
        session.current_spec, spec, figure_type,
        keep_region=not (request.get("region") or request.get("gene")),
        keep_resolution=not request.get("resolution"),
    )
    if request.get("region"):
        chrom, start, end = request["region"]
        spec.setdefault("viewport", {}).update({
            "chrom": chrom, "start": int(start), "end": int(end),
            "focus_label": f"{chrom}:{int(start):,}-{int(end):,}",
        })
        spec.setdefault("metadata", {})["viewport_selection"] = "explicit_user_region"
    elif requires_hic and not request.get("gene") and not inherited:
        _auto_default_viewport(spec, figure_type, service.inspector)

    working = FigureSession(f"{session.session_id}_chat_workflow", spec, validator=service.validator)
    source_ids = [str(source.get("id")) for source in spec.get("data_sources", []) if source.get("id")]
    workflow_intent = IntentResult(
        "workflow", f"准备执行 CFIZZ 工作流：{item['label']}。",
        {"workflow_request": {"figure_type": figure_type, "source_ids": source_ids, "options": {}}},
        planner="chat:workflow",
    )
    resolved = _resolve_ai_workflow_intent(working, workflow_intent)
    if resolved.action != "patch" or not resolved.patch:
        raise ValueError(resolved.reply)
    patch = _augment_compartment_patch(resolved.patch, working.current_spec, service.inspector)
    working.apply_patch(patch)
    return working.current_spec, selected_paths, bindings, item


def _chat_workflow_confirmation(
    service: WorkspaceService,
    session: FigureSession,
    request: Dict[str, Any],
    language: str = "zh-CN",
) -> IntentResult:
    """Prepare a workflow or request a missing input choice."""
    english = language == "en"
    figure_type = request.get("figure_type")
    if figure_type in ARCHIVED_REGION_TYPES:
        return IntentResult("clarify", _archived_region_reply(figure_type, language), planner="chat:archived-region")
    try:
        spec, selected_paths, bindings, item = _chat_prepare_workflow(service, session, request)
    except _ChatWorkflowChoiceRequired as exc:
        item = FIGURE_TYPE_BY_ID.get(str(request.get("figure_type"))) or {}
        options = [
            {
                "path": str(candidate.path),
                "name": str(candidate.name),
                "sample": str(candidate.sample or Path(candidate.name).stem),
            }
            for candidate in exc.candidates
        ]
        service.pending_actions[session.session_id] = {
            "kind": "workflow_choice",
            "request": deepcopy(request),
            "role": exc.role,
            "options": options,
        }
        option_text = "；".join(
            f"{index}. {option['sample']}（{option['name']}）"
            for index, option in enumerate(options, start=1)
        )
        return IntentResult(
            "clarify",
            (f"This figure uses one Hi-C file. Choose a sample: {option_text}. Reply with its sample name, file name, first/second, both samples or cancel." if english else
             f"“{item.get('label', request.get('figure_type'))}”一次使用 1 个 Hi-C 文件。请选择：{option_text}。"
             "直接回复样本名、文件名，或“第一个/第二个”；也可回复“两个都要”、改成多样本对比或“取消”。"),
            planner="chat:workflow",
        )
    except PermissionError:
        return IntentResult(
            "clarify",
            ("Some selected files are not authorized. Open Import / manage data in the right pane, refresh their source, and select the files again." if english else
             "当前分析范围中有文件尚未授权或授权已失效。请打开右侧“导入 / 管理数据”，刷新对应数据源后重新选择文件。"),
            planner="chat:workflow",
        )
    except (OSError, ValueError) as exc:
        return IntentResult("clarify", (f"The workflow could not start: {english_message(str(exc))}" if english else f"我识别到了这个绘图请求，但固定 CFIZZ 工作流暂时不能执行：{exc}"), planner="chat:workflow")
    viewport = spec.get("viewport") or {}
    region = f"{viewport.get('chrom', '—')}:{int(viewport.get('start', 0)):,}-{int(viewport.get('end', 0)):,}"
    resolution = (spec.get("analysis") or {}).get("resolution")
    names = "、".join(Path(path).name for path in selected_paths)
    pairing_text = ""
    if bindings:
        pairs = []
        for binding in bindings:
            companions = "、".join(Path(value).name for value in (binding.get("companions") or {}).values())
            pairs.append(f"{Path(binding.get('anchor_path', '')).name} → {companions}")
        pairing_text = "\n样本配对：" + "；".join(pairs)
    pending = {
        "kind": "workflow",
        "spec": deepcopy(spec),
        "summary": f"使用聊天选择的数据生成 {item['label']}",
        "apply_reply": (
            f"已开始生成“{item['label']}”。使用文件：{names}；"
            f"区域：{region}；分辨率：{int(resolution):,} bp。{pairing_text}"
        ),
    }
    if english:
        label = next(entry["label"] for entry in figure_type_catalog("en") if entry["id"] == item["id"])
        pending["summary"] = f"Built {label} from selected data"
        pairing_text = "\nSample pairings: " + "; ".join(pairs) if bindings else ""
        pending["apply_reply"] = f"Started {label}. Files: {names}. Region: {region}. Resolution: {int(resolution):,} bp.{pairing_text}"
    if item["id"] == "tad_insulation":
        style = next(layer["style"] for panel in spec["panels"] for layer in panel["layers"]
                     if layer["kind"] == "hic")
        if "window_size" in style:
            window = format_insulation_windows((style["window_size"],))
            pending["apply_reply"] += (
                f"\nTAD boundaries use the {window} insulation window."
                if english else f"\nTAD 边界使用 {window} 的绝缘分数窗口。"
            )
    # Drawing is reversible and has no external side effect, so an explicit
    # figure request should start immediately.  The old extra “reply 确认”
    # step made the title change while leaving the canvas empty and was
    # especially confusing after the user had already selected a sample.
    return IntentResult(
        "workflow_apply",
        pending["apply_reply"],
        {"workflow_pending": pending},
        planner="chat:workflow",
    )


def _chat_resolve_workflow_choice(pending: Dict[str, Any], message: str) -> Optional[str]:
    """Resolve a one-turn sample/file answer for a pending workflow choice."""
    options = pending.get("options") if isinstance(pending.get("options"), list) else []
    compact = re.sub(r"\s+", "", str(message or "").casefold())
    latin_compact = re.sub(r"[^a-z0-9]+", "", compact)
    ordinals = {
        "first": 0, "second": 1, "third": 2,
        "第一个": 0, "第1个": 0, "第一个hic文件": 0, "第一个样本": 0,
        "第二个": 1, "第2个": 1, "第二个hic文件": 1, "第二个样本": 1,
        "第三个": 2, "第3个": 2, "第三个hic文件": 2, "第三个样本": 2,
    }
    for token, index in ordinals.items():
        if token in compact and index < len(options):
            return str(options[index].get("path") or "") or None
    matches: list[str] = []
    for option in options:
        aliases = {
            re.sub(r"[^a-z0-9]+", "", str(option.get("name") or "").casefold()),
            re.sub(r"[^a-z0-9]+", "", str(Path(str(option.get("name") or "")).stem).casefold()),
            re.sub(r"[^a-z0-9]+", "", str(option.get("sample") or "").casefold()),
        }
        if any(
            alias and (alias in latin_compact or (len(latin_compact) >= 3 and latin_compact in alias))
            for alias in aliases
        ):
            matches.append(str(option.get("path") or ""))
    unique = [path for path in dict.fromkeys(matches) if path]
    return unique[0] if len(unique) == 1 else None


def _auto_default_viewport(spec: Dict[str, Any], figure_type: str, inspector: DataInspector) -> None:
    """Choose a data-backed default viewport for a new CFIZZ workflow.

    The range precedence is deliberately explicit:

    1. an entered gene or genomic interval (``focus_label``) is authoritative;
    2. exact feature files selected for this figure provide event/anchor
       ranges using the same helpers as the official CFIZZ examples;
    3. when no feature file is selected, keep the neutral 0--2 Mb starter
       range and explain that choice in metadata.

    This prevents a directory-wide companion search from choosing a different
    sample's result and replaces the old one-size-fits-all 20 Mb window.
    """
    viewport = spec.get("viewport") or {}
    if viewport.get("focus_label") or (spec.get("metadata") or {}).get("viewport_selection") == "explicit_user_region":
        metadata = spec.setdefault("metadata", {})
        metadata["viewport_selection"] = "explicit_user_region"
        return
    kind = _viewport_feature_kind(figure_type)
    if kind is None:
        return
    source = next((item for item in spec.get("data_sources", []) if item.get("type") in {"cool", "mcool"}), None)
    if not source:
        return
    chrom = str(viewport.get("chrom") or "")
    start = int(viewport.get("start", 0))
    end = int(viewport.get("end", 2_000_000))
    feature_paths = _selected_feature_paths(spec, kind, inspector)
    # Prefer the resolution encoded in those *selected* files over a stale UI
    # default.  ``analysis.resolution`` is intentionally only a fallback: the
    # official CFIZZ readers reject intervals whose length is not divisible by
    # the feature's bin width.
    resolution_candidates: list[int] = []
    for feature_path in feature_paths:
        value = (
            _feature_grid_resolution(feature_path, inspector)
            if kind == "compartment"
            else companion_resolution(feature_path)
        )
        if value:
            resolution_candidates.append(int(value))
    analysis_resolution = (spec.get("analysis") or {}).get("resolution")
    try:
        resolution = int(analysis_resolution)
    except (TypeError, ValueError):
        resolution = 10_000
    if resolution_candidates:
        unique_resolutions = sorted(set(resolution_candidates))
        # If multiple selected files disagree, let the adapter emit its more
        # specific pairing error.  For viewport selection, using the finest
        # common-looking value keeps coordinates aligned instead of crashing
        # on ``resolution='auto'``.
        resolution = unique_resolutions[0]
    if not feature_paths:
        metadata = spec.setdefault("metadata", {})
        metadata["viewport_selection"] = "neutral_default"
        metadata["viewport_reason"] = f"未选中可用于 {kind} 范围推断的 CFIZZ 结果，保留 chr1 起始 2 Mb；可在对话中指定基因或范围。"
        return
    suggestion = suggest_selected_viewport(
        feature_paths,
        chrom,
        start,
        end,
        kind=kind,
        figure_type=figure_type,
        resolution=resolution,
    )
    viewport["start"], viewport["end"] = int(suggestion.start), int(suggestion.end)
    spec["viewport"] = viewport
    metadata = spec.setdefault("metadata", {})
    metadata["viewport_selection"] = suggestion.method
    metadata["viewport_reason"] = suggestion.reason
    metadata["viewport_sources"] = list(suggestion.source_paths)
    metadata["viewport_resolution"] = int(resolution)


def _resolve_ai_workflow_intent(session: FigureSession, intent: IntentResult) -> IntentResult:
    """Bind an AI-selected workflow to the current validated FigureSpec.

    This resolver never draws and never accepts an arbitrary entrypoint.  It
    only compiles catalogue IDs into existing FigurePatch operations; the
    render adapter remains the sole gateway to official CFIZZ APIs.
    """
    request = (intent.patch or {}).get("workflow_request", {})
    figure_type = request.get("figure_type")
    item = FIGURE_TYPE_BY_ID.get(str(figure_type))
    if item is None or not item.get("ready"):
        return IntentResult("clarify", "该可视化没有登记为可执行的 CFIZZ 工作流。", planner=intent.planner)

    spec = session.current_spec
    sources = spec.get("data_sources", [])
    hic_count = sum(source.get("type") in {"cool", "mcool"} for source in sources)
    track_count = sum(source.get("type") in {"bigwig", "gtf", "gff", "bed"} for source in sources)
    target_type = None
    source_ids = request.get("source_ids") or []
    known_source_ids = {source.get("id") for source in sources}
    if any(source_id not in known_source_ids for source_id in source_ids):
        return IntentResult(
            "clarify", "AI 选择了当前图中不存在的数据源，请重新提供文件或扫描实验目录。",
            planner=f"{intent.planner}:workflow-inputs",
        )
    selected_sources = [source for source in sources if not source_ids or source.get("id") in source_ids]
    selected_hics = [source for source in selected_sources if source.get("type") in {"cool", "mcool"}]
    minimum_hics = {
        "hic_multi": 2, "compartment_multi": 2, "loop_integrated_multi": 2, "tad_multi": 2,
        "loop_multi": 2, "loop_apa_multi": 2,
        "tad_diff_pileup": 2, "loop_diff_apa": 2,
    }.get(str(figure_type), 0)
    hic_workflows = {
        "compartment_saddle", "tad_boundary_pileup", "tracks_integrated",
        "tad_diff_pileup", "loop_diff_apa",
    }
    if minimum_hics and len(selected_hics) < minimum_hics:
        return IntentResult(
            "clarify", f"“{item['label']}”至少需要 {minimum_hics} 个已绑定的 cool/mcool 样本。请添加文件或扫描实验目录。",
            planner=f"{intent.planner}:workflow-inputs",
        )
    if figure_type in hic_workflows and not selected_hics:
        return IntentResult(
            "clarify", f"“{item['label']}”需要已绑定的 cool/mcool 数据源。请提供文件或实验目录。",
            planner=f"{intent.planner}:workflow-inputs",
        )
    track_types = {source.get("type") for source in selected_sources}
    required_track_types = {
        "tracks_signal": {"bigwig"}, "tracks_genes": {"gtf", "gff"},
        "tracks_intervals": {"bed"}, "tracks_mixed": {"bigwig", "gtf", "gff", "bed"},
    }
    if figure_type in required_track_types and not (track_types & required_track_types[str(figure_type)]):
        return IntentResult(
            "clarify", f"“{item['label']}”缺少匹配的轨道数据：{'、'.join(item.get('requires') or [])}。",
            planner=f"{intent.planner}:workflow-inputs",
        )
    if figure_type in DIRECT_FIGURE_TYPE_IDS:
        target_type = figure_type
    elif figure_type in FIGURE_TYPE_BY_ID:
        # Conversation workflows are first-class registered FigureSpec types.
        # The adapter performs the final role/sample binding and is the only
        # component allowed to dispatch the public CFIZZ API.
        target_type = figure_type

    if target_type is None:
        requirements = "、".join(item.get("requires") or []) or "相应的 CFIZZ 输入数据"
        return IntentResult(
            "clarify",
            f"可以用 {item['entrypoint']} 生成“{item['label']}”，但当前会话还没有绑定完整输入：{requirements}。"
            "请提供文件或实验目录；Agent 会先验证和匹配样本，再调用该 CFIZZ 接口。",
            planner=f"{intent.planner}:workflow-inputs",
        )

    operations = [{"op": "update", "target_kind": "figure", "field": "figure_type", "value": target_type}]
    if figure_type in {"hic_multi", "tad_multi", "loop_multi"}:
        hic_layers = [layer for panel in spec.get("panels", []) for layer in panel.get("layers", []) if layer.get("kind") == "hic"]
        for index, layer in enumerate(hic_layers):
            operations.extend([
                {"op": "update", "target_kind": "layer", "target_id": layer["id"], "field": "style.triangle_ratio", "value": 1},
                {"op": "update", "target_kind": "layer", "target_id": layer["id"], "field": "style.flip_vertical", "value": bool(index % 2) if figure_type == "loop_multi" or len(hic_layers) == 2 else False},
            ])
    options = dict(spec.get("workflow_options") or {}) if spec.get("figure_type") == target_type else {}
    options.update(request.get("options") or {})
    operations.extend([
        {"op": "update", "target_kind": "figure", "field": "workflow_source_ids", "value": source_ids},
        {"op": "update", "target_kind": "figure", "field": "workflow_options", "value": options},
    ])
    operations.append({"op": "update", "target_kind": "figure", "field": "title", "value": item["label"]})
    return IntentResult(
        "patch", intent.reply,
        {"summary": f"切换到 {item['label']}", "operations": operations},
        planner=f"{intent.planner}:workflow",
    )


def _augment_compartment_patch(patch: Dict[str, Any], spec: Dict[str, Any], inspector: DataInspector) -> Dict[str, Any]:
    """Add data-backed defaults when a conversation changes figure type.

    The name is kept for API compatibility with older callers, but the helper
    now handles every feature-driven type.  Compartment keeps its historical
    broad E1 window when a direct Hi-C session has no explicitly selected E1;
    TAD/Loop switches use the exact selected files and the official range
    algorithms instead of rediscovering an arbitrary neighbour.
    """
    result = deepcopy(patch)
    operations = result.get("operations", [])
    switch_values = [
        operation.get("value")
        for operation in operations
        if operation.get("op") == "update"
        and operation.get("target_kind") == "figure"
        and operation.get("field") == "figure_type"
    ]
    target_type = str(switch_values[-1] if switch_values else spec.get("figure_type") or "")
    if target_type in {"tad_insulation", "tad_multi"} and switch_values:
        selected = next((op["value"] for op in operations if op.get("field") == "workflow_source_ids"), [])
        inputs = [item for item in spec["data_sources"] if not selected or item["id"] in selected]
        paths = _selected_feature_paths({"data_sources": inputs}, "insulation", inspector)
        grids = {companion_resolution(path, inspector.inspect(path, "insulation_tsv").metadata) for path in paths}
        grids.discard(None)
        if len(grids) > 1:
            raise ValueError("所选 insulation 文件的 bin 宽度不一致，无法比较。")
        if grids and spec["analysis"].get("resolution") not in grids:
            operations.append({"op": "update", "target_kind": "analysis", "field": "resolution", "value": grids.pop()})
        if paths and target_type == "tad_insulation":
            defaults = _tad_style_defaults(paths)
            for panel in spec.get("panels", []):
                for layer in panel.get("layers", []):
                    if layer.get("kind") != "hic":
                        continue
                    for key, value in defaults.items():
                        if key not in layer.get("style", {}):
                            operations.append({"op": "update", "target_kind": "layer",
                                               "target_id": layer["id"], "field": "style." + key, "value": value})
    if target_type == "compartment_saddle":
        feature_paths = _selected_feature_paths(spec, "compartment", inspector)
        resolutions = sorted({
            int(value)
            for path in feature_paths
            if (value := _feature_grid_resolution(path, inspector))
        })
        if len(resolutions) > 1:
            values = "、".join(f"{value:,} bp" for value in resolutions)
            raise ValueError(f"所选 E1 文件的分辨率不一致（{values}），不能生成 Compartment Saddle。")
        try:
            current_resolution = int((spec.get("analysis") or {}).get("resolution") or 0)
        except (TypeError, ValueError):
            current_resolution = 0
        if resolutions and current_resolution != resolutions[0]:
            operations.append({
                "op": "update",
                "target_kind": "analysis",
                "field": "resolution",
                "value": resolutions[0],
            })
    switches = any(value == "compartment" for value in switch_values)
    is_compartment = switches or spec.get("figure_type") == "compartment"
    if not is_compartment:
        # Conversation/UI switches to TAD or Loop should receive the same
        # automatic range as a freshly created workflow.  Use a temporary spec
        # so explicit user regions remain untouched and do not mutate the
        # session before validation.
        for target_type in switch_values:
            if not isinstance(target_type, str) or target_type == "compartment":
                continue
            preview = deepcopy(spec)
            preview["figure_type"] = target_type
            _auto_default_viewport(preview, target_type, inspector)
            old_view = spec.get("viewport") or {}
            new_view = preview.get("viewport") or {}
            if (
                not (old_view.get("focus_label"))
                and (new_view.get("start"), new_view.get("end"))
                != (old_view.get("start"), old_view.get("end"))
            ):
                operations.extend([
                    {"op": "update", "target_kind": "viewport", "field": "start", "value": int(new_view["start"])},
                    {"op": "update", "target_kind": "viewport", "field": "end", "value": int(new_view["end"])},
                ])
            break
        return result

    hic_source = next((source for source in spec.get("data_sources", []) if source.get("type") in {"cool", "mcool"}), None)
    if hic_source is None:
        return result
    feature_paths = _selected_feature_paths(spec, "compartment", inspector)
    companion = None
    if feature_paths:
        companion = Path(feature_paths[0])
    else:
        # A direct ``from-hic`` session may intentionally start with only a
        # matrix.  Keep the legacy convenience fallback for this explicit
        # compartment switch; dataset workflows never reach it because their
        # selected E1 source is already in the FigureSpec.
        discovered = discover_companion(inspector.resolve_path(hic_source["path"]), "compartment")
        companion = discovered.path if discovered is not None else None
    if companion is None:
        return result
    resolved_companion_resolution = None
    try:
        resolved_companion_resolution = companion_resolution(companion)
    except (ImportError, OSError, ValueError):
        resolved_companion_resolution = None
    if switches and resolved_companion_resolution:
        operations.append({"op": "update", "target_kind": "analysis", "field": "resolution", "value": resolved_companion_resolution})
    hic_label = Path(inspector.resolve_path(hic_source["path"])).stem
    expected_title = f"{hic_label} A/B compartment"
    if spec.get("title") != expected_title:
        operations.append({"op": "update", "target_kind": "figure", "field": "title", "value": expected_title})
    viewport = spec.get("viewport", {})
    focus_label = str(viewport.get("focus_label") or "")
    # A gene name and a chromosome/range are both explicit user choices.
    # Automatic broad compartment windows are only appropriate when no focus
    # was supplied at all.
    explicit_region = bool(focus_label)
    if feature_paths:
        suggestion = suggest_selected_viewport(
            feature_paths,
            str(viewport.get("chrom")),
            int(viewport.get("start", 0)),
            int(viewport.get("end", 2_000_000)),
            kind="compartment",
            figure_type="compartment",
            resolution=resolved_companion_resolution or int((spec.get("analysis") or {}).get("resolution") or 100_000),
        )
        start, end = suggestion.start, suggestion.end
    else:
        start, end = suggest_compartment_viewport(
            companion,
            str(viewport.get("chrom")),
            int(viewport.get("start", 0)),
            int(viewport.get("end", 2_000_000)),
        )
    if switches and not explicit_region and (start, end) != (viewport.get("start"), viewport.get("end")):
        operations.extend([
            {"op": "update", "target_kind": "viewport", "field": "start", "value": start},
            {"op": "update", "target_kind": "viewport", "field": "end", "value": end},
        ])
        result["summary"] = f"{result.get('summary', '切换 A/B Compartment')}；自动选择有效 E1 区域"
    return result


def _hic_comparison_intent(
    service: WorkspaceService,
    session: FigureSession,
    message: str,
    history: Optional[list[Dict[str, str]]] = None,
) -> Optional[IntentResult]:
    """Add a second COOL/MCOOL as a real CFIZZ multi-Hi-C comparison."""
    compact = re.sub(r"\s+", "", message).lower()
    comparison = any(token in compact for token in ("对比", "比较", "并排", "两个hic", "两个hi-c", "第二个hic", "第二个hi-c"))
    hic_hint = any(token in compact for token in ("hic", "hi-c", ".cool", ".mcool", "热图", "图层"))
    path = _extract_hic_file(message)

    if path is None and history and comparison:
        for item in reversed(history):
            if item.get("role") != "user":
                continue
            previous_path = _extract_hic_file(str(item.get("content") or ""))
            if previous_path:
                path = previous_path
                break
    if not comparison or not hic_hint:
        return None
    if path is None:
        return IntentResult(
            "clarify",
            "可以使用 CFIZZ 多 Hi-C 接口生成双样本对比图。请提供第二个 .cool 或 .mcool 文件路径。",
            planner="data:hic-comparison",
        )

    platform_path = service.inspector.platform_path(path).expanduser()
    if not platform_path.is_absolute():
        platform_path = service.project_root / platform_path
    if platform_path.is_file():
        service.inspector.authorize_root(str(platform_path.parent))
    inspection = service.inspector.inspect(str(platform_path))
    if not inspection.usable or inspection.type not in {"cool", "mcool"}:
        return IntentResult(
            "answer",
            inspection.error or f"{path} 不是可用的 .cool/.mcool Hi-C 文件。",
            planner="data:hic-comparison",
        )
    resolved_path = str(Path(inspection.path).resolve())
    spec = session.current_spec
    sources = spec.get("data_sources", [])
    existing_paths = {
        str(service.inspector.resolve_path(source["path"]))
        for source in sources
        if source.get("type") in {"cool", "mcool"} and source.get("path")
    }
    if resolved_path in existing_paths:
        return IntentResult("answer", f"当前图已经包含 {Path(resolved_path).stem}，无需重复添加。", planner="data:hic-comparison")

    resolution = int(spec.get("analysis", {}).get("resolution", 0) or 0)
    available_resolutions = [int(value) for value in inspection.metadata.get("resolutions", [])]
    if resolution and available_resolutions and resolution not in available_resolutions:
        choices = "、".join(f"{value / 1000:g}k" for value in available_resolutions)
        return IntentResult(
            "answer",
            f"第二个 Hi-C 文件不包含当前 {resolution / 1000:g}k 分辨率；可用分辨率为 {choices}。请先选择两者共有的分辨率。",
            planner="data:hic-comparison",
        )
    viewport = spec.get("viewport", {})
    supported_chrom = normalize_chromosome(str(viewport.get("chrom") or ""), inspection.metadata.get("chromosomes", []))
    if not supported_chrom:
        return IntentResult(
            "answer",
            f"第二个 Hi-C 文件不包含当前染色体 {viewport.get('chrom')}，无法在同一区域比较。",
            planner="data:hic-comparison",
        )
    if spec.get("analysis", {}).get("balance", True) and inspection.metadata.get("has_balance_weights") is False:
        return IntentResult(
            "answer",
            "第二个 Hi-C 文件没有 balance 权重，而当前图使用平衡矩阵。请先关闭 balance，或提供带权重的文件。",
            planner="data:hic-comparison",
        )

    hic_panel = next(
        (panel for panel in spec.get("panels", []) if any(layer.get("kind") == "hic" for layer in panel.get("layers", []))),
        None,
    )
    if hic_panel is None:
        return IntentResult("answer", "当前图没有 Hi-C 面板，无法添加对比图层。", planner="data:hic-comparison")
    hic_layers = [layer for layer in hic_panel.get("layers", []) if layer.get("kind") == "hic"]
    source_ids = {str(source.get("id")) for source in sources}
    index = 2
    while f"hic_compare_{index}" in source_ids:
        index += 1
    source_id = f"hic_compare_{index}"
    layer_id = f"{source_id}_layer"
    second_label = Path(resolved_path).stem
    first_source = next((source for source in sources if hic_layers and source.get("id") == hic_layers[0].get("source_id")), None)
    first_label = Path(str(first_source.get("path"))).stem if first_source else (hic_layers[0].get("label") if hic_layers else "Hi-C 1")
    base_style = deepcopy(hic_layers[0].get("style", {})) if hic_layers else {}
    base_style.update({"triangle_ratio": 1, "flip_vertical": len(hic_layers) == 1})
    operations: list[Dict[str, Any]] = []
    for layer_index, existing_layer in enumerate(hic_layers):
        operations.extend([
            {"op": "update", "target_kind": "layer", "target_id": existing_layer["id"], "field": "style.triangle_ratio", "value": 1},
            {"op": "update", "target_kind": "layer", "target_id": existing_layer["id"], "field": "style.flip_vertical", "value": False},
        ])
        if layer_index == 0 and existing_layer.get("label") in {None, "", "Hi-C"}:
            operations.append({"op": "update", "target_kind": "layer", "target_id": existing_layer["id"], "field": "label", "value": first_label})
    operations.extend([
        {"op": "add_source", "source": {
            "id": source_id, "type": inspection.type, "path": resolved_path,
            "sample": second_label, "label": second_label,
        }},
        {"op": "add_layer", "panel_id": hic_panel["id"], "layer": {
            "id": layer_id, "kind": "hic", "source_id": source_id,
            "label": second_label, "visible": True, "style": base_style,
        }},
        {"op": "update", "target_kind": "figure", "field": "title", "value": f"{first_label} vs {second_label} Hi-C comparison"},
    ])
    return IntentResult(
        "patch",
        f"已验证 {second_label}，将通过 CFIZZ 多 Hi-C 接口与 {first_label} 在同一区域上下镜像比较；现有基因和信号轨道保留。",
        {"summary": f"添加 {second_label} Hi-C 对比图层", "operations": operations},
        planner="data:hic-comparison",
    )


def _extract_hic_file(message: str) -> Optional[str]:
    """Extract an explicit Windows, POSIX, or project-relative COOL path."""
    quoted = re.search(r"[\"'“”]([^\"'“”]+\.(?:mcool|cool))[\"'“”]", message, re.I)
    if quoted:
        return quoted.group(1).strip()
    match = re.search(
        r"((?:[A-Za-z]:[\\/]|/|\.{1,2}[\\/])?[^\s，。；,;\"']+?\.(?:mcool|cool))",
        message,
        re.I,
    )
    return match.group(1).strip() if match else None


def _directory_track_intent(
    service: WorkspaceService,
    session: FigureSession,
    message: str,
    history: Optional[list[Dict[str, str]]] = None,
) -> Optional[IntentResult]:
    """Ground path-based track requests in a real directory scan before AI planning."""
    path = _extract_user_directory(message)
    context_message = message
    # Follow-ups such as “你自己识别一下” inherit the most recent user path.
    # Paths never need to be sent to the external model: the local scanner is
    # the authoritative tool for deciding whether files are BigWig/BED/etc.
    if path is None and history and any(token in message for token in ("识别", "这个目录", "这个路径", "上面的", "刚才的", "路径下")):
        for item in reversed(history):
            if item.get("role") != "user":
                continue
            previous = str(item.get("content") or "")
            previous_path = _extract_user_directory(previous)
            if previous_path:
                path = previous_path
                context_message = f"{previous} {message}"
                break

    compact = re.sub(r"\s+", "", context_message).lower()
    mentions_track = any(token in compact for token in ("bigwig", "big wig", "track", "轨道", "信号", "bed"))
    asks_add = any(token in compact for token in ("添加", "加入", "加到", "加一些", "放到", "画到", "叠加", "显示"))
    if not mentions_track or not asks_add:
        return None
    current_figure_type = session.current_spec.get("figure_type")
    if not supports_integrated_tracks(current_figure_type):
        item = FIGURE_TYPE_BY_ID.get(str(current_figure_type)) or {}
        return IntentResult(
            "answer",
            f"{item.get('label', current_figure_type)} 使用的 CFIZZ 官方接口没有整合轨道面板；"
            "这不是三角形限制。请先切换到 Hi-C 多组学整合图，或支持整合轨道的 TAD 区域图，再添加轨道。",
            planner="data:directory",
        )
    if path is None:
        return None
    platform_path = service.inspector.platform_path(path).expanduser()
    if platform_path.is_file():
        platform_path = platform_path.parent
    if not platform_path.exists() or not platform_path.is_dir():
        return IntentResult("answer", f"没有找到你提供的目录：{path}。请检查路径是否完整。", planner="data:directory")
    try:
        service.inspector.authorize_root(str(platform_path))
        scan = service.scan_dataset_sources(str(platform_path))
        requested_roles = {"signal"} if "bigwig" in compact or "big wig" in compact else {"signal", "intervals"}
        patch = build_track_patch(scan, session.current_spec, service.inspector, requested_roles)
    except (OSError, PermissionError, ValueError) as exc:
        return IntentResult("answer", str(exc), planner="data:directory")
    added = patch.pop("added")
    skipped = patch.pop("skipped_incompatible", [])
    already_present = bool(patch.pop("already_present", False))
    summary = patch.pop("summary", "")
    if already_present:
        return IntentResult(
            "answer",
            summary or "所选轨道已经在当前图中，无需重复添加。",
            planner="data:directory",
        )
    parts = []
    if added["bigwig"]:
        parts.append(f"{added['bigwig']} 条 BigWig")
    if added["bed"]:
        parts.append(f"{added['bed']} 条 BED")
    skipped_text = f"；已跳过 {len(skipped)} 个不包含当前染色体的文件" if skipped else ""
    return IntentResult(
        "patch",
        f"已读取该目录，准备把{'、'.join(parts)}作为 CFIZZ 轨道添加到当前 Hi-C 图下方{skipped_text}。",
        patch,
        planner="data:directory",
    )


def _extract_user_directory(message: str) -> Optional[str]:
    """Extract a quoted/Windows/WSL/POSIX directory without sending it to AI."""
    quoted = re.search(r"[\"'“”]([^\"'“”]+)[\"'“”]", message)
    raw = quoted.group(1) if quoted else None
    if raw is None:
        windows = re.search(r"([A-Za-z]:[\\/][^\r\n，。；,;]+)", message)
        posix = re.search(r"((?:/mnt/[A-Za-z]|/data|/home|/tmp)/[^\r\n，。；,;]+)", message)
        match = windows or posix
        raw = match.group(1) if match else None
    if raw is None:
        return None
    value = raw.strip()
    # Natural-language suffixes are not part of an unquoted path. Prefer the
    # longest prefix that really exists, so directory names may still contain spaces.
    candidate = DataInspector.platform_path(value).expanduser()
    if candidate.exists():
        return value
    suffixes = ("这个路径下", "这个目录下", "路径下", "目录下", "里面", "能读取吗", "可以读取吗", "能读到吗", "可以读到吗")
    for suffix in suffixes:
        if suffix in value:
            shortened = value.split(suffix, 1)[0].strip()
            if DataInspector.platform_path(shortened).expanduser().exists():
                return shortened
    return value


def _resolve_ai_reference_intent(
    service: WorkspaceService,
    session: FigureSession,
    intent: IntentResult,
) -> IntentResult:
    """Resolve an AI semantic decision with authoritative local references."""
    payload = intent.patch or {}
    request = payload.get("reference_request") if isinstance(payload, dict) else None
    if not isinstance(request, dict):
        return IntentResult(
            "clarify",
            "AI 判断该请求涉及参考基因，但没有给出可验证的基因请求。请说明要定位、标注单个基因，还是显示当前区域全部基因。",
            planner=f"{intent.planner}:reference-invalid",
        )
    kind = request.get("kind")
    symbol = str(request.get("gene_symbol") or "").strip().upper()
    if kind == "annotate_region_genes":
        resolved = _region_gene_annotation_intent(service, session, "标出当前区域所有基因")
    elif kind == "annotate_gene" and symbol:
        resolved = _gene_annotation_intent(service, session, f"标注 {symbol} 基因")
    elif kind == "locate_gene" and symbol:
        resolved = _reference_gene_intent(service, session, f"定位 {symbol} 基因区域")
    else:
        resolved = None
    if resolved is None:
        return IntentResult(
            "clarify",
            "没有得到完整的基因名称或参考操作，请再说明一次。",
            planner=f"{intent.planner}:reference-invalid",
        )
    # Keep an auditable trace that semantic classification came from AI while
    # coordinates and files were resolved by the selected local reference.
    return IntentResult(
        resolved.action,
        resolved.reply,
        resolved.patch,
        requires_confirmation=resolved.requires_confirmation,
        planner=f"{intent.planner}→{resolved.planner}",
    )


def _session_reference_build(session: FigureSession) -> str:
    reference = session.current_spec.get("metadata", {}).get("reference", {})
    return str(reference.get("id") or reference.get("build") or "hg38")


def _reference_annotation_label(service: WorkspaceService, build: str) -> str:
    reference = service.references._build(build)
    return f"{reference.annotation_release or reference.assembly} / {build}"


def _gene_span(message):
    """Only parse explicit viewing spans, never matrix bins or insulation windows."""
    match = re.search(
        r"(?:(?P<flank>上下游|两侧|每侧|each side)\s*(?:各)?|总宽(?:度)?|范围(?:为)?|span(?: of)?)"
        r"\s*(\d+(?:\.\d+)?)\s*([km]?)b(?:p)?(?![a-z])", message, re.I,
    )
    if match:
        return SimpleIntentInterpreter._scaled_number(match[2], match[3]), bool(match["flank"])
    match = re.search(
        r"附近\s*(\d+(?:\.\d+)?)\s*([km]?)b(?:p)?(?=\s*(?:[，,。！？!?]|$|总宽|范围|区域))", message, re.I,
    )
    if match:
        return SimpleIntentInterpreter._scaled_number(match[1], match[2]), False
    match = re.search(r"(\d+(?:\.\d+)?)\s*([km]?)b(?:p)?\s*(?:的)?(?:总宽|范围|区域|span)", message, re.I)
    if match:
        return SimpleIntentInterpreter._scaled_number(match[1], match[2]), False
    return None


def _gene_bounds(start, end, message, length=None):
    width, flank = _gene_span(message) or (500_000, True)
    if flank:
        return max(0, start - width), min(length, end + width) if length else end + width
    left = max(0, (start + end - width) // 2)
    if length:
        left = max(0, min(left, length - width))
    return left, min(length, left + width) if length else left + width


def _adjacent_region_edit(service, session, language):
    """Offer a neighboring window of the same width without changing the comparison."""
    spec = session.current.spec
    view = spec["viewport"]
    chrom, start, end = view["chrom"], view["start"], view["end"]
    span = end - start
    lengths = [service.inspector.inspect(src["path"], src["type"]).metadata.get("chromsizes", {}).get(chrom)
               for src in spec["data_sources"] if src["type"] in {"cool", "mcool"}]
    left = end if lengths and all(lengths) and end + span <= min(lengths) else start - span
    if left < 0 or not lengths or not all(lengths):
        return IntentResult("clarify", "Choose a gene or chromosome interval for this comparison."
                            if language == "en" else "请指定这张对比图要查看的基因或染色体区间。",
                            planner="viewport:neighbor")
    label = f"{chrom}:{left:,}-{left + span:,}"
    reply = (f"Move the current TAD comparison to the adjacent interval {label} at the same resolution?"
             if language == "en" else f"将当前 TAD 对比图移到相邻区间 {label}，保留原分辨率和样式。")
    ops = [{"op": "update", "target_kind": "viewport", "field": key, "value": value}
           for key, value in (("start", left), ("end", left + span), ("focus_label", label))]
    return IntentResult("patch", reply, {"summary": label, "operations": ops},
                        requires_confirmation=True, planner="viewport:neighbor")


def _gene_resolution_edit(service, session, message, language):
    """Apply a gene and bin size together without selecting a new heatmap type."""
    spec = session.current_spec
    hics = [src for src in spec["data_sources"] if src["type"] in {"cool", "mcool"}]
    if not hics:
        return None
    match = re.fullmatch(
        r"\s*(?:(\d+(?:\.\d+)?)\s*([km]?)b(?:p)?\s*(?:热图)?(?:分辨率)?[，, +]*)?"
        r"(?:画|换到|切换到|定位到|查看)?\s*([a-z][a-z0-9.-]+)\s*(?:基因)?(?:附近|区域)?"
        r"(?:[，, ]*(?:上下游各?|两侧各?|范围为?)?\s*\d+(?:\.\d+)?\s*[km]?b(?:p)?\s*(?:的)?(?:范围|区域|总宽)?)?[。！! ]*",
        message, re.I,
    )
    if not match or (not match[1] and not _gene_span(message)):
        return None
    resolution = SimpleIntentInterpreter._scaled_number(match[1], match[2]) if match[1] else None
    gene = match[3].upper()
    location = service.references.locate_gene(gene, _session_reference_build(session))
    if not location:
        return None
    english = language == "en"
    lengths = []
    for source in hics:
        report = service.inspector.inspect(source["path"], source["type"])
        sizes = report.metadata.get("chromsizes", {})
        chrom = normalize_chromosome(location.chrom, list(sizes))
        if not chrom or (resolution is not None and resolution not in report.metadata.get("resolutions", [])):
            return IntentResult("clarify", (
                f"Check {location.chrom} and the requested resolution in each Hi-C sample." if english else
                f"请检查每个 Hi-C 样本是否都包含 {location.chrom} 和所请求的分辨率。"
            ), planner="chat:workflow")
        lengths.append(sizes[chrom])
    start, end = _gene_bounds(location.start, location.end, message, min(lengths))
    summary = f"{gene} · {location.chrom}:{start}-{end}"
    if resolution is not None:
        summary += f" · {resolution} bp"
    operations = [
        {"op": "update", "target_kind": "viewport", "field": key, "value": value}
        for key, value in dict(chrom=location.chrom, start=start, end=end, focus_label=gene).items()
    ]
    if resolution is not None:
        operations.append({"op": "update", "target_kind": "analysis", "field": "resolution", "value": resolution})
    return IntentResult("patch", summary, {"summary": summary, "operations": operations},
                        requires_confirmation=resolution is not None, planner="viewport:gene-resolution")


def _reference_gene_intent(service: WorkspaceService, session: FigureSession, message: str) -> Optional[IntentResult]:
    """Handle gene-location requests from the authoritative reference registry."""
    # Do not use ``\b`` here: Python treats adjacent Chinese characters as
    # word characters, so ``FOXJ1基因`` would otherwise fail to match.
    match = re.search(r"([A-Za-z][A-Za-z0-9-]{1,19})", message)
    if not match:
        return None
    gene = match.group(1).upper()
    compact = re.sub(r"\s+", "", message).lower()
    # A gene name can also be the subject of a style complaint.  Only claim
    # the request when the user explicitly asks to navigate or draw its region;
    # otherwise let the configured AI understand the whole sentence.
    visual_problem = any(token in compact for token in (
        "重叠", "看不清", "不清楚", "太挤", "挤在", "标签", "字体", "字号", "颜色", "遮住",
    ))
    location_request = any(token in compact for token in (
        "定位", "跳到", "跳转", "切换到", "附近区域", "基因区域", "基因位置", "在哪里",
        "可以画吗", "能画吗", "画这个基因", "画基因", "查看基因", "看基因",
    ))
    if visual_problem or not location_request:
        return None
    build = _session_reference_build(session)
    location = service.references.locate_gene(gene, build)
    if location is None:
        suggestions = service.references.suggest_genes(gene, build)
        suggestion = f"。你是否想输入：{'、'.join(suggestions)}？" if suggestions else "。请检查基因符号或 Ensembl gene ID。"
        return IntentResult(
            "clarify",
            f"项目 {build} 注释中没有找到 {gene}{suggestion}",
            planner=f"reference:{build}",
        )

    sources = {
        source.get("id"): source
        for source in session.current_spec.get("data_sources", [])
        if isinstance(source, dict)
    }
    supported_chrom = None
    for source in sources.values():
        if source.get("type") not in {"cool", "mcool"}:
            continue
        inspection = service.inspector.inspect(source.get("path", ""), source.get("type"))
        supported_chrom = normalize_chromosome(location.chrom, inspection.metadata.get("chromosomes", []))
        if supported_chrom:
            break
    if not supported_chrom:
        return IntentResult(
            "answer",
            f"参考注释中 {location.gene} 位于 {location.chrom}:{location.start:,}-{location.end:,}（{build}），但当前 Hi-C 数据不包含 {location.chrom}，因此不能直接切换。请载入包含 {location.chrom} 的 Hi-C 文件。",
            planner=f"reference:{build}",
        )

    start, end = _gene_bounds(location.start, location.end, message, inspection.metadata.get("chromsizes", {}).get(supported_chrom))
    patch = {
        "summary": f"定位 {gene} 基因区域",
        "operations": [
            {"op": "update", "target_kind": "viewport", "field": "chrom", "value": supported_chrom},
            {"op": "update", "target_kind": "viewport", "field": "start", "value": start},
            {"op": "update", "target_kind": "viewport", "field": "end", "value": end},
            {"op": "update", "target_kind": "viewport", "field": "focus_label", "value": gene},
        ],
    }
    service.pending_actions[session.session_id] = {
        "patch": patch,
        "apply_reply": f"已切换到 {location.gene} 附近区域 {supported_chrom}:{start:,}-{end:,}（{build}）；当前图中的 Hi-C 图层保持不变。",
    }
    return IntentResult(
        "clarify",
        f"可以。项目参考 {location.source} 中 {location.gene} 位于 {location.chrom}:{location.start:,}-{location.end:,}（{build}）。我建议切换到 {supported_chrom}:{start:,}-{end:,}，保留当前 Hi-C 图层；回复“确定”后执行。",
        planner=f"reference:{build}",
    )


def _region_gene_annotation_intent(
    service: WorkspaceService,
    session: FigureSession,
    message: str,
) -> Optional[IntentResult]:
    """Switch a single-gene reference track to all genes in the current view."""
    compact = re.sub(r"\s+", "", message).lower()
    asks_region_genes = (
        any(token in compact for token in ("其他基因", "别的基因", "所有基因", "全部基因", "区域内基因", "这段的基因", "这段上其他"))
        and any(token in compact for token in ("标出", "标注", "显示", "画出", "加上", "添加"))
    )
    if not asks_region_genes:
        return None
    spec = session.current_spec
    current_figure_type = spec.get("figure_type")
    if not supports_integrated_tracks(current_figure_type):
        item = FIGURE_TYPE_BY_ID.get(str(current_figure_type)) or {}
        return IntentResult(
            "answer",
            f"当前是“{item.get('label', current_figure_type)}”：它调用的 CFIZZ 官方接口只渲染矩阵，"
            "不能在同一张图中显示基因注释轨道。规格中即使保存了 GTF/基因层，输出图里也不会出现。"
            "请切换到“双样本三角 Hi-C 对比”或“Hi-C 多组学整合图”后再标注基因。",
            planner="reference:renderer-capability",
        )
    viewport = spec.get("viewport", {})
    build = _session_reference_build(session)
    chrom = str(viewport.get("chrom") or "")
    start = int(viewport.get("start", 0))
    end = int(viewport.get("end", 0))
    try:
        track_path = service.references.region_annotation_track(chrom, start, end, build)
    except ValueError as exc:
        return IntentResult("answer", str(exc), planner=f"reference:{build}")
    # Match CFIZZ examples/integrated/7_3_multi_gene.py: multi-gene GTF
    # height is 0.5 cm per row, capped at seven rows.
    gene_count = service.references.annotation_gene_count(track_path)
    gene_track_height = 0.5 * min(max(1, gene_count), 7)

    gene_layer = next(
        (layer for panel in spec.get("panels", []) for layer in panel.get("layers", []) if layer.get("kind") == "genes"),
        None,
    )
    gene_panel = next(
        (panel for panel in spec.get("panels", []) if any(layer.get("kind") == "genes" for layer in panel.get("layers", []))),
        None,
    )
    operations = []
    if gene_layer is None:
        source_id = f"reference_genes_{build}"
        reference_label = _reference_annotation_label(service, build)
        panel = next((panel for panel in spec.get("panels", []) if panel.get("id") == "annotation_panel"), None)
        operations.append({"op": "add_source", "source": {
            "id": source_id, "type": "gtf", "path": track_path, "label": f"区域基因 · {reference_label}",
        }})
        if panel is None:
            operations.append({"op": "add_panel", "panel": {
                "id": "annotation_panel", "kind": "signal_tracks", "label": "Gene annotation",
                "height_cm": gene_track_height, "layers": [],
            }})
        operations.append({"op": "add_layer", "panel_id": "annotation_panel", "layer": {
            "id": "reference_genes_layer", "kind": "genes", "source_id": source_id,
            "label": "区域内全部基因", "visible": True, "height_cm": gene_track_height,
            "style": {"color": "#666666", "show_title": False, "labels": True, "fontsize": 5,
                      "gtf_style": "flybase", "color_utr": "blue", "border_color": "black",
                      "color_backbone": "black", "line_width": 1.0},
        }})
    else:
        source_id = gene_layer.get("source_id")
        source = next((item for item in spec.get("data_sources", []) if item.get("id") == source_id), None)
        if source is None:
            return IntentResult("answer", "当前基因轨道引用的数据源不存在，无法切换为区域注释。", planner=f"reference:{build}")
        operations.extend([
            {"op": "update", "target_kind": "source", "target_id": source_id, "field": "path", "value": track_path},
            {"op": "update", "target_kind": "source", "target_id": source_id, "field": "label", "value": f"区域基因 · {_reference_annotation_label(service, build)}"},
            {"op": "update", "target_kind": "layer", "target_id": gene_layer["id"], "field": "label", "value": "区域内全部基因"},
            {"op": "update", "target_kind": "layer", "target_id": gene_layer["id"], "field": "height_cm", "value": gene_track_height},
        ])
        if gene_panel is not None and gene_panel.get("height_cm") != gene_track_height:
            operations.append({
                "op": "update", "target_kind": "panel", "target_id": gene_panel["id"],
                "field": "height_cm", "value": gene_track_height,
            })
    return IntentResult(
        "patch",
        f"将使用项目完整 {_reference_annotation_label(service, build)} GTF，标出当前区域 {chrom}:{start:,}-{end:,} 内的全部基因；Hi-C 和信号轨道保持不变。",
        {"summary": "显示当前区域全部基因", "operations": operations},
        planner=f"reference:{build}",
    )


def _specific_gene_track_intent(
    service: WorkspaceService,
    session: FigureSession,
    message: str,
    workspace_selection: Optional[Dict[str, Any]] = None,
) -> Optional[IntentResult]:
    """Handle a precise request to show only one named gene in a GTF track."""
    match = re.search(
        r"(?:只|仅)(?:显示|画|保留|标注|留下)\s*([A-Za-z][A-Za-z0-9_.-]{1,39})"
        r"\s*(?:这?一个)?\s*(?:gene|基因)",
        str(message or ""),
        re.I,
    )
    if not match:
        return None
    gene = match.group(1).upper()
    selected_annotation = None
    selected_paths = (workspace_selection or {}).get("selected_paths", [])
    if isinstance(selected_paths, list):
        candidates = [
            str(path) for path in selected_paths
            if isinstance(path, str) and re.search(r"(?i)\.gtf(?:\.gz)?$", path)
        ]
        active_gene_layer = next(
            (
                layer for panel in session.current_spec.get("panels", [])
                for layer in panel.get("layers", []) if layer.get("kind") == "genes"
            ),
            None,
        )
        active_gene_source = next(
            (
                source for source in session.current_spec.get("data_sources", [])
                if isinstance(source, dict) and active_gene_layer
                and source.get("id") == active_gene_layer.get("source_id")
            ),
            None,
        )
        active_path = None
        if active_gene_source:
            active_path = active_gene_source.get("annotation_source_path") or active_gene_source.get("path")
        selected_annotation = next(
            (path for path in candidates if active_path and Path(path).name == Path(str(active_path)).name),
            None,
        )
        if selected_annotation is None and len(candidates) == 1:
            selected_annotation = candidates[0]
        if len(candidates) > 1 and selected_annotation is None:
            labels = "、".join(Path(path).name for path in candidates[:5])
            return IntentResult(
                "clarify",
                f"当前选中了多个 GTF 文件（{labels}）。请在右侧只选一个要筛选的 GTF，再重试；没有修改图形。",
                planner="reference:ambiguous-gtf",
            )
    return _gene_annotation_intent(
        service,
        session,
        f"只显示 {gene} 基因",
        selected_annotation_path=selected_annotation,
    )


def _explicit_export_request(message: str) -> bool:
    compact = re.sub(r"\s+", "", message).casefold()
    return any(word in compact for word in ("导出", "export", "保存图片", "保存图像")) and not any(
        word in compact for word in ("怎么", "如何", "能否", "可以吗", "为什么", "支持")
    )


def _has_compound_figure_request(message: str) -> bool:
    """Keep multi-operation requests intact for the planner."""
    compact = re.sub(r"\s+", "", message).casefold()
    if SimpleIntentInterpreter._parse_region(message) is None:
        return False
    return any(word in compact for word in (
        "绘制", "生成", "出图", "可视化", "plot", "draw",
        "颜色", "蓝色", "橙色", "红色", "绿色", "紫色", "黑色", "黄色",
        "上面", "下面", "上方", "下方", "顺序", "移动", "交换", "调到",
        "导出", "export", "png", "pdf", "svg", "dpi", "分辨率",
        "添加", "删除", "隐藏", "显示", "轨道高度", "透明度", "色标",
    ))


def _explicit_region_change_intent(
    service: WorkspaceService,
    session: FigureSession,
    message: str,
) -> Optional[IntentResult]:
    """Apply a stated genomic interval as a viewport-only edit after validation."""
    region = SimpleIntentInterpreter._parse_region(message)
    if region is None:
        return None
    chrom, start, end = region
    spec = session.current_spec
    sources = {
        str(source.get("id")): source
        for source in spec.get("data_sources", [])
        if isinstance(source, dict) and source.get("id")
    }
    active_ids = {
        str(layer.get("source_id"))
        for panel in spec.get("panels", []) if isinstance(panel, dict)
        for layer in panel.get("layers", []) if isinstance(layer, dict) and layer.get("visible", True)
    }
    active_sources = [sources[source_id] for source_id in active_ids if source_id in sources]
    active_hic = [source for source in active_sources if source.get("type") in {"cool", "mcool"}]
    matrix_evidence: list[str] = []
    track_evidence: list[str] = []
    for source in active_hic:
        result = service.inspector.inspect(str(source.get("path") or ""), str(source.get("type") or ""))
        label = str(source.get("label") or Path(str(source.get("path") or "Hi-C 文件")).name)
        if not result.usable:
            return IntentResult(
                "clarify",
                f"无法验证当前 Hi-C 文件 {label}：{result.error or '文件不可读取'}。我没有修改区域或其他参数。",
                planner="viewport:data-check",
            )
        chromsizes = result.metadata.get("chromsizes") or {}
        matched_chrom = normalize_chromosome(chrom, result.metadata.get("chromosomes", []))
        if not matched_chrom:
            return IntentResult(
                "clarify",
                f"当前图使用的 Hi-C 文件 {label} 不包含 {chrom}。我没有切换视野；请确认当前选中的 Hi-C 文件或染色体名称。",
                planner="viewport:data-check",
            )
        if matched_chrom in chromsizes and end > int(chromsizes[matched_chrom]):
            return IntentResult(
                "clarify",
                f"当前图使用的 Hi-C 文件 {label} 中 {matched_chrom} 长度为 {int(chromsizes[matched_chrom]):,} bp，"
                f"请求终点 {end:,} 超出范围。我没有修改当前图。",
                planner="viewport:data-check",
            )
        matrix_evidence.append(label)
    for source in active_sources:
        if source.get("type") in {"cool", "mcool"}:
            continue
        result = service.inspector.inspect(str(source.get("path") or ""), str(source.get("type") or ""))
        label = str(source.get("label") or Path(str(source.get("path") or "轨道文件")).name)
        chromosomes = result.metadata.get("chromosomes", []) if result.usable else []
        matched_chrom = normalize_chromosome(chrom, chromosomes) if chromosomes else None
        inspection_level = result.metadata.get("inspection_level")
        if inspection_level == "full" and chromosomes and not matched_chrom:
            track_evidence.append(f"{label} 未包含 {chrom}，该轨道在新视野可能为空")
        elif inspection_level == "sampled":
            if matched_chrom:
                track_evidence.append(f"{label} 的已扫描部分含 {chrom}，其余文件内容未完全核验")
            else:
                track_evidence.append(f"{label} 只扫描了部分内容，无法判断是否含 {chrom}")
        elif result.usable and matched_chrom:
            track_evidence.append(f"{label} 含 {chrom}")
        elif not result.usable:
            track_evidence.append(f"{label} 未能读取核验")
    operation_patch = {
        "summary": f"调整区域到 {chrom}:{start}-{end}",
        "operations": [
            {"op": "update", "target_kind": "viewport", "field": "chrom", "value": chrom},
            {"op": "update", "target_kind": "viewport", "field": "start", "value": start},
            {"op": "update", "target_kind": "viewport", "field": "end", "value": end},
        ],
    }
    matrix_note = (
        f"已检查当前图使用的 Hi-C 文件：{'、'.join(matrix_evidence)}，染色体和坐标范围均有效。"
        if matrix_evidence else "当前图没有活动的 Hi-C 矩阵；按请求更新轨道视野。"
    )
    track_note = f"轨道检查：{'；'.join(track_evidence)}。" if track_evidence else ""
    return IntentResult(
        "patch",
        f"将视野调整到 {chrom}:{start:,}-{end:,}。{matrix_note}{track_note}"
        "只修改视野，保留当前文件、分辨率和导出 DPI。",
        operation_patch,
        planner="viewport:data-check",
    )


def _gene_annotation_intent(
    service: WorkspaceService,
    session: FigureSession,
    message: str,
    *,
    selected_annotation_path: Optional[str] = None,
) -> Optional[IntentResult]:
    """Add a bundled/reference GTF track when the current figure lacks one."""
    spec = session.current_spec
    build = _session_reference_build(session)
    reference_label = _reference_annotation_label(service, build)
    # Prefer a GTF already attached to the current figure (for example, one
    # discovered from a user's data directory), then fall back to the bundled
    # annotation available for the selected reference build.
    existing_gene_layer = next(
        (
            layer
            for panel in spec.get("panels", [])
            for layer in panel.get("layers", [])
            if layer.get("kind") == "genes"
        ),
        None,
    )
    annotation_sources = [
        source for source in spec.get("data_sources", [])
        if isinstance(source, dict) and source.get("type") in {"gtf", "gff"} and source.get("path")
    ]
    existing_gene_source = next(
        (
            source for source in annotation_sources
            if existing_gene_layer and source.get("id") == existing_gene_layer.get("source_id")
        ),
        None,
    )
    annotation_path = selected_annotation_path
    if not annotation_path and existing_gene_source:
        annotation_path = existing_gene_source.get("annotation_source_path") or existing_gene_source.get("path")
    if not annotation_path and annotation_sources:
        annotation_path = annotation_sources[0].get("annotation_source_path") or annotation_sources[0].get("path")
    if annotation_path:
        try:
            annotation_path = str(service.inspector.resolve_path(str(annotation_path)))
            if selected_annotation_path:
                selected_annotation_path = annotation_path
        except (OSError, PermissionError) as exc:
            return IntentResult(
                "clarify",
                f"当前选中的 GTF 文件无法读取：{exc}。没有修改图形。",
                planner=f"reference:{build}:annotation-check",
            )
        if (
            not selected_annotation_path
            and not (existing_gene_source or {}).get("annotation_source_path")
            and any(
                token in annotation_path.replace("\\", "/")
                for token in ("/regions/", "/selected_genes/")
            )
        ):
            # This is a previous derived region subset, not a complete
            # annotation source.  Let the reference registry find another
            # gene in its complete annotation instead of treating the subset
            # as the user's original GTF.
            annotation_path = None
    lowered_message = message.lower()
    explicit = re.search(r"([A-Za-z][A-Za-z0-9-]{1,19})", message)
    if explicit and explicit.group(1).upper() in {"GENE", "TRACK", "ANNOTATION"}:
        explicit = None
    explicit_location = (
        service.references.locate_gene(
            explicit.group(1).upper(),
            build,
            annotation_path=annotation_path,
        )
        if explicit else None
    )
    has_drawing_verb = any(token in lowered_message for token in (
        "画", "显示", "标出", "标注", "标上", "添加", "加上", "改成", "换成", "切换", "定位", "查看", "看",
    ))
    compact = re.sub(r"\s+", "", message)
    short_gene_command = bool(explicit) and bool(re.fullmatch(
        r"(?:请|帮我|给我)*(?:画|显示|标出|标注|改成|换成|切换到?|定位到?|查看|看)(?:一下)?"
        r"[A-Za-z][A-Za-z0-9-]{1,19}(?:基因)?",
        compact,
    ))
    visual_problem = any(token in lowered_message for token in (
        "重叠", "看不清", "不清楚", "太挤", "挤在", "标签", "字体", "字号", "颜色", "遮住", "截断",
    ))
    if visual_problem:
        return None
    capability_question = any(token in lowered_message for token in ("可以画吗", "能画吗", "能否画", "是否能画"))
    # Known reference symbols are safe to execute directly.  An unknown Latin
    # token is treated as a possible typo only in explicit gene context or a
    # short command such as “画MCY”; this prevents assay/style requests such as
    # “把 ATAC normal 改成绿色” from being mistaken for a gene lookup.
    gene_drawing_command = not visual_problem and not capability_question and bool(explicit) and has_drawing_verb and (
        explicit_location is not None or "基因" in lowered_message or short_gene_command
    )
    if not gene_drawing_command and not any(token in lowered_message for token in ("标注", "标上", "基因注释", "基因轨道", "gene annotation", "gene track")):
        return None
    current_figure_type = spec.get("figure_type")
    if not supports_integrated_tracks(current_figure_type) and current_figure_type not in {"tracks_genes", "tracks_mixed"}:
        item = FIGURE_TYPE_BY_ID.get(str(current_figure_type)) or {}
        return IntentResult(
            "answer",
            f"当前是“{item.get('label', current_figure_type)}”：它调用的 CFIZZ 官方接口没有基因轨道面板。"
            "因此我不能声称基因已经标在图上。请切换到“双样本三角 Hi-C 对比”或“Hi-C 多组学整合图”，"
            "再添加基因注释轨道。",
            planner="reference:renderer-capability",
        )
    gene = str(spec.get("viewport", {}).get("focus_label") or "").strip().upper()
    if explicit_location is not None:
        gene = explicit_location.gene.upper()
    elif explicit:
        unknown = explicit.group(1).upper()
        suggestions = service.references.suggest_genes(unknown, build)
        suggestion = f"你是不是想输入 {'、'.join(suggestions)}？" if suggestions else "请检查拼写。"
        if annotation_path:
            reply = f"当前 {build} 注释文件中没有找到基因 {unknown}；{suggestion}"
        elif service.references.has_complete_annotation(build):
            reply = f"项目完整 {reference_label} 注释中没有找到基因 {unknown}；{suggestion}"
        else:
            reply = (
                f"当前选择 {reference_label}，但项目未内置该版本的完整基因注释，无法按名称查找 {unknown}。"
                f"请导入匹配 {build} 的 GTF/GFF。"
            )
        return IntentResult(
            "clarify",
            reply,
            planner=f"reference:{build}",
        )
    if not gene:
        return IntentResult("clarify", "请告诉我需要标注哪个基因，例如“标注 FOXJ1”。", planner=f"reference:{build}")
    location = service.references.locate_gene(gene, build, annotation_path=annotation_path)
    if location is None or not location.annotation_path:
        if annotation_path:
            reply = f"当前 {build} 注释文件中没有找到 {gene}；请检查基因符号或 Ensembl gene ID。"
        elif service.references.has_complete_annotation(build):
            reply = f"项目 {reference_label} 参考中没有找到 {gene}；请检查基因符号或 Ensembl gene ID。"
        else:
            reply = f"当前选择 {reference_label}；请先导入匹配 {build} 的 GTF/GFF，才能按基因名标注 {gene}。"
        return IntentResult("answer", reply, planner=f"reference:{build}")

    track_annotation_path = annotation_path or location.annotation_path
    if (
        selected_annotation_path
        and location.annotation_path
        and Path(location.annotation_path).resolve() != Path(selected_annotation_path).resolve()
    ):
        return IntentResult(
            "clarify",
            f"当前选中的 GTF 文件 {Path(selected_annotation_path).name} 中没有找到 {gene}；"
            "我没有改用其他参考文件，也没有修改图形。",
            planner=f"reference:{build}:selected-gtf",
        )

    sources = spec.get("data_sources", [])
    has_gene_track = any(layer.get("kind") == "genes" for panel in spec.get("panels", []) for layer in panel.get("layers", []))
    # A previous version could have added the track while leaving the window
    # on chr1:0-2M.  Treat a repeat annotation request as a request to move
    # that existing track into view, rather than returning a misleading
    # "already present" answer.
    source_id = str(existing_gene_source.get("id")) if existing_gene_source else f"reference_genes_{build}"
    reference_source_label = (
        f"Genes · {Path(str(annotation_path)).name}"
        if annotation_path and not annotation_path.startswith(str(service.references.cache_root / "selected_genes"))
        else f"Genes · {reference_label}"
    )
    layer = {
        "id": "reference_genes_layer", "kind": "genes", "source_id": source_id,
        "label": gene, "visible": True, "height_cm": 0.5,
        "style": {
            "color": "#666666", "show_title": False, "labels": True,
            "fontsize": 5, "gtf_style": "flybase", "color_utr": "blue",
            "border_color": "black", "color_backbone": "black", "line_width": 1.0,
        },
    }
    annotation_panel = next((panel for panel in spec.get("panels", []) if panel.get("kind") == "signal_tracks" and panel.get("id") == "annotation_panel"), None)
    operations = []
    current_viewport = spec.get("viewport", {})
    target_start = int(current_viewport.get("start", 0))
    target_end = int(current_viewport.get("end", 0))
    operations.append({"op": "update", "target_kind": "viewport", "field": "focus_label", "value": gene})
    moved = bool(_gene_span(message)) or not _region_overlaps(current_viewport, location.chrom, location.start, location.end)
    if moved:
        supported_chrom = None
        inspection = None
        for source in spec.get("data_sources", []):
            if not isinstance(source, dict) or source.get("type") not in {"cool", "mcool"}:
                continue
            inspection = service.inspector.inspect(source.get("path", ""), source.get("type"))
            supported_chrom = normalize_chromosome(location.chrom, inspection.metadata.get("chromosomes", []))
            if supported_chrom:
                break
        if not supported_chrom and current_figure_type in {"tracks_genes", "tracks_mixed"}:
            # Standalone annotation tracks do not require a Hi-C matrix; the
            # selected GTF itself established the target gene's chromosome.
            supported_chrom = location.chrom
        if not supported_chrom:
            return IntentResult(
                "answer",
                f"{gene} 位于 {location.chrom}:{location.start:,}-{location.end:,}（{location.assembly}），但当前 Hi-C 文件不包含 {location.chrom}，无法在当前数据上标注。",
                planner=f"reference:{build}",
            )
        chrom_sizes = (inspection.metadata.get("chromsizes", {}) if inspection else {})
        start, end = _gene_bounds(location.start, location.end, message, chrom_sizes.get(supported_chrom))
        target_start, target_end = start, end
        operations.extend([
            {"op": "update", "target_kind": "viewport", "field": "chrom", "value": supported_chrom},
            {"op": "update", "target_kind": "viewport", "field": "start", "value": start},
            {"op": "update", "target_kind": "viewport", "field": "end", "value": end},
        ])
    try:
        if track_annotation_path and Path(track_annotation_path).name.lower().endswith((".gtf", ".gtf.gz", ".gtf.bgz")):
            track_path = service.references.single_gene_gtf_track(
                track_annotation_path,
                gene,
                location.chrom,
                target_start,
                target_end,
            )
        else:
            track_path = service.references.annotation_track(location, target_start, target_end)
    except ValueError as exc:
        return IntentResult("answer", str(exc), planner=f"reference:{build}")
    if not has_gene_track:
        operations.extend([
            {"op": "add_source", "source": {
                "id": source_id, "type": "gtf", "path": track_path,
                "label": reference_source_label,
                **({"annotation_source_path": annotation_path} if annotation_path else {}),
            }},
        ])
        if annotation_panel is None:
            operations.append({"op": "add_panel", "panel": {"id": "annotation_panel", "kind": "signal_tracks", "label": "Gene annotation", "height_cm": 0.5, "layers": []}})
        operations.append({"op": "add_layer", "panel_id": "annotation_panel", "layer": layer})
    elif existing_gene_layer is not None:
        existing_source_id = existing_gene_layer.get("source_id")
        existing_source = next((source for source in sources if source.get("id") == existing_source_id), None)
        # Region annotations deliberately reserve up to 3.5 cm for several
        # packed gene rows.  Do not carry that layout default into a later
        # single-gene request: CFIZZ's official single-gene example uses a
        # compact 0.5 cm track.  Only reset on this mode transition so a
        # user's explicit single-gene height adjustment survives when they
        # switch from one individual gene to another.
        existing_path = str(existing_source.get("path", "")).replace("\\", "/") if existing_source else ""
        switching_from_region = (
            existing_gene_layer.get("label") == "区域内全部基因"
            or "/regions/" in existing_path
            or str(existing_source.get("label", "")).startswith("区域基因") if existing_source else False
        )
        if existing_source and existing_source.get("type") in {"gtf", "gff"}:
            if str(existing_source.get("path")) != str(track_path):
                operations.append({"op": "update", "target_kind": "source", "target_id": existing_source_id, "field": "path", "value": track_path})
            if annotation_path and existing_source.get("annotation_source_path") != annotation_path:
                operations.append({"op": "update", "target_kind": "source", "target_id": existing_source_id, "field": "annotation_source_path", "value": annotation_path})
        if existing_source and existing_source.get("label") != reference_source_label:
            operations.append({"op": "update", "target_kind": "source", "target_id": existing_source_id, "field": "label", "value": reference_source_label})
        if existing_gene_layer.get("label") != gene:
            operations.append({"op": "update", "target_kind": "layer", "target_id": existing_gene_layer.get("id"), "field": "label", "value": gene})
        if switching_from_region:
            operations.append({"op": "update", "target_kind": "layer", "target_id": existing_gene_layer.get("id"), "field": "height_cm", "value": 0.5})
            if annotation_panel is not None:
                operations.append({"op": "update", "target_kind": "panel", "target_id": annotation_panel.get("id"), "field": "height_cm", "value": 0.5})
    annotation_name = Path(str(track_annotation_path)).name if track_annotation_path else reference_label
    if moved:
        if has_gene_track:
            reply = f"已切换到 {location.chrom}:{target_start:,}-{target_end:,}，并从 {annotation_name} 筛出 {gene} 的注释记录；轨道中不包含其他基因。"
        else:
            reply = f"已切换到 {location.chrom}:{target_start:,}-{target_end:,}，并从 {annotation_name} 筛出 {gene} 的注释记录；原 Hi-C 图层保留，轨道中不包含其他基因。"
    else:
        reply = f"将从 {annotation_name} 筛出 {gene} 的注释记录，轨道中不包含其他基因；保留当前视野和其余图层。"
    if any(token in message for token in ("还有其他", "还有别的", "其他可以标注", "别的可以标注")):
        gene_count = service.references.complete_gene_count(build)
        if gene_count:
            reply += f" 项目公共 {reference_label} 参考包含 {gene_count:,} 条基因记录，可继续输入其他基因符号或 Ensembl gene ID。"
        elif annotation_path:
            reply += f" 当前使用已导入的 {build} 注释；可继续输入该 GTF/GFF 中的基因符号或 gene ID。"
    return IntentResult(
        "patch",
        reply,
        {"summary": f"添加 {gene} 基因注释", "operations": operations},
        planner=f"reference:{build}",
    )


def _annotation_question_intent(
    service: WorkspaceService,
    session: FigureSession,
    message: str,
) -> Optional[IntentResult]:
    """Answer annotation capability questions without accidentally editing the figure."""
    compact = re.sub(r"\s+", "", message).lower()
    asks_other = any(token in compact for token in (
        "还有其他", "还有别的", "其他可以", "别的可以", "还能标注", "可以标注哪些", "可以标注什么",
    ))
    asks_beyond_genes = any(token in compact for token in (
        "除了基因", "除基因", "其他轨道", "别的轨道", "还有什么轨道", "支持哪些轨道",
    ))
    if not (asks_other or asks_beyond_genes):
        return None

    # A compound imperative such as “添加基因轨道，标注 FOXJ1 吧，还有其他吗”
    # should still execute the named edit; the mutation reply will also list
    # the other available genes.
    explicit = re.search(r"([A-Za-z][A-Za-z0-9-]{1,19})", message)
    explicit_gene = explicit.group(1).upper() if explicit else None
    begins_with_action = compact.startswith(("添加", "标注", "画", "显示", "加入"))
    if explicit_gene and begins_with_action:
        return None

    spec = session.current_spec
    build = _session_reference_build(session)
    if asks_beyond_genes or "轨道" in compact:
        layer_counts: Dict[str, int] = {}
        for panel in spec.get("panels", []):
            for layer in panel.get("layers", []):
                if layer.get("visible", True):
                    kind = str(layer.get("kind") or "unknown")
                    layer_counts[kind] = layer_counts.get(kind, 0) + 1
        current = []
        for kind, label in (("hic", "Hi-C"), ("genes", "基因"), ("bigwig", "连续信号"), ("intervals", "区间"), ("loops", "Loop"), ("compartment", "Compartment")):
            if layer_counts.get(kind):
                current.append(f"{label}×{layer_counts[kind]}")
        inventory = spec.get("metadata", {}).get("dataset_inventory", {})
        detected = []
        for role, label in (("signal", "BigWig"), ("intervals", "BED 区间"), ("loops", "Loop"), ("compartment", "E1/Compartment")):
            if inventory.get(role):
                detected.append(f"{label}×{inventory[role]}")
        detected_text = f" 数据目录还识别到：{'、'.join(detected)}。" if detected else ""
        return IntentResult(
            "answer",
            f"不只基因注释。当前图已加载：{'、'.join(current) if current else '尚无可见轨道'}。"
            "CFIZZ 还可以叠加 BigWig 连续信号（ATAC、RNA、ChIP/CUT&Tag 等）、BED 区间/增强子、"
            "BEDPE/TSV Loop、TAD/Insulation 和 E1/A/B Compartment；每一类都必须有对应数据，不能从 Hi-C 热图凭空生成。"
            f"{detected_text}",
            planner="reference:capabilities",
        )

    user_annotation = next(
        (
            source
            for source in spec.get("data_sources", [])
            if isinstance(source, dict) and source.get("type") in {"gtf", "gff"} and source.get("path")
        ),
        None,
    )
    if service.references.has_complete_annotation(build):
        reference = service.references._build(build)
        return IntentResult(
            "answer",
            f"可以。项目已配置 {reference.annotation} 完整注释，共 {service.references.complete_gene_count(build):,} 条基因记录。"
            "直接输入基因符号（如 TP53、MYC）或 Ensembl gene ID，Agent 会定位区域并绘制基因轨道，无需再提供 GTF。",
            planner="reference:capabilities",
        )
    if user_annotation:
        return IntentResult(
            "answer",
            f"当前选择 {build}，并已载入 {user_annotation.get('label') or '用户 GTF/GFF'}。"
            "可以定位和标注该注释文件中存在的基因；请确保文件版本与数据一致。",
            planner="reference:capabilities",
        )
    genes = service.references.bundled_gene_names(build)
    if genes:
        return IntentResult("answer", f"当前可直接标注：{'、'.join(genes)}。", planner="reference:capabilities")
    return IntentResult(
        "answer",
        f"当前选择 {build}；坐标区域绘图可用，但项目未内置该版本的完整基因注释。"
        f"请导入匹配 {build} 的 GTF/GFF 后，再使用基因名定位或标注。",
        planner="reference:capabilities",
    )


def _region_overlaps(viewport: Dict[str, Any], chrom: str, start: int, end: int) -> bool:
    current_chrom = str(viewport.get("chrom", ""))
    if current_chrom.lower().removeprefix("chr") != chrom.lower().removeprefix("chr"):
        return False
    return int(viewport.get("start", 0)) < end and int(viewport.get("end", 0)) > start


def _confirmed_resolution(message: str):
    match = re.fullmatch(
        r"(?:我)?确认(?:两个文件是配对的|配对无误|配对)?[，,。]?(?:热图)?(?:用|使用|设为|改成)?"
        r"(?:分辨率(?:为|用)?)?(\d+(?:\.\d+)?)([km]?)bp?(?:分辨率)?(?:绘制|画图)?(?:[，,]能做吗)?[?？。！!]*",
        re.sub(r"\s+", "", message), re.I,
    )
    if match:
        return SimpleIntentInterpreter._scaled_number(*match.groups())


def _pairing_confirmation_text(message: str) -> bool:
    # A pairing reply must never approve a pending scientific edit.
    return bool(re.fullmatch(
        r"(?:已经配对|已配对|确认配对|确认该配对|配对正确|配对无误|确认样本配对|按建议配对|"
        r"confirm pairings?|already paired|pairings? confirmed)[。！.! ]*", message.strip(), re.I,
    ))


def _confirmation_text(message: str) -> bool:
    if _confirmed_resolution(message):
        return True
    compact = re.sub(r"\s+", "", message).lower()
    if compact in {
        "确定", "确认", "确定一下", "确认一下", "我确认", "我确定", "可以", "好的", "好",
        "是", "是的", "没问题", "开始吧", "就这样", "ok", "yes", "继续", "执行",
        "a", "选择a", "选a",
    }:
        return True
    return bool(re.fullmatch(r"(?:确定|确认)(?:一下|执行|生成|绘图|画图|开始)?", compact))


def _cancellation_text(message: str) -> bool:
    compact = re.sub(r"\s+", "", str(message or "")).lower()
    if compact in {"取消", "不用", "不要", "否", "不", "放弃", "先不画", "不画", "取消生成", "取消执行", "no", "cancel"}:
        return True
    return bool(re.fullmatch(r"(?:取消|不要|不用)(?:生成|执行|画图)?", compact))


def _blank_chat_spec(session_id: str) -> Dict[str, Any]:
    """Return a valid, non-renderable FigureSpec for a fresh chat.

    Keeping this as a FigureSpec (rather than using a separate UI-only state)
    means the existing chat/history APIs can be used immediately.  The draft
    marker is removed when a data-backed workflow is confirmed.
    """
    return {
        "schema_version": "0.1",
        "figure_type": "hic_triangle",
        "figure_id": f"{session_id}_figure",
        "title": "尚未载入图形",
        "data_sources": [],
        "viewport": {
            "chrom": "chr1",
            "start": 0,
            "end": 2_000_000,
            "coordinate_system": "0-based-half-open",
        },
        "analysis": {
            "resolution": "auto",
            "balance": True,
            "normalization": "raw",
            "shared_color_scale": True,
        },
        "panels": [{
            "id": "draft_panel",
            "kind": "hic_heatmap",
            "label": "Hi-C",
            "height_cm": "auto",
            "layers": [],
        }],
        "layout": {
            "width_cm": 12,
            "gap_cm": 0.15,
            "left_margin_cm": 1.5,
            "right_margin_cm": 2,
            "font_size": 5,
        },
        "export": {
            "formats": ["svg", "png", "pdf"],
            "dpi": 300,
            "output_basename": f"{session_id}_figure",
        },
        "metadata": {"draft": True},
    }


def _single_hic_spec(
    session_id: str,
    title: Optional[str],
    hic_path: str,
    data_type: str,
    chrom: str,
    start: int,
    end: int,
    resolution: int,
    figure_type: str = "hic_triangle",
    reference: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    labels = {
        "hic_triangle": "Hi-C triangle heatmap",
        "hic_square": "Hi-C square heatmap",
        "tad_insulation": "TAD / Insulation",
        "compartment": "A/B compartment",
        "loop_heatmap": "loop-annotated Hi-C heatmap",
        "loop_apa": "loop APA",
        "compartment_saddle": "compartment saddle",
        "tad_boundary_pileup": "TAD boundary pileup",
    }
    return {
        "schema_version": "0.1",
        "figure_type": figure_type,
        "figure_id": f"{session_id}_figure",
        "title": title or f"{Path(hic_path).stem} {labels[figure_type]}",
        "data_sources": [{"id": "hic_main", "type": data_type, "path": hic_path,
                          "sample": Path(hic_path).stem, "label": Path(hic_path).stem}],
        "viewport": {
            "chrom": chrom,
            "start": start,
            "end": end,
            "coordinate_system": "0-based-half-open",
        },
        "analysis": {"resolution": resolution, "balance": True, "normalization": "raw", "shared_color_scale": True},
        "panels": [{
            "id": "hic_panel",
            "kind": "hic_heatmap",
            "label": "Hi-C",
            "height_cm": "auto",
            "layers": [{
                "id": "hic_main_layer",
                "kind": "hic",
                "source_id": "hic_main",
                "label": Path(hic_path).stem,
                "visible": True,
                "style": {"cmap": "Reds", "triangle_ratio": 0.5, "flip_vertical": False},
            }],
        }],
        "layout": {"width_cm": 12, "gap_cm": 0.15, "left_margin_cm": 1.5, "right_margin_cm": 2},
        "export": {"formats": ["svg", "png", "pdf"], "dpi": 300, "output_basename": f"{session_id}_figure"},
        "metadata": {"reference": reference or {"id": "hg38", "assembly": "GRCh38"}},
    }


app = create_app()
