"""Create or update the Cloud Monitoring dashboard from observe/gcp.py's PANELS.

    python3 -m observe.dashboard [--project P] [--print]

The JSON it sends is written to observe/dashboard.json too, so it can be
imported by hand (Monitoring > Dashboards > Create > JSON).
"""

import argparse
import json
import pathlib

from observe.gcp import DASHBOARD_NAME, PANELS, Cloud, panel_queries

HERE = pathlib.Path(__file__).resolve().parent


def build():
    tiles = []
    width, height = 24, 16
    for i, panel in enumerate(PANELS):
        datasets = []
        for name, query in panel_queries(panel, "${__interval}"):
            ds = {"plotType": "LINE", "targetAxis": "Y1", "timeSeriesQuery": {"prometheusQuery": query, "unitOverride": panel["unit"]}}
            if name:
                ds["legendTemplate"] = name
            datasets.append(ds)
        tiles.append({
            "xPos": (i % 2) * width, "yPos": (i // 2) * height, "width": width, "height": height,
            "widget": {"title": panel["title"], "xyChart": {"dataSets": datasets, "yAxis": {"scale": "LINEAR"}}},
        })
    y = (len(PANELS) + 1) // 2 * height
    tiles.append({
        "xPos": 0, "yPos": y, "width": 48, "height": 20,
        "widget": {"title": "Service logs (adk-otel), each line linked to its trace",
                   "logsPanel": {"filter": 'logName:"adk-otel"'}},
    })
    return {"displayName": DASHBOARD_NAME, "mosaicLayout": {"columns": 48, "tiles": tiles}}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--project")
    parser.add_argument("--print", action="store_true", help="print the JSON, send nothing")
    args = parser.parse_args()

    body = build()
    (HERE / "dashboard.json").write_text(json.dumps(body, indent=2) + "\n")
    if args.print:
        print(json.dumps(body, indent=2))
        return

    cloud = Cloud(args.project)
    base = f"https://monitoring.googleapis.com/v1/projects/{cloud.project}/dashboards"
    existing = cloud.find_dashboard()
    if existing:
        body["etag"] = existing["etag"]
        r = cloud.session.patch(f"https://monitoring.googleapis.com/v1/{existing['name']}", json=body)
        verb = "updated"
    else:
        r = cloud.session.post(base, json=body)
        verb = "created"
    if not r.ok:
        raise SystemExit(f"{r.status_code} {r.text}")
    print(f"{verb} '{DASHBOARD_NAME}' in {cloud.project}")
    print(cloud.dashboard_url())


if __name__ == "__main__":
    main()
