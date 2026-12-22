"""Request-local model accounting. Only provider-reported counts are recorded."""
from __future__ import annotations

import csv
import io
import json
import logging
import re
import threading
import time
import uuid
from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)
_LOCK = threading.Lock()
_current_turn = ContextVar("cfizz_usage_turn", default=None)
COUNTS = ("prompt_tokens", "completion_tokens", "total_tokens", "cached_tokens", "reasoning_tokens")


def _get(obj, name):
    return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)


def normalize_usage(response_or_usage):
    usage = _get(response_or_usage, "usage")
    if usage is None:
        usage = response_or_usage

    def count(*paths):
        for path in paths:
            value = usage
            for part in path.split("."):
                value = _get(value, part)
            if type(value) is int and value >= 0:
                return value
        return None

    prompt = count("prompt_tokens", "input_tokens")
    completion = count("completion_tokens", "output_tokens")
    total = count("total_tokens")
    if total is None and prompt is not None and completion is not None:
        total = prompt + completion
    return dict(prompt_tokens=prompt, completion_tokens=completion, total_tokens=total,
                cached_tokens=count("prompt_cache_hit_tokens", "prompt_tokens_details.cached_tokens",
                                    "input_tokens_details.cached_tokens"),
                reasoning_tokens=count("completion_tokens_details.reasoning_tokens",
                                       "output_tokens_details.reasoning_tokens"),
                usage_available=any(v is not None for v in (prompt, completion, total)))


def _now():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _redact(text):
    text = re.sub(r"(?i)(?:bearer\s+|(?:api[_ -]?key|authorization)[\"']?\s*[:=]\s*[\"']?(?:bearer\s+)?)[^\s,\"';]+",
                  "[REDACTED]", text)
    text = re.sub(r"(?i)(?:sk|ds)-[a-z0-9_-]{6,}", "[REDACTED]", text)
    return re.sub(r"(?:[A-Za-z]:[\\/]|(?<![\w.])/(?:[^/\s]+/)+)[^\s，。；,;]*", "[path]", text)


def _totals(rows):
    result = {}
    for field in COUNTS:
        known = [row[field] for row in rows if row.get(field) is not None]
        result[field] = sum(known) if known or not rows else None
    result["usage_available"] = not rows or any(row["usage_available"] for row in rows)
    result["usage_complete"] = all(row.get("usage_complete", True) and
                                   all(row.get(k) is not None for k in COUNTS[:3]) for row in rows)
    return result


def aggregate(turns):
    return dict(turns=len(turns), api_calls=sum(row["api_calls"] for row in turns), **_totals(turns))


def grouped(turns, field):
    groups = defaultdict(list)
    for row in turns:
        key = row["timestamp_start"][:10] if field == "date" else row[field]
        groups[key].append(row)
    return [{field: key, **aggregate(rows)} for key, rows in groups.items()]


class UsageRecorder:
    def __init__(self, runtime_root):
        self.directory = Path(runtime_root) / "token_usage"

    def append(self, kind, row):
        try:
            line = json.dumps(row, ensure_ascii=False) + "\n"
            with _LOCK:
                self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
                with (self.directory / (kind + ".jsonl")).open("a", encoding="utf-8") as stream:
                    stream.write(line)
                    stream.flush()
        except (OSError, TypeError, ValueError):
            log.warning("Could not write usage %s", kind)

    def read(self, kind, session_id=None, start=None, end=None, provider=None):
        rows, skipped = [], 0
        try:
            with (self.directory / (kind + ".jsonl")).open("rb") as stream:
                for line in stream:
                    try:
                        row = json.loads(line)
                        stamp = row["timestamp_start" if kind == "turns" else "timestamp"]
                        if not all(isinstance(row[k], str) for k in ("session_id", "turn_id", "operation_kind", "provider")) or not isinstance(stamp, str):
                            raise ValueError
                        if kind == "turns" and (type(row["api_calls"]) is not int or
                                not isinstance(row["model"], (str, type(None))) or "usage_available" not in row):
                            raise ValueError
                        if any(type(row.get(k)) not in (int, type(None)) for k in COUNTS):
                            raise ValueError
                        if session_id and row["session_id"] != session_id:
                            continue
                        if provider and row["provider"] != provider:
                            continue
                        if (start and stamp < start) or (end and stamp[:len(end)] > end):
                            continue
                        rows.append(row)
                    except (ValueError, KeyError, TypeError):
                        skipped += 1
        except FileNotFoundError:
            pass
        return rows, skipped


def current_turn():
    state = _current_turn.get()
    return state[1] if state is not None else None


@contextmanager
def usage_turn_context(recorder, session_id, operation_kind, version_before=None, message=None):
    started = time.perf_counter()
    attempts = []
    turn = dict(turn_id="turn_" + uuid.uuid4().hex, session_id=session_id,
                timestamp_start=_now(), operation_kind=operation_kind,
                version_before=version_before, version_after=version_before,
                message=message, reply=None, job_id=None, planner_final="local",
                intent_action=None, fallback_to_local=False, success=True, error=None)
    token = _current_turn.set((recorder, turn, attempts))
    try:
        yield turn
    except BaseException as exc:
        turn.update(success=False, error=type(exc).__name__)
        raise
    finally:
        _current_turn.reset(token)
        try:
            first = attempts[0] if attempts else {}
            if attempts and attempts[-1]["status"] == "error" and not turn["fallback_to_local"]:
                turn.update(success=False, error=turn["error"] or attempts[-1]["error_type"])
            turn.update(timestamp_end=_now(), latency_ms=round((time.perf_counter()-started)*1000),
                        api_calls=len(attempts), used_ai=bool(attempts),
                        provider=first.get("provider", "local"), model=first.get("model"),
                        **_totals(attempts))
            for key, value in turn.items():
                if isinstance(value, str):
                    turn[key] = _redact(value)
            recorder.append("turns", turn)
        except Exception:
            log.warning("Could not finalize token usage")


@contextmanager
def llm_attempt(planner, *, repair=False):
    """Capture the SDK response before parsing or validating the model's answer."""
    state = _current_turn.get()
    call = {}
    if state is None:
        yield call
        return
    recorder, turn, attempts = state
    started = time.perf_counter()
    error = None
    try:
        yield call
    except BaseException as exc:
        error = type(exc).__name__
        raise
    finally:
        try:
            response = call.get("response")
            row = {k: turn[k] for k in ("turn_id", "session_id", "operation_kind", "version_before")}
            row.update(timestamp=_now(), version_after=None, provider=planner.provider, model=planner.model,
                       planner=f"{planner.provider}:{planner.model}", returned_model=_get(response, "model"),
                       attempt=len(attempts)+1, repair=repair, request_id=_get(response, "id"),
                       status="error" if error else "success", error_type=error,
                       latency_ms=round((time.perf_counter()-started)*1000), **normalize_usage(response))
            row = {k: _redact(v) if isinstance(v, str) else v for k, v in row.items()}
            attempts.append(row)
            recorder.append("attempts", row)
        except Exception:
            log.warning("Could not record model usage")


def export_csv(turns):
    fields = ["turn_id", "timestamp_start", "timestamp_end", "session_id", "operation_kind",
              "provider", "model", "api_calls", *COUNTS, "usage_available", "usage_complete",
              "intent_action", "version_before", "version_after", "planner_final", "fallback_to_local",
              "job_id", "latency_ms", "success", "error", "message"]
    output = io.StringIO()
    writer = csv.DictWriter(output, fields)
    writer.writeheader()
    for turn in turns:
        row = {k: turn.get(k) for k in fields}
        row["message"] = (row["message"] or "")[:200]
        for key, value in row.items():
            if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                row[key] = "'" + value
        writer.writerow(row)
    return output.getvalue().encode("utf-8-sig")
