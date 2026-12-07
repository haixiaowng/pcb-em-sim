"""Self-contained static HTML report (placeholder; replaced below)."""
from __future__ import annotations
import html, json
from pathlib import Path


def write_report(run_path, doc, manifest, board) -> Path:
    p = Path(run_path) / "report.html"
    p.write_text("<html><body><pre>" + html.escape(json.dumps(doc["findings"], indent=1)) + "</pre></body></html>")
    return p
