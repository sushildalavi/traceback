import json
import sys

import pytest

pytest.importorskip("mcp")
pandas = pytest.importorskip("pandas")

from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402


async def test_client_can_list_and_call_tools_over_stdio(tmp_path):
    times = list(range(1000, 1400, 5))
    pandas.DataFrame(
        {"time": times, "pay_cpu": [90.0 if t >= 1200 else 5.0 for t in times], "web_cpu": [5.0] * len(times)}
    ).to_parquet(tmp_path / "metrics.parquet")
    (tmp_path / "inject_time.txt").write_text("1200")
    params = StdioServerParameters(command=sys.executable, args=["-m", "apps.mcp.server", "--caseDir", str(tmp_path)])

    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        names = [t.name for t in (await session.list_tools()).tools]
        assert "rankRootCauses" in names and "inspectSourceCode" not in names
        ranked = json.loads((await session.call_tool("rankRootCauses", {})).content[0].text)
        assert ranked[0]["service"] == "pay"
        refused = await session.call_tool("inspectSourceCode", {})
        assert refused.isError
