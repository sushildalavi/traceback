"""Maps an incident's telemetryRef to a TelemetrySource.

  snapshot:<file>  frozen recorded telemetry under the artifact directory (survives retention expiry)
  live             Prometheus + Jaeger + Loki composite (laboratory must be running)
"""

from __future__ import annotations

from pathlib import Path

from tracebackEngine.ingestion.composite import CompositeTelemetrySource
from tracebackEngine.ingestion.jaeger import JaegerSource
from tracebackEngine.ingestion.loki import LokiSource
from tracebackEngine.ingestion.prometheus import PrometheusSource
from tracebackEngine.ingestion.recorded import RecordedTelemetrySource, TelemetrySnapshot
from tracebackEngine.schemas import IncidentRecord
from tracebackEngine.settings import Settings
from tracebackEngine.telemetry import TelemetryError, TelemetrySource


def snapshotPath(settings: Settings, ref: str) -> Path:
    root = (Path(settings.artifactDir) / "snapshots").resolve()
    path = (root / ref.removeprefix("snapshot:")).resolve()
    if root not in path.parents:
        raise TelemetryError("snapshot reference escapes the artifact directory")
    return path


def openLiveSource(settings: Settings) -> CompositeTelemetrySource:
    return CompositeTelemetrySource(
        metrics=PrometheusSource(settings.prometheusUrl),
        traces=JaegerSource(settings.jaegerUrl),
        logs=LokiSource(settings.lokiUrl),
    )


def openTelemetrySource(settings: Settings, incident: IncidentRecord) -> TelemetrySource:
    ref = incident.telemetryRef or ""
    if ref.startswith("snapshot:"):
        path = snapshotPath(settings, ref)
        if not path.is_file():
            raise TelemetryError(f"snapshot {ref} not found")
        return RecordedTelemetrySource(TelemetrySnapshot.load(path))
    if ref == "live":
        return openLiveSource(settings)
    raise TelemetryError(f"incident {incident.incidentId} has no usable telemetryRef")
