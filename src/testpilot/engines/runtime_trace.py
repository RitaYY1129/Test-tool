from __future__ import annotations

import re
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any


@dataclass(slots=True)
class TraceEvent:
    kind: str
    name: str
    status: str = "observed"
    timestamp: str = ""
    source: str = "workflow_runner"
    data: dict[str, Any] | None = None

    def __post_init__(self):
        if not self.timestamp:
            self.timestamp = datetime.now().isoformat(timespec="milliseconds")
        if self.data is None:
            self.data = {}

    def to_dict(self):
        return asdict(self)


class TraceCollector:
    def __init__(self, trace_id: str | None = None, *, capture_external: bool = False):
        self.trace_id = trace_id or uuid.uuid4().hex
        self.capture_external = capture_external
        self.events: list[TraceEvent] = []

    def record(self, kind: str, name: str, status: str = "observed", source: str = "workflow_runner", **data):
        event = TraceEvent(kind, name, status, source=source, data=data)
        self.events.append(event)
        return event

    def start_span(self, name: str, **data):
        return self.record("span.start", name, data=data)

    def finish_span(self, name: str, status: str = "passed", **data):
        return self.record("span.finish", name, status=status, data=data)

    def http_headers(self, headers: dict, name: str) -> dict:
        if not self.capture_external:
            return headers
        span_id = uuid.uuid4().hex[-16:]
        self.record("http.client", name, span_id=span_id)
        return {key: value for key, value in headers.items() if key.lower() not in {"traceparent", "tracestate"}} | {
            "traceparent": f"00-{self.trace_id}-{span_id}-01",
        }

    def to_dict(self):
        return {"trace_id": self.trace_id, "external_capture": self.capture_external,
                "events": [event.to_dict() for event in self.events]}


def read_otlp_spans(payload: dict) -> list[tuple[str, TraceEvent]]:
    spans = []
    for resource in _objects(payload, "resourceSpans"):
        attributes = _objects(resource.get("resource") or {}, "attributes")
        service = next((item.get("value") for item in attributes if item.get("key") == "service.name"), None)
        service_name = _trace_text(service.get("stringValue"), "外部服务") if isinstance(service, dict) else "外部服务"
        for scope in _objects(resource, "scopeSpans"):
            for span in _objects(scope, "spans"):
                if len(spans) >= 100:
                    raise ValueError("每批最多接收 100 个 Trace Span。")
                trace_id = _span_id(span.get("traceId"), 32)
                span_id = _span_id(span.get("spanId"), 16)
                parent = _span_id(span["parentSpanId"], 16) if span.get("parentSpanId") else ""
                started = _unix_nanos(span.get("startTimeUnixNano"))
                ended = _unix_nanos(span.get("endTimeUnixNano"))
                if ended < started:
                    raise ValueError("Trace Span 结束时间早于开始时间。")
                status = span.get("status")
                status_code = status.get("code") if isinstance(status, dict) else None
                timestamp = datetime.fromtimestamp(started // 10**9, timezone.utc).isoformat()
                data = {"span_id": span_id, "parent_span_id": parent, "duration_ms": (ended - started) / 10**6}
                event = TraceEvent("otlp.span", _trace_text(span.get("name"), "未命名 Span"),
                                   "error" if status_code == 2 else "passed" if status_code == 1 else "observed",
                                   timestamp, service_name, data)
                spans.append((trace_id, event))
    return spans


def _objects(value, field):
    items = value.get(field, []) if isinstance(value, dict) else None
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise ValueError(f"Trace {field} 格式无效。")
    return items


def _span_id(value, length):
    if not isinstance(value, str) or not re.fullmatch(rf"[a-fA-F0-9]{{{length}}}", value) or not int(value, 16):
        raise ValueError("Trace 或 Span ID 格式无效。")
    return value.lower()


def _unix_nanos(value):
    if type(value) not in (int, str) or not re.fullmatch(r"[0-9]{1,19}", str(value)) or not 0 < int(value) <= 2**63 - 1:
        raise ValueError("Trace Span 时间格式无效。")
    return int(value)


def _trace_text(value, fallback):
    if not isinstance(value, str):
        return fallback
    return " ".join(value[:256].split()) or fallback
