"""Build the static version of the demo for GitHub Pages: docs/play/.

    uv run python -m demo.site            # or: make site

The live demo needs a server (the LLM key, the Java services, Prometheus...). This page
needs nothing: it is the same console (demo/static/) in "static mode", playing the
fix_resolved eval's recorded incidents for all 10 scenarios, including the ones the
agent got wrong. GitHub Pages serves the repository's docs/ folder, so the page is at
https://<user>.github.io/<repo>/play/.

Output:
    docs/play/index.html           demo/static/index.html with data-mode="static"
    docs/play/static/              app.js, style.css (copied)
    docs/play/recordings/<id>.json one per scenario (see recordings.py)
    docs/play/recordings/index.json what /api/info returns on the server
    docs/.nojekyll                 serve files as they are (no Jekyll processing)
"""

import argparse
import json
import shutil
import sys
from pathlib import Path

from demo.live import scenario_info
from demo.recordings import DEFAULT_SOURCE, build
from faults.scenario import load_scenarios

STATIC = Path(__file__).parent / "static"
DEFAULT_OUT = Path("docs/play")


def export(out: Path, source: Path) -> list[str]:
    """Write the site into `out` (replacing it). Returns the scenario ids included."""
    if out.exists():
        shutil.rmtree(out)
    (out / "static").mkdir(parents=True)
    (out / "recordings").mkdir()
    html = (STATIC / "index.html").read_text()
    if '<html lang="en">' not in html:
        raise ValueError('index.html: <html lang="en"> not found; can\'t switch on static mode')
    (out / "index.html").write_text(
        html.replace('<html lang="en">', '<html lang="en" data-mode="static">', 1)
    )
    for name in ("app.js", "style.css"):
        shutil.copy(STATIC / name, out / "static" / name)

    scenarios, model = [], None
    for s in load_scenarios():
        recording = build(s.id, source)
        model = recording["model"]
        (out / "recordings" / f"{s.id}.json").write_text(json.dumps(recording) + "\n")
        scenarios.append({**scenario_info(s), "has_recording": True})
    index = {
        "scenarios": scenarios,
        "live_enabled": False,
        "runs_left_today": 0,
        "busy": False,
        "current": None,
        "model": model,
    }
    (out / "recordings" / "index.json").write_text(json.dumps(index) + "\n")
    (out.parent / ".nojekyll").touch()
    return [s["id"] for s in scenarios]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the static demo for GitHub Pages")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--from", dest="source", type=Path, default=DEFAULT_SOURCE)
    args = parser.parse_args(argv)
    ids = export(args.out, args.source)
    print(f"{args.out}: {len(ids)} scenarios ({', '.join(ids)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
