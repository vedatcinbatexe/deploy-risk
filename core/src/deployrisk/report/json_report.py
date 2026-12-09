"""The JSON report: ``Report.to_json`` plus how the score was computed."""

from __future__ import annotations

from deployrisk.engine.findings import Report
from deployrisk.engine.jsonutil import JsonValue, dumps
from deployrisk.engine.scoring import BANDS, WEIGHTS, points


def render_json(report: Report) -> str:
    document = report.to_json()
    document["findings"] = [
        {**finding.to_json(), "points": points(finding)} for finding in report.findings
    ]
    scoring: dict[str, JsonValue] = {
        "raw": sum(points(f) for f in report.findings),
        "weights": {s.name: w for s, w in WEIGHTS.items()},
    }
    if report.level is not None:
        scoring["band"] = list[JsonValue](BANDS[report.level])
    document["scoring"] = scoring
    return dumps(document)
