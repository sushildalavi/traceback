from __future__ import annotations

from tracebackEngine.diagnosticTools.base import ToolRegistry
from tracebackEngine.diagnosticTools.contextTools import (
    GetDeploymentHistory,
    GetServiceConfiguration,
    InspectSourceCode,
    SearchLogTemplates,
)
from tracebackEngine.diagnosticTools.metricTools import CompareTimeWindows, GetAnomalousMetrics, GetServiceMetrics
from tracebackEngine.diagnosticTools.traceTools import (
    GetDependencyGraph,
    GetFailedTraces,
    GetServiceDependencies,
    GetTraceDetails,
)

GRAPH_TOOLS = ("getDependencyGraph", "getServiceDependencies")


def defaultRegistry() -> ToolRegistry:
    return ToolRegistry(
        [
            GetServiceMetrics(),
            GetAnomalousMetrics(),
            CompareTimeWindows(),
            SearchLogTemplates(),
            GetFailedTraces(),
            GetTraceDetails(),
            GetDependencyGraph(),
            GetServiceDependencies(),
            GetDeploymentHistory(),
            GetServiceConfiguration(),
            InspectSourceCode(),
        ]
    )


def toolCatalogForPrompt(registry: ToolRegistry | None = None) -> str:
    return (registry or defaultRegistry()).catalogForPrompt()
