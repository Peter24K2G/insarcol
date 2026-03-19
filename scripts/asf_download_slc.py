#!/usr/bin/env python3
"""Search & download Sentinel-1 SLC (IW) ZIPs from ASF via asf_search.

CLI interface expected by insarcol cli.py download_slcs command.
"""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path


def _parse_args():
    p = argparse.ArgumentParser(description="ASF SLC downloader")
    p.add_argument("--bbox", nargs=4, type=float, required=True,
                    metavar=("MINLON", "MINLAT", "MAXLON", "MAXLAT"))
    p.add_argument("--start", required=True, help="YYYY-MM-DD")
    p.add_argument("--end", required=True, help="YYYY-MM-DD")
    p.add_argument("--orbit", required=True, choices=["ASC", "DESC"])
    p.add_argument("--path-number", type=int, default=None)
    p.add_argument("--out", type=str, default="data/sentinel1_slc")
    p.add_argument("--tmp", type=str, default=None)
    p.add_argument("--processes", type=int, default=4)
    p.add_argument("--monthly", action="store_true")
    p.add_argument("--monthly-strategy", default="median",
                    choices=["first", "median", "last", "grace"])
    p.add_argument("--monthly-target-day", type=int, default=15)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--estimate-only", action="store_true")
    p.add_argument("--out-json", type=str, default=None)
    return p.parse_args()


def _search_asf(bbox, start, end, orbit, path_number):
    """Search ASF for Sentinel-1 SLC IW products."""
    import asf_search as asf

    flight_dir = asf.FLIGHT_DIRECTION.ASCENDING if orbit == "ASC" else asf.FLIGHT_DIRECTION.DESCENDING

    kwargs = dict(
        platform=asf.PLATFORM.SENTINEL1,
        processingLevel=asf.PRODUCT_TYPE.SLC,
        beamMode=asf.BEAMMODE.IW,
        start=start,
        end=end,
        intersectsWith=_bbox_to_wkt(bbox),
        flightDirection=flight_dir,
    )
    if path_number is not None:
        kwargs["relativeOrbit"] = [path_number]

    print(f"Searching ASF: orbit={orbit}, path={path_number}, {start} to {end} ...")
    results = asf.search(**kwargs)
    print(f"  Found {len(results)} granules")
    return results


def _bbox_to_wkt(bbox):
    """Convert [minlon, minlat, maxlon, maxlat] to WKT POLYGON."""
    lon1, lat1, lon2, lat2 = bbox
    return (
        f"POLYGON(({lon1} {lat1},{lon2} {lat1},{lon2} {lat2},{lon1} {lat2},{lon1} {lat1}))"
    )


def _monthly_filter(results, strategy, target_day):
    """Keep 1 acquisition per calendar month."""
    from collections import defaultdict

    by_month = defaultdict(list)
    for r in results:
        props = r.properties
        dt_str = props.get("startTime") or props.get("processingDate", "")
        dt = datetime.fromisoformat(dt_str.replace("Z", "+00:00"))
        key = (dt.year, dt.month)
        by_month[key].append((dt, r))

    selected = []
    for key in sorted(by_month.keys()):
        items = sorted(by_month[key], key=lambda x: x[0])
        if strategy == "first":
            selected.append(items[0][1])
        elif strategy == "last":
            selected.append(items[-1][1])
        elif strategy == "median":
            selected.append(items[len(items) // 2][1])
        elif strategy == "grace":
            # Pick the one closest to target_day
            target = datetime(key[0], key[1], min(target_day, 28),
                              tzinfo=items[0][0].tzinfo)
            best = min(items, key=lambda x: abs((x[0] - target).total_seconds()))
            selected.append(best[1])
    return selected


def _download_results(results, out_dir, processes, tmp_dir=None):
    """Download SLC ZIPs using asf_search's built-in downloader."""
    import asf_search as asf

    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    # Get Earthdata session from .netrc
    session = asf.ASFSession()
    try:
        session.auth_with_creds(
            *_read_netrc_earthdata()
        )
    except Exception:
        # Fallback: try token-based or cookie-based auth
        try:
            session.auth_with_cookiejar()
        except Exception:
            print("WARNING: Could not authenticate. Downloads may fail.")

    print(f"Downloading {len(results)} SLC ZIPs to {out_path} (processes={processes}) ...")

    # Check which files already exist
    existing = {f.name for f in out_path.glob("*.zip")}
    to_download = []
    for r in results:
        fname = r.properties.get("fileName", "")
        if fname in existing:
            print(f"  SKIP (exists): {fname}")
        else:
            to_download.append(r)

    if not to_download:
        print("All files already downloaded!")
        return

    print(f"  {len(to_download)} new files to download, {len(existing)} already exist")

    results_obj = asf.ASFSearchResults(to_download)
    results_obj.download(
        path=str(out_path),
        session=session,
        processes=processes,
    )
    print("Download complete.")


def _read_netrc_earthdata():
    """Read earthdata credentials from ~/.netrc."""
    import netrc
    nrc = netrc.netrc(os.path.expanduser("~/.netrc"))
    auth = nrc.authenticators("urs.earthdata.nasa.gov")
    if auth is None:
        raise RuntimeError("No earthdata entry in ~/.netrc")
    return auth[0], auth[2]  # login, password


def main():
    args = _parse_args()
    results = _search_asf(args.bbox, args.start, args.end, args.orbit, args.path_number)

    if args.monthly and results:
        results = _monthly_filter(results, args.monthly_strategy, args.monthly_target_day)
        print(f"  After monthly filter ({args.monthly_strategy}): {len(results)} granules")

    # Sort by date
    results = sorted(results, key=lambda r: r.properties.get("startTime", ""))

    # Summary
    total_bytes = sum(r.properties.get("bytes", 0) or 0 for r in results)
    total_gib = total_bytes / (1024 ** 3)
    print(f"\nSummary: {len(results)} scenes, ~{total_gib:.1f} GiB")

    if args.estimate_only or args.dry_run:
        print("\n=== Estimate / Dry-run ===")
        for i, r in enumerate(results):
            props = r.properties
            dt = props.get("startTime", "?")[:10]
            fname = props.get("fileName", "?")
            sz = (props.get("bytes", 0) or 0) / (1024 ** 3)
            print(f"  {i + 1:3d}. {dt}  {fname}  ({sz:.2f} GiB)")

        if args.out_json:
            report = {
                "count": len(results),
                "total_gib": round(total_gib, 2),
                "scenes": [
                    {
                        "date": r.properties.get("startTime", "")[:10],
                        "fileName": r.properties.get("fileName", ""),
                        "bytes": r.properties.get("bytes", 0),
                    }
                    for r in results
                ],
            }
            Path(args.out_json).parent.mkdir(parents=True, exist_ok=True)
            with open(args.out_json, "w") as f:
                json.dump(report, f, indent=2)
            print(f"Report written to {args.out_json}")
        return

    # Actual download
    _download_results(results, args.out, args.processes, args.tmp)


if __name__ == "__main__":
    main()
