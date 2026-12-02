from __future__ import annotations

from drain3 import TemplateMiner
from drain3.masking import MaskingInstruction
from drain3.template_miner_config import TemplateMinerConfig

from tracebackEngine.logIntelligence.sanitize import sanitizeLogText

_MASKS = (
    (r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b", "UUID"),
    (r"\b0x[0-9a-fA-F]+\b", "HEX"),
    (r"\b\d+(\.\d+)?\b", "NUM"),
)


def newMiner(similarity: float = 0.5, depth: int = 4) -> TemplateMiner:
    config = TemplateMinerConfig()
    config.drain_sim_th = similarity
    config.drain_depth = depth
    config.profiling_enabled = False
    config.masking_instructions = [MaskingInstruction(p, name) for p, name in _MASKS]
    return TemplateMiner(config=config)


class TemplateIndex:
    """Drain3 wrapper with stable cluster IDs and sanitized input."""

    def __init__(self, similarity: float = 0.5):
        self._miner = newMiner(similarity)

    def add(self, message: str) -> tuple[int, str]:
        result = self._miner.add_log_message(sanitizeLogText(message, 500))
        return int(result["cluster_id"]), str(result["template_mined"])

    def template(self, clusterId: int) -> str:
        for cluster in self._miner.drain.clusters:
            if cluster.cluster_id == clusterId:
                return str(cluster.get_template())
        return ""
