from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import textwrap
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

import typer

app = typer.Typer(add_completion=False, no_args_is_help=True)


@app.command("version")
def version() -> None:
    from insarcol import __version__

    typer.echo(f"insarcol {__version__}")


@dataclass(frozen=True)
class BBoxLonLat:
    min_lon: float
    min_lat: float
    max_lon: float
    max_lat: float


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _run(cmd: list[str], *, cwd: Optional[Path] = None, env: Optional[dict[str, str]] = None) -> None:
    printable = " ".join(shlex.quote(c) for c in cmd)
    typer.echo(f"\n$ {printable}")
    subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=env, check=True)


def _now_stamp() -> str:
    return datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")


def _warn(msg: str) -> None:
    typer.echo(f"WARN: {msg}")


def _ok(msg: str) -> None:
    typer.echo(f"OK: {msg}")


def _fail(msg: str) -> None:
    raise typer.BadParameter(msg)


def _append_suffix(path: Path, suffix: str) -> Path:
    if not path.suffix:
        return path.with_name(path.name + suffix)
    return path.with_name(path.stem + suffix + path.suffix)


def _normalize_orbit(orbit: str, *, allow_both: bool = True) -> str:
    orbit_u = orbit.upper()
    allowed = {"ASC", "DESC"}
    if allow_both:
        allowed.add("BOTH")
    if orbit_u not in allowed:
        _fail("--orbit must be ASC, DESC" + (" or BOTH" if allow_both else ""))
    return orbit_u


def _expand_orbits(orbit: str) -> list[str]:
    orbit_u = _normalize_orbit(orbit, allow_both=True)
    if orbit_u == "BOTH":
        return ["ASC", "DESC"]
    return [orbit_u]


def _format_run_step_summary(step_num: int, step_name: str) -> str:
    # Based on ISCE2 topsStack README (runs 1-10) + generic heuristics for remaining runs.
    base = {
        1: "Desempaquetado de SLCs y topo del referente. Prepara SLCs y geometría base.",
        2: "Desempaquetado de SLCs secundarios. Prepara los datos del stack para coregistro.",
        3: "Extracción de solapes de bursts para estimar desregistro azimutal (NESD).",
        4: "Geo2rdr + remuestreo de solapes. Alinea solapes secundarios al referente.",
        5: "Estimación de desregistro por pares usando ESD/NESD.",
        6: "Serie temporal de desregistro (azimut/rango) respecto al referente.",
        7: "Geo2rdr + remuestreo de todos los SLCs con correcciones finas.",
        8: "Cálculo de región válida común del stack para evitar bordes inconsistentes.",
        9: "Fusión de bursts. Genera SLC y geometría fusionada.",
        10: "Grilla de baseline (aprox.) para visualización/QA.",
    }

    lower = step_name.lower()
    summary = base.get(step_num)
    if not summary:
        if "unwrap" in lower:
            summary = "Desenvolvimiento de fase (SNAPHU). Convierte fase envuelta a continua."
        elif "interferogram" in lower or "igram" in lower or "ifg" in lower:
            summary = "Generación de interferogramas. Produce fase diferencial y coherencia."
        elif "filter" in lower or "filt" in lower:
            summary = "Filtrado espacial/temporal para reducir ruido en interferogramas."
        elif "coherence" in lower or "cor" in lower:
            summary = "Cálculo de coherencia para evaluar calidad de fase."
        elif "merge" in lower:
            summary = "Fusión de productos (bursts o interferogramas) a mosaico continuo."
        elif "offset" in lower:
            summary = "Cálculo de offsets para mejorar coregistro/ajustes locales."
        elif "geocode" in lower or "geo" in lower:
            summary = "Geocodificación de productos a coordenadas geográficas."
        else:
            summary = "Etapa específica del stack. Revisa el script de run_files para detalle exacto."

    lines = [
        f"Resumen: {summary}",
        "Este paso es insumo directo para la siguiente etapa.",
    ]
    return "\n".join(lines)


def _prompt_continue(*, title: str, details: str, assume_yes: bool = False) -> None:
    typer.echo("\n" + "=" * 72)
    typer.echo(title)
    typer.echo("-" * 72)
    typer.echo(details)
    typer.echo("-" * 72)
    if assume_yes or not sys.stdin.isatty():
        typer.echo("Continuando automáticamente (sin prompt interactivo)...")
        return
    if not typer.confirm("¿Desea continuar?", default=True):
        raise typer.Exit(code=0)


def _clip_netcdf_to_bbox(*, in_nc: Path, out_nc: Path, bbox: BBoxLonLat) -> None:
    try:
        import numpy as np
        from netCDF4 import Dataset
    except Exception as e:
        raise RuntimeError("netCDF4 + numpy are required for --clip-bbox") from e

    with Dataset(in_nc) as src:
        src.set_auto_mask(False)
        lat = np.array(src.variables["lat"][:], dtype=float)
        lon = np.array(src.variables["lon"][:], dtype=float)

        lat_mask = (lat >= bbox.min_lat) & (lat <= bbox.max_lat)
        lon_mask = (lon >= bbox.min_lon) & (lon <= bbox.max_lon)
        if not lat_mask.any() or not lon_mask.any():
            raise RuntimeError("BBox does not intersect NetCDF grid")

        lat_idx = np.where(lat_mask)[0]
        lon_idx = np.where(lon_mask)[0]
        y0, y1 = int(lat_idx.min()), int(lat_idx.max())
        x0, x1 = int(lon_idx.min()), int(lon_idx.max())

        out_lat = lat[y0 : y1 + 1]
        out_lon = lon[x0 : x1 + 1]
        time = src.variables["time"][:]

        out_nc.parent.mkdir(parents=True, exist_ok=True)
        with Dataset(out_nc, "w", format="NETCDF4") as dst:
            dst.set_auto_mask(False)
            dst.createDimension("time", len(time))
            dst.createDimension("lat", len(out_lat))
            dst.createDimension("lon", len(out_lon))

            vlat = dst.createVariable("lat", "f8", ("lat",))
            vlon = dst.createVariable("lon", "f8", ("lon",))
            vtime = dst.createVariable("time", "f8", ("time",))
            vlat[:] = out_lat
            vlon[:] = out_lon
            vtime[:] = time

            for name, vv in [("lat", vlat), ("lon", vlon), ("time", vtime)]:
                if name in src.variables:
                    for ak in src.variables[name].ncattrs():
                        vv.setncattr(ak, src.variables[name].getncattr(ak))

            # Copy remaining variables (3D time/lat/lon only) conservatively
            for var_name, vsrc in src.variables.items():
                if var_name in {"lat", "lon", "time"}:
                    continue
                if vsrc.ndim != 3:
                    continue
                vdst = dst.createVariable(
                    var_name,
                    vsrc.dtype,
                    ("time", "lat", "lon"),
                    zlib=True,
                    complevel=4,
                    shuffle=True,
                    fill_value=getattr(vsrc, "_FillValue", None),
                )
                for ak in vsrc.ncattrs():
                    if ak == "_FillValue":
                        continue
                    vdst.setncattr(ak, vsrc.getncattr(ak))
                vdst[:] = vsrc[:, y0 : y1 + 1, x0 : x1 + 1]

            for ak in src.ncattrs():
                dst.setncattr(ak, src.getncattr(ak))
            dst.setncattr("clip_bbox", f"{bbox.min_lon} {bbox.min_lat} {bbox.max_lon} {bbox.max_lat}")


def _geocode_velocity(
    *,
    mintpy_dir: Path,
    isce_run_dir: Path,
    bbox: BBoxLonLat,
    lat_step: float | None,
    lon_step: float | None,
    dry_run: bool,
) -> Path:
    root = _repo_root()
    mintpy_dir = mintpy_dir.resolve()
    isce_run_dir = isce_run_dir.resolve()
    lat, lon = _discover_geom_lookup_files(isce_run_dir)
    input_h5 = mintpy_dir / "velocity.h5"
    out_h5 = mintpy_dir / "geo_velocity.h5"
    if not input_h5.exists() and not dry_run:
        raise typer.BadParameter(f"Missing velocity.h5 in {mintpy_dir}")
    cmd = [
        _conda_exe(),
        "run",
        "-n",
        _env_mintpy(),
        "geocode.py",
        str(input_h5),
        "--lat-file",
        str(lat),
        "--lon-file",
        str(lon),
        "-b",
        str(bbox.min_lat),
        str(bbox.max_lat),
        str(bbox.min_lon),
        str(bbox.max_lon),
    ]
    if lat_step is not None and lon_step is not None:
        cmd += ["--lalo", str(lat_step), str(lon_step)]
    if dry_run:
        typer.echo(f"(dry-run) would geocode velocity.h5 to {out_h5}")
        return out_h5
    _run(cmd, cwd=root)
    return out_h5


def _read_geo_steps(h5_path: Path) -> tuple[float | None, float | None]:
    try:
        import h5py
    except Exception:
        return (None, None)
    if not h5_path.exists():
        return (None, None)
    with h5py.File(h5_path, "r") as f:
        x_step = f.attrs.get("X_STEP")
        y_step = f.attrs.get("Y_STEP")
    try:
        return (float(y_step), float(x_step))
    except Exception:
        return (None, None)


def _run_vertical_analysis(
    *,
    aoi: str,
    label: str,
    bbox: BBoxLonLat,
    asc_isce: Path,
    desc_isce: Path,
    asc_mintpy: Path,
    desc_mintpy: Path,
    out_dir: Path,
    dry_run: bool,
) -> None:
    root = _repo_root()
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    # Geocode ASC velocity first to obtain step.
    asc_geo = _geocode_velocity(
        mintpy_dir=asc_mintpy,
        isce_run_dir=asc_isce,
        bbox=bbox,
        lat_step=None,
        lon_step=None,
        dry_run=dry_run,
    )
    lat_step, lon_step = _read_geo_steps(asc_geo)
    desc_geo = _geocode_velocity(
        mintpy_dir=desc_mintpy,
        isce_run_dir=desc_isce,
        bbox=bbox,
        lat_step=lat_step,
        lon_step=lon_step,
        dry_run=dry_run,
    )

    hz_out = out_dir / f"{aoi}_{label}_horizontal_velocity.h5"
    up_out = out_dir / f"{aoi}_{label}_vertical_velocity.h5"

    cmd = [
        _conda_exe(),
        "run",
        "-n",
        _env_mintpy(),
        "asc_desc2horz_vert.py",
        str(asc_geo),
        str(desc_geo),
        "-o",
        str(hz_out),
        str(up_out),
    ]

    if dry_run:
        typer.echo("(dry-run) would compute horizontal/vertical from ASC/DESC")
        typer.echo(f"ASC:  {asc_geo}")
        typer.echo(f"DESC: {desc_geo}")
        typer.echo(f"OUT:  {up_out} (vertical), {hz_out} (horizontal)")
        return

    _run(cmd, cwd=root)


def _read_text_if_exists(p: Path) -> str:
    try:
        return p.read_text(errors="replace")
    except Exception:
        return ""


def _netrc_has_machine(netrc_text: str, machine: str) -> bool:
    # Minimal check: netrc is free-form; we only validate presence of the machine token.
    return re.search(rf"^\s*machine\s+{re.escape(machine)}\b", netrc_text, flags=re.MULTILINE) is not None


def _netrc_permissions_ok(netrc_path: Path) -> bool:
    """Return True if ~/.netrc permissions are owner-only.

    Many tools (including ISCE2's fetchOrbit.py) refuse to read ~/.netrc if it is
    group/world readable/writable.
    """

    try:
        mode = netrc_path.stat().st_mode
    except Exception:
        return False
    return (stat.S_IMODE(mode) & 0o077) == 0


def _scan_logs_for_errors(paths: list[Path], *, max_files: int = 200) -> list[dict[str, str]]:
    """Return a small list of suspicious lines from recent log-ish files."""

    patterns = re.compile(
        r"(Traceback|\bERROR\b|Exception|\bFATAL\b|No such file|Permission denied|"
        r"HDF5|locking|snaphu|Segmentation fault|SIGSEGV|Killed|Out of memory|OOM|"
        r"CUDA|nvcc|cuFFT|cuBLAS|cupy|cudart|illegal memory access|NaN)",
        flags=re.IGNORECASE,
    )

    candidates: list[Path] = []
    for p in paths:
        if not p.exists():
            continue
        if p.is_file():
            candidates.append(p)
        else:
            candidates += list(p.rglob("*.log"))
            candidates += list(p.rglob("*.err"))
            candidates += list(p.rglob("*.out"))
            candidates += list(p.rglob("*.txt"))

    # Prefer newest files.
    candidates = sorted({c for c in candidates if c.is_file()}, key=lambda x: x.stat().st_mtime, reverse=True)
    candidates = candidates[:max_files]

    hits: list[dict[str, str]] = []
    for f in candidates:
        try:
            lines = f.read_text(errors="replace").splitlines()[-400:]
        except Exception:
            continue
        for line in lines:
            if patterns.search(line):
                hits.append({"file": str(f), "line": line.strip()[:500]})
                if len(hits) >= 50:
                    return hits
    return hits


def _conda_exe() -> str:
    """Return the conda executable to use.

    Override with INSARCOL_CONDA_EXE; otherwise relies on PATH.
    """

    # Explicit override.
    exe = os.environ.get("INSARCOL_CONDA_EXE")
    if exe:
        if Path(exe).exists():
            return exe
        raise RuntimeError(f"INSARCOL_CONDA_EXE points to a missing path: {exe}")

    # If running inside an activated conda env, this is commonly set.
    exe = os.environ.get("CONDA_EXE")
    if exe and Path(exe).exists():
        return exe

    # PATH lookup.
    for candidate in ("conda", "mamba"):
        resolved = shutil.which(candidate)
        if resolved:
            return resolved

    # Portable/embedded fallback: conda is often next to the active Python.
    py = Path(sys.executable).resolve()
    for candidate in ("conda", "mamba"):
        sibling = py.parent / candidate
        if sibling.exists() and os.access(sibling, os.X_OK):
            return str(sibling)

    raise RuntimeError(
        "Could not find conda executable. Tried INSARCOL_CONDA_EXE, CONDA_EXE, PATH (conda/mamba), "
        "and a sibling conda next to the running Python."
    )


def _env_isce2() -> str:
    return os.environ.get("INSARCOL_ENV_ISCE2", "insar-isce2")


def _env_mintpy() -> str:
    # MintPy's ISCE loaders (e.g., prep_isce.py) require ISCE Python modules.
    # In the portable distribution, the ISCE2 env is the most reliable place to run MintPy.
    return os.environ.get("INSARCOL_ENV_MINTPY", os.environ.get("INSARCOL_ENV_ISCE2", "insar-isce2"))


def _ensure_dir(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True)
    return p


def _safe_rm_tree(path: Path) -> None:
    path = path.resolve()
    if str(path) in {"/", str(Path.home())}:
        raise RuntimeError(f"Refusing to delete unsafe path: {path}")
    if not path.exists():
        return
    if path.is_symlink() or path.is_file():
        path.unlink()
        return
    import shutil

    shutil.rmtree(path)


def _parse_bbox_lonlat(values: tuple[float, float, float, float]) -> BBoxLonLat:
    min_lon, min_lat, max_lon, max_lat = values
    if not (min_lon < max_lon and min_lat < max_lat):
        raise typer.BadParameter("Invalid bbox: expected minLon < maxLon and minLat < maxLat")
    return BBoxLonLat(min_lon=min_lon, min_lat=min_lat, max_lon=max_lon, max_lat=max_lat)


def _bbox_to_snwe_int(b: BBoxLonLat, *, pad_deg: int = 0) -> str:
    # ISCE2 dem.py historically expects integer SNWE.
    # We pad outward then floor/ceil to cover the AOI.
    import math

    south = math.floor(b.min_lat) - pad_deg
    north = math.ceil(b.max_lat) + pad_deg
    west = math.floor(b.min_lon) - pad_deg
    east = math.ceil(b.max_lon) + pad_deg
    return f"{south} {north} {west} {east}"


def _tag_from_monthly_subset(
    *,
    monthly: bool,
    monthly_strategy: str,
    monthly_target_day: int,
    subset_count: int,
) -> str:
    tag_parts: list[str] = ["topsStack"]
    if monthly:
        ms = monthly_strategy.lower()
        if ms == "grace":
            tag_parts.append(f"monthly-grace{int(monthly_target_day)}")
        else:
            tag_parts.append(f"monthly-{ms}")
    if subset_count and subset_count > 0:
        tag_parts.append(f"last{subset_count}")
    return "_".join(tag_parts)


def _isce_work_dir(root: Path, *, aoi: str, orbit_u: str, path_number: int, work_base: Path) -> Path:
    return (root / work_base / f"{aoi}_{orbit_u}_path{path_number}").resolve()


def _isce_run_dir(
    root: Path,
    *,
    aoi: str,
    orbit_u: str,
    path_number: int,
    work_base: Path,
    monthly: bool,
    monthly_strategy: str,
    monthly_target_day: int,
    subset_count: int,
) -> Path:
    work_dir = _isce_work_dir(root, aoi=aoi, orbit_u=orbit_u, path_number=path_number, work_base=work_base)
    return work_dir / _tag_from_monthly_subset(
        monthly=monthly,
        monthly_strategy=monthly_strategy,
        monthly_target_day=monthly_target_day,
        subset_count=subset_count,
    )


def _write_geojson_bbox(out_geojson: Path, *, name: str, bbox: BBoxLonLat) -> None:
    feature = {
        "type": "Feature",
        "properties": {"name": name},
        "geometry": {
            "type": "Polygon",
            "coordinates": [
                [
                    [bbox.min_lon, bbox.min_lat],
                    [bbox.max_lon, bbox.min_lat],
                    [bbox.max_lon, bbox.max_lat],
                    [bbox.min_lon, bbox.max_lat],
                    [bbox.min_lon, bbox.min_lat],
                ]
            ],
        },
    }
    fc = {"type": "FeatureCollection", "features": [feature]}
    out_geojson.parent.mkdir(parents=True, exist_ok=True)
    out_geojson.write_text(json.dumps(fc, indent=2) + "\n")


def _extract_dates_from_slc_zipnames(zip_paths: list[Path]) -> list[str]:
    # Expected token in SAFE zip names: _YYYYMMDDT
    out: list[str] = []
    pat = re.compile(r"_(20\d{6})T")
    for p in zip_paths:
        m = pat.search(p.name)
        if not m:
            continue
        out.append(m.group(1))
    out = sorted(set(out))
    return out


def _pick_monthly_dates(dates: list[str], *, strategy: str) -> list[str]:
    # dates are YYYYMMDD strings
    by_month: dict[str, list[str]] = {}
    for d in dates:
        by_month.setdefault(d[:6], []).append(d)
    out: list[str] = []
    for ym in sorted(by_month.keys()):
        ds = sorted(by_month[ym])
        if strategy == "first":
            out.append(ds[0])
        elif strategy == "last":
            out.append(ds[-1])
        elif strategy == "median":
            out.append(ds[(len(ds) - 1) // 2])
        else:
            raise ValueError(strategy)
    return out


def _pick_monthly_dates_with_target_day(
    dates: list[str], *, strategy: str, target_day: int
) -> list[str]:
    """Monthly selector for YYYYMMDD date strings.

    strategy:
      - first|median|last: identical to historical behavior
      - grace: closest to target_day within each month (tie-break: older)
    """

    strategy = strategy.lower()
    if strategy in {"first", "median", "last"}:
        return _pick_monthly_dates(dates, strategy=strategy)

    if strategy != "grace":
        raise ValueError(strategy)
    if target_day < 1 or target_day > 31:
        raise ValueError("target_day must be between 1 and 31")

    by_month: dict[str, list[str]] = {}
    for d in dates:
        by_month.setdefault(d[:6], []).append(d)

    out: list[str] = []
    for ym in sorted(by_month.keys()):
        ds = sorted(by_month[ym])
        y = int(ym[:4])
        m = int(ym[4:6])
        # Clamp target_day to last day of month.
        if m == 12:
            next_month = date(y + 1, 1, 1)
        else:
            next_month = date(y, m + 1, 1)
        last_day = (next_month - timedelta(days=1)).day
        td = min(max(1, int(target_day)), last_day)
        target = date(y, m, td)

        def score(d: str) -> tuple[int, str]:
            dd = datetime.strptime(d, "%Y%m%d").date()
            return (abs((dd - target).days), d)

        out.append(sorted(ds, key=score)[0])
    return out


def _month_range(start_ym: str, end_ym: str) -> list[str]:
    """Return inclusive list of YYYY-MM months."""

    if not re.match(r"^\d{4}-\d{2}$", start_ym):
        raise ValueError(f"Invalid start_ym: {start_ym}")
    if not re.match(r"^\d{4}-\d{2}$", end_ym):
        raise ValueError(f"Invalid end_ym: {end_ym}")
    sy, sm = map(int, start_ym.split("-"))
    ey, em = map(int, end_ym.split("-"))
    if (sy, sm) > (ey, em):
        raise ValueError("start_ym must be <= end_ym")
    out: list[str] = []
    y, m = sy, sm
    while (y, m) <= (ey, em):
        out.append(f"{y:04d}-{m:02d}")
        if m == 12:
            y += 1
            m = 1
        else:
            m += 1
    return out


def _coverage_report_monthly(dates: list[str], *, start_ym: str, end_ym: str) -> dict[str, object]:
    """Compute per-month counts and missing months for a list of YYYYMMDD dates."""

    months = _month_range(start_ym, end_ym)
    counts: dict[str, int] = {m: 0 for m in months}
    for d in dates:
        ym = f"{d[:4]}-{d[4:6]}"
        if ym in counts:
            counts[ym] += 1
    missing = [m for m in months if counts[m] == 0]
    present = len(months) - len(missing)
    return {
        "coverage_start_ym": start_ym,
        "coverage_end_ym": end_ym,
        "months_total": len(months),
        "months_present": present,
        "months_missing": missing,
        "counts_by_month": counts,
    }


def _build_asf_estimate_cmd(
    *,
    bbox: tuple[float, float, float, float],
    start: str,
    end: str,
    orbit: str,
    path_number: int | None,
    out_json: Path,
    monthly: bool,
    monthly_strategy: str,
    monthly_target_day: int,
) -> list[str]:
    root = _repo_root()
    script = root / "scripts/asf_download_slc.py"
    cmd = [
        _conda_exe(),
        "run",
        "-n",
        _env_mintpy(),
        "python",
        str(script),
        "--bbox",
        str(bbox[0]),
        str(bbox[1]),
        str(bbox[2]),
        str(bbox[3]),
        "--start",
        start,
        "--end",
        end,
        "--orbit",
        orbit,
        "--estimate-only",
        "--out-json",
        str(out_json),
    ]
    if path_number is not None:
        cmd += ["--path-number", str(int(path_number))]
    if monthly:
        ms = monthly_strategy.lower()
        cmd += ["--monthly", "--monthly-strategy", ms]
        if ms == "grace":
            cmd += ["--monthly-target-day", str(int(monthly_target_day))]
    return cmd


@app.command("preflight")
def preflight(
    aoi: str = typer.Option("test", help="AOI name (used for reporting)"),
    bbox: tuple[float, float, float, float] = typer.Option(
        ..., "--bbox", help="minLon minLat maxLon maxLat"
    ),
    start: str = typer.Option(..., help="Start date YYYY-MM-DD"),
    end: str = typer.Option(..., help="End date YYYY-MM-DD"),
    orbit: str = typer.Option(..., help="ASC, DESC, or BOTH"),
    path_number: int | None = typer.Option(None, help="Sentinel-1 track (ASF pathNumber)"),
    path_number_asc: int | None = typer.Option(None, help="ASC track number (used with --orbit BOTH)"),
    path_number_desc: int | None = typer.Option(None, help="DESC track number (used with --orbit BOTH)"),
    dem: Path = typer.Option(..., help="DEM input (GDAL-readable raster or ISCE-ready .dem.wgs84)"),
    gpu: bool = typer.Option(
        False,
        help=(
            "Request GPU acceleration where available (WSL2/NVIDIA). "
            "If GPU is unavailable or ISCE2 GPU modules are missing, preflight warns and workflow falls back to CPU."
        ),
    ),
    monthly: bool = typer.Option(False, help="Use 1 acquisition per month"),
    monthly_strategy: str = typer.Option("median", help="first|median|last|grace"),
    monthly_target_day: int = typer.Option(15, help="Target day-of-month for --monthly-strategy grace"),
    check_creds: bool = typer.Option(True, help="Check ~/.netrc for Earthdata and (optional) Dataspace"),
    check_envs: bool = typer.Option(True, help="Check conda envs are runnable"),
    check_asf: bool = typer.Option(True, help="Run ASF estimate-only query and report monthly coverage"),
    check_local_zips: bool = typer.Option(True, help="Check local ZIP inventory under --download-out"),
    download_out: Path = typer.Option(Path("data/sentinel1_slc"), help="Folder for downloaded SLC zips"),
    isce_work_base: Path = typer.Option(Path("work/isce2"), help="Base folder for ISCE work"),
    report: Path = typer.Option(
        None,
        help="Write a JSON report (default: work/preflight/preflight_<stamp>.json)",
    ),
    strict: bool = typer.Option(True, help="Fail on missing critical prerequisites"),
):
    """Preflight checks for repeatability + coverage before running ISCE/MintPy."""

    root = _repo_root()
    orbit_u = _normalize_orbit(orbit, allow_both=True)
    if orbit_u == "BOTH":
        if path_number_asc is None or path_number_desc is None:
            _fail("--orbit BOTH requires --path-number-asc and --path-number-desc")
        base_report = Path(report).expanduser().resolve() if report is not None else None
        for o in ("ASC", "DESC"):
            o_report = _append_suffix(base_report, f"_{o}") if base_report else None
            typer.echo(f"\n=== Preflight {o} ===")
            preflight(
                aoi=aoi,
                bbox=bbox,
                start=start,
                end=end,
                orbit=o,
                path_number=path_number_asc if o == "ASC" else path_number_desc,
                dem=dem,
                gpu=gpu,
                monthly=monthly,
                monthly_strategy=monthly_strategy,
                monthly_target_day=monthly_target_day,
                check_creds=check_creds,
                check_envs=check_envs,
                check_asf=check_asf,
                check_local_zips=check_local_zips,
                download_out=download_out,
                isce_work_base=isce_work_base,
                report=o_report,
                strict=strict,
            )
        return
    _ = _parse_bbox_lonlat(bbox)
    ms = monthly_strategy.lower()
    if monthly and ms not in {"first", "median", "last", "grace"}:
        _fail("--monthly-strategy must be first|median|last|grace")

    report_path = (
        (root / "work" / "preflight" / f"preflight_{_now_stamp()}.json")
        if report is None
        else Path(report).expanduser().resolve()
    )
    _ensure_dir(report_path.parent)

    if path_number is None:
        _fail("--path-number is required for ASC or DESC")

    results: dict[str, object] = {
        "timestamp_utc": _now_stamp(),
        "aoi": aoi,
        "bbox": list(bbox),
        "start": start,
        "end": end,
        "orbit": orbit_u,
        "path_number": int(path_number),
        "gpu_requested": bool(gpu),
        "monthly": bool(monthly),
        "monthly_strategy": ms,
        "monthly_target_day": int(monthly_target_day),
    }

    # GPU checks (best-effort)
    if gpu:
        gpu_available = False
        nvidia_smi_ok = False
        isce_gpu_ok = False
        try:
            subprocess.run(["nvidia-smi"], check=True, capture_output=True, text=True)
            nvidia_smi_ok = True
        except Exception:
            nvidia_smi_ok = False

        # Only meaningful if ISCE2 env is runnable.
        try:
            conda = _conda_exe()
            subprocess.run(
                [
                    conda,
                    "run",
                    "-n",
                    _env_isce2(),
                    "python",
                    "-c",
                    "from zerodop.GPUgeo2rdr import createGeo2rdr; print('ok')",
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            isce_gpu_ok = True
        except Exception:
            isce_gpu_ok = False

        gpu_available = bool(nvidia_smi_ok and isce_gpu_ok)
        results["nvidia_smi_ok"] = bool(nvidia_smi_ok)
        results["isce2_gpugeo2rdr_import_ok"] = bool(isce_gpu_ok)
        results["gpu_available"] = bool(gpu_available)

        if gpu_available:
            _ok("GPU looks available (nvidia-smi OK + ISCE2 GPUgeo2rdr import OK)")
        else:
            _warn(
                "GPU requested but not available (or ISCE2 GPU modules missing). "
                "Will fall back to CPU."
            )

    # DEM check
    dem_in = Path(dem).expanduser().resolve()
    if not dem_in.exists():
        msg = f"DEM not found: {dem_in}"
        results["dem_ok"] = False
        results["dem"] = str(dem_in)
        if strict:
            _fail(msg)
        _warn(msg)
    else:
        _ok(f"DEM exists: {dem_in}")
        results["dem_ok"] = True
        results["dem"] = str(dem_in)

    # Credentials check
    if check_creds:
        netrc = Path.home() / ".netrc"
        netrc_text = _read_text_if_exists(netrc)
        earthdata_ok = bool(netrc.exists()) and _netrc_has_machine(netrc_text, "urs.earthdata.nasa.gov")
        dataspace_ok = bool(netrc.exists()) and (
            _netrc_has_machine(netrc_text, "dataspace.copernicus.eu")
            or _netrc_has_machine(netrc_text, "cds.dataspace.copernicus.eu")
        )
        results["netrc_path"] = str(netrc)
        results["netrc_permissions_ok"] = bool(netrc.exists() and _netrc_permissions_ok(netrc))
        results["earthdata_netrc_ok"] = earthdata_ok
        results["dataspace_netrc_present"] = dataspace_ok

        if netrc.exists() and not results["netrc_permissions_ok"]:
            msg = (
                "~/.netrc permissions are too permissive. Fix with: chmod 600 ~/.netrc "
                "(required by ISCE2 fetchOrbit.py)"
            )
            if strict:
                _fail(msg)
            _warn(msg)
        if earthdata_ok:
            _ok("~/.netrc contains urs.earthdata.nasa.gov")
        else:
            msg = "Missing Earthdata creds: add 'machine urs.earthdata.nasa.gov ...' to ~/.netrc"
            if strict:
                _fail(msg)
            _warn(msg)
        if not dataspace_ok:
            _warn("Copernicus/Dataspace entry not found in ~/.netrc (orbits may still work if cached)")

    # Conda env checks
    if check_envs:
        conda = _conda_exe()
        results["conda_exe"] = conda

        def check_env(env_name: str, cmd: list[str]) -> bool:
            try:
                subprocess.run([conda, "run", "-n", env_name, *cmd], check=True, capture_output=True, text=True)
                return True
            except Exception:
                return False

        mintpy_ok = check_env(_env_mintpy(), ["python", "-c", "import asf_search; import mintpy; print('ok')"])
        mintpy_cli_ok = check_env(_env_mintpy(), ["smallbaselineApp.py", "-h"])
        mintpy_netcdf_ok = check_env(_env_mintpy(), ["python", "-c", "import netCDF4, h5py; print('ok')"])
        isce_ok = check_env(_env_isce2(), ["python", "-c", "import isce, iscesys; print('ok')"])
        results["env_mintpy_ok"] = mintpy_ok
        results["env_mintpy_smallbaseline_ok"] = mintpy_cli_ok
        results["env_mintpy_netcdf_ok"] = mintpy_netcdf_ok
        results["env_isce2_ok"] = isce_ok
        if mintpy_ok:
            _ok(f"Conda env OK: {_env_mintpy()}")
        else:
            msg = f"Conda env not runnable or missing deps: {_env_mintpy()}"
            if strict:
                _fail(msg)
            _warn(msg)
        if mintpy_cli_ok and mintpy_netcdf_ok:
            _ok(f"Conda env OK: {_env_mintpy()} (smallbaselineApp + netCDF4)")
        else:
            msg = f"Conda env not runnable or missing deps: {_env_mintpy()} (smallbaselineApp/netCDF4)"
            if strict:
                _fail(msg)
            _warn(msg)
        if isce_ok:
            _ok(f"Conda env OK: {_env_isce2()} (isce2 import)")
        else:
            msg = f"Conda env not runnable or missing deps: {_env_isce2()} (isce2 import)"
            if strict:
                _fail(msg)
            _warn(msg)

    # ASF estimate-only coverage
    if check_asf:
        asf_json = report_path.parent / f"asf_estimate_{_now_stamp()}.json"
        cmd = _build_asf_estimate_cmd(
            bbox=bbox,
            start=start,
            end=end,
            orbit=orbit_u,
            path_number=path_number,
            out_json=asf_json,
            monthly=monthly,
            monthly_strategy=ms,
            monthly_target_day=monthly_target_day,
        )
        typer.echo("Running ASF estimate-only query (no download)...")
        try:
            _run(cmd, cwd=root)
            if asf_json.exists():
                asf_report = json.loads(asf_json.read_text())
                results["asf"] = asf_report
                cov = (asf_report or {}).get("coverage") or {}
                _ok(
                    f"ASF coverage months: {cov.get('months_present')}/{cov.get('months_total')} present"
                )
                if cov.get("months_missing"):
                    _warn(f"ASF missing months: {len(cov.get('months_missing'))}")
        except Exception as e:
            msg = f"ASF estimate failed: {e}"
            results["asf_ok"] = False
            if strict:
                _fail(msg)
            _warn(msg)

    # Local ZIP inventory check (helps explain '297 downloaded but 41 used')
    if check_local_zips:
        stack_dir = (root / download_out).resolve() if not download_out.is_absolute() else download_out.resolve()
        results["stack_dir"] = str(stack_dir)
        if not stack_dir.exists():
            _warn(f"stack_dir not found (OK if you haven't downloaded yet): {stack_dir}")
        else:
            zips = sorted(stack_dir.glob("*.zip"))
            parts = sorted(stack_dir.glob("*.part"))
            results["zip_count"] = len(zips)
            results["part_count"] = len(parts)
            if parts:
                _warn(f"Found partial downloads (*.part): {len(parts)}")
            if not zips:
                _warn("No *.zip found under stack_dir")
            else:
                all_dates = _extract_dates_from_slc_zipnames(zips)
                results["zip_dates_total"] = len(all_dates)
                results["zip_date_first"] = all_dates[0] if all_dates else None
                results["zip_date_last"] = all_dates[-1] if all_dates else None
                typer.echo(f"Local ZIP dates parsed: {len(all_dates)}")
                # If monthly is enabled, predict number of epochs used by ISCE/MintPy.
                if monthly and all_dates:
                    sel = _pick_monthly_dates_with_target_day(all_dates, strategy=ms, target_day=int(monthly_target_day))
                    results["zip_dates_selected"] = sel
                    typer.echo(f"Monthly-selected dates (predicted): {len(sel)}")
                    cov = _coverage_report_monthly(sel, start_ym=start[:7], end_ym=end[:7])
                    results["zip_selected_coverage"] = cov
                    if cov.get("months_missing"):
                        _warn(f"Local selected missing months: {len(cov.get('months_missing'))}")

    # Scan existing logs for recurring errors (useful when re-running after a failure)
    isce_run_dir = _isce_run_dir(
        root,
        aoi=aoi,
        orbit_u=orbit_u,
        path_number=path_number,
        work_base=isce_work_base,
        monthly=monthly,
        monthly_strategy=monthly_strategy,
        monthly_target_day=monthly_target_day,
        subset_count=0,
    )
    log_hits = _scan_logs_for_errors([isce_run_dir, root / "work" / "mintpy"], max_files=200)
    results["log_hits"] = log_hits
    if log_hits:
        _warn(f"Found {len(log_hits)} suspicious log lines (see report)")

    report_path.write_text(json.dumps(results, indent=2) + "\n")
    typer.echo(f"Wrote preflight report: {report_path}")



def _discover_geom_reference_dir(isce_run_dir: Path) -> Path:
    """Return the directory containing ISCE geometry rasters.

    Different ISCE2/topsStack outputs place geometry in different locations.
    Prefer merged.local_* if present, otherwise fall back to merged/geom_reference.
    """

    merged_local_candidates = sorted(isce_run_dir.glob("merged.local_*/geom_reference/lat.rdr"))
    if merged_local_candidates:
        return merged_local_candidates[-1].parent

    merged_geom = isce_run_dir / "merged" / "geom_reference" / "lat.rdr"
    if merged_geom.exists():
        return merged_geom.parent

    direct_geom = isce_run_dir / "geom_reference" / "lat.rdr"
    if direct_geom.exists():
        return direct_geom.parent

    raise typer.BadParameter(
        "Could not find lat.rdr under any supported geometry locations. "
        f"Tried: {isce_run_dir}/merged.local_*/geom_reference, {isce_run_dir}/merged/geom_reference, {isce_run_dir}/geom_reference"
    )


def _discover_geom_lookup_files(isce_run_dir: Path) -> tuple[Path, Path]:
    geom = _discover_geom_reference_dir(isce_run_dir)
    lat = geom / "lat.rdr"
    lon = geom / "lon.rdr"
    if not lon.exists():
        raise typer.BadParameter(f"Missing lon.rdr next to {lat}")
    return lat, lon


def _discover_geom_files_for_mintpy_cfg(isce_run_dir: Path) -> dict[str, Path]:
    # Minimal set used by your MintPy cfg template
    geom = _discover_geom_reference_dir(isce_run_dir)
    required = {
        "demFile": geom / "hgt.rdr",
        "lookupYFile": geom / "lat.rdr",
        "lookupXFile": geom / "lon.rdr",
        "incAngleFile": geom / "incLocal.rdr",
    }
    missing = [str(p) for p in required.values() if not p.exists()]
    if missing:
        raise typer.BadParameter(f"Missing geometry rasters: {missing}")
    return required


def _write_mintpy_cfg_from_template(
    template_cfg: Path,
    out_cfg: Path,
    *,
    isce_run_dir: Path,
    num_workers: int,
    reference_date: str | None,
    reference_lalo: tuple[float, float] | None,
    reference_yx: tuple[int, int] | None,
) -> None:
    txt = template_cfg.read_text()

    def set_or_append(key: str, value: str) -> None:
        nonlocal txt
        pattern = rf"^(\s*{re.escape(key)}\s*=\s*).*$"
        if re.search(pattern, txt, flags=re.MULTILINE):
            txt = re.sub(pattern, rf"\g<1>{value}", txt, flags=re.MULTILINE)
        else:
            if not txt.endswith("\n"):
                txt += "\n"
            txt += f"{key} = {value}\n"

    # Replace dataDir + all hardcoded ISCE paths with the new run directory.
    def sub_line(key: str, value: str) -> None:
        set_or_append(key, value)

    sub_line("mintpy.load.dataDir", str(isce_run_dir))
    sub_line("mintpy.load.metaFile", str(isce_run_dir / "reference/IW*.xml"))
    sub_line("mintpy.load.baselineDir", str(isce_run_dir / "baselines"))
    sub_line("mintpy.load.unwFile", str(isce_run_dir / "merged/interferograms/*/filt_fine.unw"))
    sub_line("mintpy.load.corFile", str(isce_run_dir / "merged/interferograms/*/filt_fine.cor"))
    sub_line(
        "mintpy.load.connCompFile", str(isce_run_dir / "merged/interferograms/*/filt_fine.unw.conncomp")
    )

    geom = _discover_geom_files_for_mintpy_cfg(isce_run_dir)
    sub_line("mintpy.load.demFile", str(geom["demFile"]))
    sub_line("mintpy.load.lookupYFile", str(geom["lookupYFile"]))
    sub_line("mintpy.load.lookupXFile", str(geom["lookupXFile"]))
    sub_line("mintpy.load.incAngleFile", str(geom["incAngleFile"]))

    sub_line("mintpy.compute.numWorker", str(int(num_workers)))

    if reference_date:
        # Ensure temporal reference is explicit (avoids ambiguous "relative to REF_DATE" outputs).
        sub_line("mintpy.reference.date", str(reference_date))

    # Spatial reference is optional. If not provided, MintPy will choose its default reference pixel.
    if reference_lalo is not None and reference_yx is not None:
        raise typer.BadParameter("Choose only one spatial reference: --ref-lalo OR --ref-yx")
    if reference_lalo is not None:
        lon, lat = reference_lalo
        sub_line("mintpy.reference.lalo", f"{float(lon)} {float(lat)}")
    if reference_yx is not None:
        y, x = reference_yx
        sub_line("mintpy.reference.yx", f"{int(y)} {int(x)}")

    out_cfg.parent.mkdir(parents=True, exist_ok=True)
    out_cfg.write_text(txt)


@app.command("aoi-create")
def aoi_create(
    name: str = typer.Option(..., help="AOI name (used for folders and outputs)"),
    bbox: tuple[float, float, float, float] = typer.Option(
        ..., "--bbox", help="minLon minLat maxLon maxLat"
    ),
    out: Path = typer.Option(Path("data/aoi"), help="Output folder for AOI files"),
):
    """Create an AOI GeoJSON and bbox helper file."""

    root = _repo_root()
    b = _parse_bbox_lonlat(bbox)
    out_dir = (root / out).resolve()
    _ensure_dir(out_dir)

    geojson_path = out_dir / f"{name}.geojson"
    lonlat_path = out_dir / f"{name}.bbox.lonlat"

    _write_geojson_bbox(geojson_path, name=name, bbox=b)
    lonlat_path.write_text(f"{b.min_lon} {b.min_lat} {b.max_lon} {b.max_lat}\n")

    typer.echo(f"Wrote: {geojson_path}")
    typer.echo(f"Wrote: {lonlat_path}")


@app.command("isce-prepare")
def isce_prepare(
    aoi: str = typer.Option(..., help="AOI name (used for work folder names)"),
    orbit: str = typer.Option(..., help="ASC, DESC, or BOTH"),
    path_number: int | None = typer.Option(None, help="Sentinel-1 relative orbit / track (ASF pathNumber)"),
    path_number_asc: int | None = typer.Option(None, help="ASC track number (used with --orbit BOTH)"),
    path_number_desc: int | None = typer.Option(None, help="DESC track number (used with --orbit BOTH)"),
    stack_dir: Path = typer.Option(..., help="Folder containing downloaded Sentinel-1 SLC *.zip"),
    dem: Path = typer.Option(..., help="DEM input (ISCE-ready .dem.wgs84 OR GDAL-readable raster)"),
    bbox: tuple[float, float, float, float] = typer.Option(
        ..., "--bbox", help="minLon minLat maxLon maxLat (used to derive integer SNWE for ISCE2)"
    ),
    subset_count: int = typer.Option(0, help="Optional: use last N acquisitions (0 = all)"),
    monthly: bool = typer.Option(False, help="Use one acquisition per month"),
    monthly_strategy: str = typer.Option("median", help="first|median|last|grace"),
    monthly_target_day: int = typer.Option(15, help="Target day-of-month for --monthly-strategy grace (default: 15)"),
    gpu: bool = typer.Option(
        False,
        help=(
            "Request GPU acceleration (stackSentinel.py --useGPU) where supported by ISCE2. "
            "If unavailable, ISCE2 should fall back to CPU."
        ),
    ),
    coverage_start_ym: str = typer.Option("2014-01", help="Coverage check start month (YYYY-MM)"),
    coverage_end_ym: str = typer.Option("2025-12", help="Coverage check end month (YYYY-MM)"),
    dem_pad_deg: int = typer.Option(0, help="Pad integer SNWE bbox outward by this many degrees"),
    work_base: Path = typer.Option(Path("work/isce2"), help="Base folder under repo/work"),
    execute: bool = typer.Option(False, help="Execute stackSentinel.py to generate run_files"),
    dry_run: bool = typer.Option(False, help="Print actions but do not run commands"),
):
    """Prepare an ISCE2 topsStack run directory and (optionally) generate run_files."""

    def _is_typer_optioninfo(v: object) -> bool:
        t = type(v)
        return t.__name__ == "OptionInfo" and t.__module__.startswith("typer")

    # This function is both a Typer command and used internally.
    # When called as a normal Python function, Typer's defaults are OptionInfo objects.
    if _is_typer_optioninfo(path_number_asc):
        path_number_asc = None
    if _is_typer_optioninfo(path_number_desc):
        path_number_desc = None

    root = _repo_root()
    orbit_u = _normalize_orbit(orbit, allow_both=True)
    if orbit_u == "BOTH":
        if path_number_asc is None or path_number_desc is None:
            raise typer.BadParameter("--orbit BOTH requires --path-number-asc and --path-number-desc")
        for o in ("ASC", "DESC"):
            typer.echo(f"\n=== ISCE prepare {o} ===")
            isce_prepare(
                aoi=aoi,
                orbit=o,
                path_number=path_number_asc if o == "ASC" else path_number_desc,
                stack_dir=stack_dir,
                dem=dem,
                bbox=bbox,
                subset_count=subset_count,
                monthly=monthly,
                monthly_strategy=monthly_strategy,
                monthly_target_day=monthly_target_day,
                gpu=gpu,
                coverage_start_ym=coverage_start_ym,
                coverage_end_ym=coverage_end_ym,
                dem_pad_deg=dem_pad_deg,
                work_base=work_base,
                execute=execute,
                dry_run=dry_run,
            )
        return

    if path_number is None:
        raise typer.BadParameter("--path-number is required for ASC or DESC")

    b = _parse_bbox_lonlat(bbox)
    bbox_snwe = _bbox_to_snwe_int(b, pad_deg=int(dem_pad_deg))

    work_dir = _isce_work_dir(root, aoi=aoi, orbit_u=orbit_u, path_number=path_number, work_base=work_base)
    run_dir = _isce_run_dir(
        root,
        aoi=aoi,
        orbit_u=orbit_u,
        path_number=path_number,
        work_base=work_base,
        monthly=monthly,
        monthly_strategy=monthly_strategy,
        monthly_target_day=monthly_target_day,
        subset_count=subset_count,
    )
    _ensure_dir(work_dir)
    _ensure_dir(run_dir)

    # Inventory zips + choose dates
    zips = sorted(Path(stack_dir).expanduser().resolve().glob("*.zip"))
    if not zips:
        if dry_run:
            typer.echo(f"(dry-run) No *.zip found under: {stack_dir} (skipping date inference)")
            zips = []
        else:
            raise typer.BadParameter(f"No *.zip found under: {stack_dir}")

    all_dates = _extract_dates_from_slc_zipnames(zips) if zips else []
    if not all_dates and not dry_run:
        raise typer.BadParameter("Could not parse any YYYYMMDD dates from zip filenames")

    dates = all_dates
    if monthly:
        ms = monthly_strategy.lower()
        if ms not in {"first", "median", "last", "grace"}:
            raise typer.BadParameter("--monthly-strategy must be first|median|last|grace")
        dates = _pick_monthly_dates_with_target_day(dates, strategy=ms, target_day=int(monthly_target_day))

    if subset_count and subset_count > 0:
        dates = dates[-subset_count:]

    typer.echo(f"Work dir: {work_dir}")
    typer.echo(f"Run dir:  {run_dir}")
    typer.echo(f"BBOX SNWE (int): {bbox_snwe}")

    if dates:
        dates = sorted(dates)
        # Always use oldest possible reference date.
        refdate = dates[0]
        dates_csv = ",".join(dates)
        typer.echo(f"Acquisitions: {len(dates)} (ref={refdate}, first={dates[0]}, last={dates[-1]})")

        cov = _coverage_report_monthly(dates, start_ym=coverage_start_ym, end_ym=coverage_end_ym)
        missing = cov.get("months_missing", [])
        typer.echo(
            f"Coverage months: {cov['months_present']}/{cov['months_total']} present; missing={len(missing)}"
        )
        meta = {
            "aoi": aoi,
            "orbit": orbit_u,
            "path_number": int(path_number),
            "selected_dates": dates,
            "ref_date": refdate,
            "monthly": bool(monthly),
            "monthly_strategy": monthly_strategy.lower(),
            "monthly_target_day": int(monthly_target_day),
            **cov,
        }
        (run_dir / "insarcol_runmeta.json").write_text(json.dumps(meta, indent=2) + "\n")
    else:
        refdate = ""
        dates_csv = ""
        typer.echo("Acquisitions: unknown (dry-run; SLC zips not inspected)")

    # Run the safe prep script to generate lists/reports
    prep_script = root / "scripts/prepare_isce2_stack.sh"
    cmd_prep = [
        "bash",
        str(prep_script),
        str(Path(stack_dir).resolve()),
        str(work_dir),
        str(subset_count if subset_count and subset_count > 0 else 24),
    ]

    if dry_run:
        typer.echo("(dry-run) would run prepare_isce2_stack.sh")
    else:
        _run(cmd_prep, cwd=root)

    if not execute:
        typer.echo("Skipping stackSentinel.py (pass --execute to generate run_files).")
        typer.echo("Next: run `insarcol isce-prepare --execute ...` once DEM + creds are ready.")
        return

    if dry_run:
        typer.echo("(dry-run) would run stackSentinel.py to generate run_files")
        return

    if not dates:
        raise typer.BadParameter(f"No acquisitions found under: {stack_dir}")

    netrc = Path.home() / ".netrc"
    if netrc.exists() and not _netrc_permissions_ok(netrc):
        raise typer.BadParameter(
            "~/.netrc permissions are too permissive for ISCE2 fetchOrbit.py. "
            "Run: chmod 600 ~/.netrc"
        )

    # Validate ISCE2 contrib path
    stack_sentinel = root / "external/isce2-src/contrib/stack/topsStack/stackSentinel.py"
    if not stack_sentinel.exists():
        raise typer.BadParameter(f"Missing: {stack_sentinel} (clone ISCE2 into external/isce2-src)")

    # Prepare DEM
    dem_in = Path(dem).expanduser().resolve()
    if not dem_in.exists():
        raise typer.BadParameter(f"DEM not found: {dem_in}")

    _ensure_dir(run_dir / "DEM")
    _ensure_dir(run_dir / "Orbits")
    _ensure_dir(run_dir / "Aux")

    # Use prepare_dem_for_isce2.sh if not already ISCE-ready
    dem_wgs84 = dem_in
    if not Path(str(dem_in) + ".xml").exists():
        prepare_dem = root / "scripts/prepare_dem_for_isce2.sh"
        # The helper prints the output dem path on stdout
        typer.echo("Converting DEM into ISCE2-ready .dem.wgs84...")
        res = subprocess.run(
            ["bash", str(prepare_dem), str(dem_in), bbox_snwe, str(run_dir / "DEM")],
            cwd=str(root),
            check=True,
            capture_output=True,
            text=True,
        )
        dem_wgs84 = Path(res.stdout.strip().splitlines()[-1]).expanduser().resolve()
        if not dem_wgs84.exists() or not Path(str(dem_wgs84) + ".xml").exists():
            raise RuntimeError(f"DEM conversion did not produce expected outputs: {dem_wgs84} (+.xml)")

    # Ensure orbits symlink (isce2 expects lowercase)
    if not (run_dir / "orbits").exists():
        os.symlink(run_dir / "Orbits", run_dir / "orbits")

    # Run stackSentinel within the ISCE2 environment and with the standard env script.
    # This avoids hardcoding any conda installation paths.
    conda = _conda_exe()
    env_script = root / "scripts/isce2_topsStack_env.sh"
    py_path = str(root / "external/isce2-src/contrib/stack")

    cmd_str = " ".join(
        shlex.quote(c)
        for c in [
            "python",
            str(stack_sentinel),
            "-s",
            str(Path(stack_dir).resolve()),
            "-o",
            str(run_dir / "Orbits"),
            "-a",
            str(run_dir / "Aux"),
            "-d",
            str(dem_wgs84),
            "-w",
            str(run_dir),
            "-b",
            bbox_snwe,
            "-W",
            "interferogram",
            "-C",
            "NESD",
            "-u",
            "snaphu",
            "-i",
            dates_csv,
            "-m",
            refdate,
            *( ["--useGPU"] if gpu else [] ),
        ]
    )

    bash_cmd = (
        f"set -euo pipefail; "
        f"source {shlex.quote(str(env_script))}; "
        f"export PYTHONPATH={shlex.quote(py_path)}:${{PYTHONPATH:-}}; "
        f"cd {shlex.quote(str(run_dir))}; "
        f"{cmd_str}"
    )

    _run([conda, "run", "-n", _env_isce2(), "bash", "-lc", bash_cmd], cwd=root)
    typer.echo("OK: run_files generated under run_dir/run_files")


@app.command("run")
def run_pipeline(
    aoi: str = typer.Option(..., help="AOI name (used for folder naming)"),
    bbox: tuple[float, float, float, float] = typer.Option(
        ..., "--bbox", help="minLon minLat maxLon maxLat"
    ),
    start: str = typer.Option(..., help="Start date YYYY-MM-DD"),
    end: str = typer.Option(..., help="End date YYYY-MM-DD"),
    orbit: str = typer.Option(..., help="ASC, DESC, or BOTH"),
    path_number: int | None = typer.Option(None, help="Sentinel-1 track (ASF pathNumber)"),
    path_number_asc: int | None = typer.Option(None, help="ASC track number (used with --orbit BOTH)"),
    path_number_desc: int | None = typer.Option(None, help="DESC track number (used with --orbit BOTH)"),
    dem: Path = typer.Option(..., help="DEM input (ISCE-ready .dem.wgs84 OR GDAL-readable raster)"),
    gpu: bool = typer.Option(
        False,
        help=(
            "Enable GPU acceleration where available (WSL2/NVIDIA). "
            "Currently used for ISCE2 geo2rdr via stackSentinel.py --useGPU; falls back to CPU if unavailable."
        ),
    ),
    monthly: bool = typer.Option(False, help="Download/use 1 acquisition per month"),
    monthly_strategy: str = typer.Option("median", help="first|median|last|grace"),
    monthly_target_day: int = typer.Option(15, help="Target day-of-month for --monthly-strategy grace (default: 15)"),
    subset_count: int = typer.Option(0, help="Optional: keep last N acquisitions (0 = all)") ,
    download_out: Path = typer.Option(
        Path("data/sentinel1_slc"), help="Download destination folder"
    ),
    download_tmp: Path = typer.Option(None, help="Optional temp dir for downloads (local disk recommended)"),
    download_processes: int = typer.Option(4, help="Parallel download threads"),
    isce_work_base: Path = typer.Option(Path("work/isce2"), help="Base folder for ISCE work"),
    mintpy_work_base: Path = typer.Option(Path("work/mintpy"), help="Base folder for MintPy work"),
    mintpy_workers: int = typer.Option(4, help="MintPy worker count"),
    geocode_workers: int = typer.Option(4, help="geocode.py worker count"),
    isce_start: int = typer.Option(1, help="ISCE run_files start step (1..16)"),
    isce_end: int = typer.Option(16, help="ISCE run_files end step (1..16)"),
    skip_download: bool = typer.Option(False, help="Skip ASF download step"),
    skip_isce_run: bool = typer.Option(False, help="Skip ISCE run_files execution"),
    skip_mintpy: bool = typer.Option(False, help="Skip MintPy smallbaselineApp"),
    skip_export: bool = typer.Option(False, help="Skip NetCDF export"),
    clip_to_bbox: bool = typer.Option(
        False,
        help=(
            "Clip final NetCDF to the AOI bbox used in this CLI call (reduces storage). "
            "Uses minLon minLat maxLon maxLat."
        ),
    ),
    clean_isce: bool = typer.Option(False, help="Run ISCE cleanup after export (requires --yes-clean)"),
    yes_clean: bool = typer.Option(False, "--yes-clean", help="Confirm destructive cleanup"),
    do_preflight: bool = typer.Option(True, "--preflight/--no-preflight", help="Run preflight checks before processing"),
    preflight_strict: bool = typer.Option(True, help="Fail fast if critical prerequisites are missing"),
    step_by_step: bool = typer.Option(
        False,
        help=(
            "Pause after each ISCE run_XX stage with a beginner-friendly summary and confirmation prompt."
        ),
    ),
    vertical_analysis: bool = typer.Option(
        True,
        help=(
            "When --orbit BOTH, run a combined ASC/DESC analysis to estimate vertical motion."
        ),
    ),
    analysis_out: Path = typer.Option(
        Path("work/analysis"),
        help="Output folder for combined ASC/DESC vertical analysis (run 17).",
    ),
    dry_run: bool = typer.Option(False, help="Print actions but do not run commands"),
):
    """End-to-end pipeline: download → ISCE prepare/run → MintPy → NetCDF → (optional) cleanup."""

    root = _repo_root()
    orbit_u = _normalize_orbit(orbit, allow_both=True)
    if orbit_u == "BOTH":
        if path_number_asc is None or path_number_desc is None:
            raise typer.BadParameter("--orbit BOTH requires --path-number-asc and --path-number-desc")
        for o in ("ASC", "DESC"):
            typer.echo(f"\n=== Pipeline {o} ===")
            run_pipeline(
                aoi=aoi,
                bbox=bbox,
                start=start,
                end=end,
                orbit=o,
                path_number=path_number_asc if o == "ASC" else path_number_desc,
                dem=dem,
                gpu=gpu,
                monthly=monthly,
                monthly_strategy=monthly_strategy,
                monthly_target_day=monthly_target_day,
                subset_count=subset_count,
                download_out=download_out,
                download_tmp=download_tmp,
                download_processes=download_processes,
                isce_work_base=isce_work_base,
                mintpy_work_base=mintpy_work_base,
                mintpy_workers=mintpy_workers,
                geocode_workers=geocode_workers,
                isce_start=isce_start,
                isce_end=isce_end,
                skip_download=skip_download,
                skip_isce_run=skip_isce_run,
                skip_mintpy=skip_mintpy,
                skip_export=skip_export,
                clip_to_bbox=clip_to_bbox,
                clean_isce=clean_isce,
                yes_clean=yes_clean,
                do_preflight=do_preflight,
                preflight_strict=preflight_strict,
                step_by_step=step_by_step,
                vertical_analysis=False,
                analysis_out=analysis_out,
                dry_run=dry_run,
            )

        if vertical_analysis:
            if skip_mintpy or skip_export:
                _warn("Skipping vertical analysis because MintPy/export steps were skipped.")
                return

            b = _parse_bbox_lonlat(bbox)
            run_tag = _tag_from_monthly_subset(
                monthly=monthly,
                monthly_strategy=monthly_strategy,
                monthly_target_day=monthly_target_day,
                subset_count=subset_count,
            )
            asc_isce = _isce_run_dir(
                root,
                aoi=aoi,
                orbit_u="ASC",
                path_number=path_number_asc,
                work_base=isce_work_base,
                monthly=monthly,
                monthly_strategy=monthly_strategy,
                monthly_target_day=monthly_target_day,
                subset_count=subset_count,
            )
            desc_isce = _isce_run_dir(
                root,
                aoi=aoi,
                orbit_u="DESC",
                path_number=path_number_desc,
                work_base=isce_work_base,
                monthly=monthly,
                monthly_strategy=monthly_strategy,
                monthly_target_day=monthly_target_day,
                subset_count=subset_count,
            )
            asc_mintpy = (root / mintpy_work_base / f"{aoi}_ASC_path{path_number_asc}" / run_tag).resolve()
            desc_mintpy = (root / mintpy_work_base / f"{aoi}_DESC_path{path_number_desc}" / run_tag).resolve()
            label = f"ASC{path_number_asc}_DESC{path_number_desc}"
            out_dir = (root / analysis_out / f"{aoi}_{label}" / run_tag).resolve()
            _run_vertical_analysis(
                aoi=aoi,
                label=label,
                bbox=b,
                asc_isce=asc_isce,
                desc_isce=desc_isce,
                asc_mintpy=asc_mintpy,
                desc_mintpy=desc_mintpy,
                out_dir=out_dir,
                dry_run=dry_run,
            )
        return

    if path_number is None:
        raise typer.BadParameter("--path-number is required for ASC or DESC")

    b = _parse_bbox_lonlat(bbox)
    if monthly:
        ms = monthly_strategy.lower()
        if ms not in {"first", "median", "last", "grace"}:
            raise typer.BadParameter("--monthly-strategy must be first|median|last|grace")

    run_tag = _tag_from_monthly_subset(
        monthly=monthly,
        monthly_strategy=monthly_strategy,
        monthly_target_day=monthly_target_day,
        subset_count=subset_count,
    )
    isce_run_dir = _isce_run_dir(
        root,
        aoi=aoi,
        orbit_u=orbit_u,
        path_number=path_number,
        work_base=isce_work_base,
        monthly=monthly,
        monthly_strategy=monthly_strategy,
        monthly_target_day=monthly_target_day,
        subset_count=subset_count,
    )
    mintpy_workdir = (root / mintpy_work_base / f"{aoi}_{orbit_u}_path{path_number}" / run_tag).resolve()

    typer.echo(f"AOI: {aoi} ({orbit_u} path{path_number})")
    typer.echo(f"BBox: {b.min_lon} {b.min_lat} {b.max_lon} {b.max_lat}")
    typer.echo(f"ISCE run dir:  {isce_run_dir}")
    typer.echo(f"MintPy workdir: {mintpy_workdir}")

    if do_preflight:
        preflight(
            aoi=aoi,
            bbox=bbox,
            start=start,
            end=end,
            orbit=orbit_u,
            path_number=path_number,
            dem=dem,
            gpu=gpu,
            monthly=monthly,
            monthly_strategy=monthly_strategy,
            monthly_target_day=monthly_target_day,
            check_creds=True,
            check_envs=True,
            check_asf=(not skip_download),
            check_local_zips=True,
            download_out=download_out,
            isce_work_base=isce_work_base,
            report=None,
            strict=preflight_strict,
        )

    # 1) Download
    if not skip_download:
        download_slcs(
            bbox=bbox,
            start=start,
            end=end,
            orbit=orbit_u,
            path_number=path_number,
            path_number_asc=None,
            path_number_desc=None,
            out=download_out,
            tmp=download_tmp,
            processes=download_processes,
            monthly=monthly,
            monthly_strategy=monthly_strategy,
            monthly_target_day=monthly_target_day,
            dry_run=dry_run,
            estimate_only=False,
            out_json=None,
        )

    # 2) Prepare ISCE run_files
    stack_dir = (root / download_out).resolve() if not download_out.is_absolute() else download_out.resolve()
    isce_prepare(
        aoi=aoi,
        orbit=orbit_u,
        path_number=path_number,
        path_number_asc=None,
        path_number_desc=None,
        stack_dir=stack_dir,
        dem=dem,
        bbox=bbox,
        subset_count=subset_count,
        monthly=monthly,
        monthly_strategy=monthly_strategy,
        monthly_target_day=monthly_target_day,
        gpu=gpu,
        coverage_start_ym=start[:7],
        coverage_end_ym=end[:7],
        dem_pad_deg=0,
        work_base=isce_work_base,
        execute=True,
        dry_run=dry_run,
    )

    # 3) Run ISCE run_files
    if not skip_isce_run:
        isce_run(
            isce_run_dir=isce_run_dir,
            start=isce_start,
            end=isce_end,
            step_by_step=step_by_step,
            dry_run=dry_run,
        )

    # 4) MintPy
    if not skip_mintpy:
        rel_mintpy = mintpy_workdir
        if str(mintpy_workdir).startswith(str(root)):
            rel_mintpy = Path(os.path.relpath(mintpy_workdir, root))
        mintpy_run(
            isce_run_dir=isce_run_dir,
            workdir=rel_mintpy,
            num_workers=mintpy_workers,
            dry_run=dry_run,
        )

    # 5) Export
    if not skip_export:
        rel_mintpy = mintpy_workdir
        if str(mintpy_workdir).startswith(str(root)):
            rel_mintpy = Path(os.path.relpath(mintpy_workdir, root))
        export_timeseries(
            mintpy_workdir=rel_mintpy,
            isce_run_dir=isce_run_dir,
            out_nc=None,
            skip_geocode=False,
            n_workers=geocode_workers,
            clip_bbox=bbox if clip_to_bbox else None,
            dry_run=dry_run,
        )

    # 6) Cleanup
    if clean_isce:
        if not yes_clean and not dry_run:
            raise typer.BadParameter("Refusing to delete without --yes-clean (or use --dry-run)")
        isce_clean(isce_run_dir=isce_run_dir, mode="after-export", yes=yes_clean, dry_run=dry_run)


@app.command("download-slcs")
def download_slcs(
    bbox: tuple[float, float, float, float] = typer.Option(
        ..., "--bbox", help="minLon minLat maxLon maxLat"
    ),
    start: str = typer.Option(..., help="Start date YYYY-MM-DD"),
    end: str = typer.Option(..., help="End date YYYY-MM-DD"),
    orbit: str = typer.Option(..., help="ASC, DESC, or BOTH"),
    path_number: int | None = typer.Option(None, help="Sentinel-1 track (ASF pathNumber)"),
    path_number_asc: int | None = typer.Option(None, help="ASC track number (used with --orbit BOTH)"),
    path_number_desc: int | None = typer.Option(None, help="DESC track number (used with --orbit BOTH)"),
    out: Path = typer.Option(Path("data/sentinel1_slc"), help="Output directory for downloaded SLC zips"),
    tmp: Path = typer.Option(None, help="Optional temp directory for downloads (local disk recommended)"),
    processes: int = typer.Option(4, help="Parallel download threads"),
    monthly: bool = typer.Option(False, help="Keep only 1 acquisition per month"),
    monthly_strategy: str = typer.Option("median", help="first|median|last|grace"),
    monthly_target_day: int = typer.Option(15, help="Target day-of-month for --monthly-strategy grace (default: 15)"),
    dry_run: bool = typer.Option(False, help="Search only; do not download"),
    estimate_only: bool = typer.Option(False, help="Estimate only; do not download"),
    out_json: Path = typer.Option(None, help="Optional: write ASF JSON report (works with --estimate-only/--dry-run)"),
):
    """Search & download Sentinel-1 SLC (IW) from ASF (Earthdata), optionally 1 per month."""

    def _is_typer_optioninfo(v: object) -> bool:
        t = type(v)
        return t.__name__ == "OptionInfo" and t.__module__.startswith("typer")

    # This function is both a Typer command and used internally.
    # When called as a normal Python function, Typer's defaults are OptionInfo objects.
    # Sanitize to avoid runtime type errors.
    if _is_typer_optioninfo(out_json):
        out_json = None
    if _is_typer_optioninfo(tmp):
        tmp = None

    root = _repo_root()
    orbit_u = _normalize_orbit(orbit, allow_both=True)
    if orbit_u == "BOTH":
        if path_number_asc is None or path_number_desc is None:
            raise typer.BadParameter("--orbit BOTH requires --path-number-asc and --path-number-desc")
        for o in ("ASC", "DESC"):
            typer.echo(f"\n=== Download SLCs {o} ===")
            download_slcs(
                bbox=bbox,
                start=start,
                end=end,
                orbit=o,
                path_number=path_number_asc if o == "ASC" else path_number_desc,
                out=out,
                tmp=tmp,
                processes=processes,
                monthly=monthly,
                monthly_strategy=monthly_strategy,
                monthly_target_day=monthly_target_day,
                dry_run=dry_run,
                estimate_only=estimate_only,
                out_json=out_json,
            )
        return

    _ = _parse_bbox_lonlat(bbox)

    script = root / "scripts/asf_download_slc.py"
    cmd = [
        _conda_exe(),
        "run",
        "-n",
        _env_mintpy(),
        "python",
        str(script),
        "--bbox",
        str(bbox[0]),
        str(bbox[1]),
        str(bbox[2]),
        str(bbox[3]),
        "--start",
        start,
        "--end",
        end,
        "--orbit",
        orbit_u,
        "--out",
        str((root / out).resolve() if not out.is_absolute() else out.resolve()),
        "--processes",
        str(processes),
    ]
    if path_number is not None:
        cmd += ["--path-number", str(int(path_number))]
    if tmp is not None:
        cmd += ["--tmp", str(tmp.expanduser().resolve())]
    if monthly:
        ms = monthly_strategy.lower()
        if ms not in {"first", "median", "last", "grace"}:
            raise typer.BadParameter("--monthly-strategy must be first|median|last|grace")
        cmd += ["--monthly", "--monthly-strategy", ms]
        if ms == "grace":
            cmd += ["--monthly-target-day", str(int(monthly_target_day))]
    if dry_run:
        cmd += ["--dry-run"]
    if estimate_only:
        cmd += ["--estimate-only"]
    if out_json is not None:
        # Accept Path-like values only.
        if isinstance(out_json, (str, os.PathLike)):
            cmd += ["--out-json", str(Path(out_json).expanduser().resolve())]
        else:
            raise typer.BadParameter("--out-json must be a filesystem path")

    _run(cmd, cwd=root)


@app.command("isce-run")
def isce_run(
    isce_run_dir: Path = typer.Option(..., help="ISCE run dir containing run_files/") ,
    start: int = typer.Option(1, help="Start step number (e.g., 1 for run_01)") ,
    end: int = typer.Option(99, help="End step number (inclusive)") ,
    step_by_step: bool = typer.Option(
        False,
        help="Pause after each run_XX script with a short summary and confirmation prompt.",
    ),
    assume_yes: bool = typer.Option(
        False,
        "--assume-yes",
        help="Auto-continue step-by-step prompts (useful for non-interactive runs).",
    ),
    dry_run: bool = typer.Option(False, help="Print actions but do not run commands"),
):
    """Execute ISCE2 topsStack run_files sequentially (run_01..run_16).

    Warning: this can take hours/days depending on AOI/time span.
    """

    root = _repo_root()
    isce_run_dir = Path(isce_run_dir).expanduser().resolve()
    run_files_dir = isce_run_dir / "run_files"
    if not run_files_dir.exists():
        if dry_run:
            typer.echo(f"(dry-run) would execute run_files under: {run_files_dir} (not found yet)")
            return
        raise typer.BadParameter(f"Missing run_files/ under: {isce_run_dir}")

    scripts = sorted(run_files_dir.glob("run_*"))
    if not scripts:
        if dry_run:
            typer.echo(f"(dry-run) would execute run_* scripts under: {run_files_dir} (none found yet)")
            return
        raise typer.BadParameter(f"No run_* scripts found under: {run_files_dir}")

    def step_num(p: Path) -> int:
        m = re.match(r"run_(\d{2})_", p.name)
        if not m:
            # allow run_16_unwrap style
            m = re.match(r"run_(\d{2})", p.name)
        return int(m.group(1)) if m else 999

    selected = [p for p in scripts if start <= step_num(p) <= end]
    selected = sorted(selected, key=step_num)
    typer.echo(f"Will run {len(selected)} scripts from step {start} to {end}.")
    for p in selected:
        typer.echo(f"- {p.name}")

    if dry_run:
        typer.echo("(dry-run) not executing run_files")
        return

    # Use the proven env setup script, then run each stage.
    env_script = root / "scripts/isce2_topsStack_env.sh"
    conda = _conda_exe()
    for p in selected:
        cmd = [
            conda,
            "run",
            "-n",
            _env_isce2(),
            "bash",
            "-lc",
            f"set -euo pipefail; source {shlex.quote(str(env_script))}; cd {shlex.quote(str(isce_run_dir))}; bash {shlex.quote(str(p))}",
        ]
        _run(cmd, cwd=root)
        if step_by_step:
            num = step_num(p)
            summary = _format_run_step_summary(num, p.name)
            details = textwrap.dedent(
                f"""\
                Paso completado: {p.name}
                {summary}

                Consejos:
                - Revisa los logs recientes si algo falló en este paso.
                - Este paso alimenta el siguiente run_XX.
                """
            ).strip()
            _prompt_continue(title=f"Fin del paso {num:02d}", details=details, assume_yes=assume_yes)


@app.command("isce-clean")
def isce_clean(
    isce_run_dir: Path = typer.Option(..., help="ISCE run dir to clean"),
    mode: str = typer.Option(
        "after-export",
        help=(
            "Cleanup mode. after-export keeps only the pieces typically needed to reproduce MintPy inputs "
            "(interferograms + geometry + configs/logs) and deletes bulky intermediates." 
        ),
    ),
    yes: bool = typer.Option(False, "--yes", help="Actually delete (required)."),
    dry_run: bool = typer.Option(False, help="Show what would be deleted"),
):
    """Delete large ISCE intermediates to avoid NAS usage.

    This is conservative by default and requires --yes to perform deletions.
    """

    mode = mode.lower()
    if mode not in {"after-export"}:
        raise typer.BadParameter("Only --mode after-export is supported for now")

    isce_run_dir = Path(isce_run_dir).expanduser().resolve()
    if not isce_run_dir.exists():
        raise typer.BadParameter(f"ISCE run dir not found: {isce_run_dir}")

    # Known large folders that are not needed once final products are exported.
    candidates = [
        isce_run_dir / "merged" / "SLC",
        isce_run_dir / "secondarys",
        isce_run_dir / "coreg_secondarys",
        isce_run_dir / "stack",
        isce_run_dir / "coarse_interferograms",
    ]
    candidates += list(isce_run_dir.glob("interferograms.local_*"))

    to_delete = [p for p in candidates if p.exists()]
    if not to_delete:
        typer.echo("Nothing to delete (no known intermediate folders found).")
        return

    typer.echo("Will delete:")
    for p in to_delete:
        typer.echo(f"- {p}")

    if dry_run or not yes:
        typer.echo("Not deleting (use --yes to confirm).")
        return

    for p in to_delete:
        _safe_rm_tree(p)
    typer.echo("OK: cleanup completed.")


@app.command("mintpy-run")
def mintpy_run(
    isce_run_dir: Path = typer.Option(..., help="ISCE2 run dir containing merged/, baselines/, reference/"),
    workdir: Path = typer.Option(Path("work/mintpy_isce"), help="MintPy work dir (relative to repo)"),
    num_workers: int = typer.Option(4, help="MintPy worker count"),
    ref_date: str | None = typer.Option(
        None,
        "--ref-date",
        help=(
            "Temporal reference date for MintPy (YYYYMMDD or YYYY-MM-DD). "
            "If omitted, tries isce_run_dir/insarcol_runmeta.json.ref_date; otherwise fails."
        ),
    ),
    ref_lalo: tuple[float, float] | None = typer.Option(
        None,
        "--ref-lalo",
        help=(
            "Optional spatial reference point as lon lat (degrees). "
            "If omitted, MintPy chooses its default reference pixel."
        ),
    ),
    ref_yx: tuple[int, int] | None = typer.Option(
        None,
        "--ref-yx",
        help=(
            "Optional spatial reference point as y x (pixel coordinates in the timeseries grid). "
            "If omitted, MintPy chooses its default reference pixel."
        ),
    ),
    dry_run: bool = typer.Option(False, help="Print actions but do not run commands"),
):
    """Run MintPy smallbaselineApp with a generated cfg pointing at the given ISCE run dir."""

    root = _repo_root()
    isce_run_dir = Path(isce_run_dir).expanduser().resolve()
    if not isce_run_dir.exists():
        if dry_run:
            typer.echo(f"(dry-run) would run MintPy using ISCE dir: {isce_run_dir} (not found yet)")
            return
        raise typer.BadParameter(f"ISCE run dir not found: {isce_run_dir}")

    mintpy_dir = (root / workdir).resolve()
    _ensure_dir(mintpy_dir)

    template_cfg = root / "config/mintpy.smallbaseline.isce.cfg"
    out_cfg = mintpy_dir / "smallbaselineApp.cfg"
    meta_ref_date: str | None = None
    meta_path = isce_run_dir / "insarcol_runmeta.json"
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text())
            meta_ref_date = str(meta.get("ref_date") or "") or None
        except Exception:
            meta_ref_date = None

    chosen_ref_date = ref_date or meta_ref_date
    if chosen_ref_date:
        chosen_ref_date = str(chosen_ref_date).strip()
    if not chosen_ref_date:
        raise typer.BadParameter(
            "Missing temporal reference date. Provide --ref-date YYYYMMDD (required), "
            "or ensure insarcol_runmeta.json contains ref_date."
        )

    if ref_lalo is not None and ref_yx is not None:
        raise typer.BadParameter("Choose only one spatial reference: --ref-lalo OR --ref-yx")
    _write_mintpy_cfg_from_template(
        template_cfg,
        out_cfg,
        isce_run_dir=isce_run_dir,
        num_workers=num_workers,
        reference_date=chosen_ref_date,
        reference_lalo=ref_lalo,
        reference_yx=ref_yx,
    )

    typer.echo(f"MintPy workdir: {mintpy_dir}")
    typer.echo(f"MintPy cfg:     {out_cfg}")

    cmd = [
        _conda_exe(),
        "run",
        "-n",
        _env_mintpy(),
        "smallbaselineApp.py",
        str(out_cfg),
    ]

    if dry_run:
        typer.echo("(dry-run) would run MintPy smallbaselineApp.py")
        return

    _run(cmd, cwd=mintpy_dir)


@app.command("scan-logs")
def scan_logs(
    paths: list[Path] = typer.Option(
        [Path("work")],
        "--path",
        help="One or more files/folders to scan for error patterns (default: work/)",
    ),
    max_files: int = typer.Option(200, help="Max number of recent log-like files to scan"),
    show: int = typer.Option(20, help="Max number of hits to print"),
    fail_on_hits: bool = typer.Option(
        False,
        "--fail-on-hits/--no-fail-on-hits",
        help="Exit with code 2 if any hits are found (useful in automation)",
    ),
    out_json: Path = typer.Option(None, help="Optional JSON output path for hits"),
):
    """Scan logs for common ISCE/MintPy failure signatures."""

    root = _repo_root()
    scan_paths = [((root / p).resolve() if not p.is_absolute() else p.resolve()) for p in paths]
    hits = _scan_logs_for_errors(scan_paths, max_files=int(max_files))
    typer.echo(f"Scanned {len(scan_paths)} path(s); hits={len(hits)}")
    show_n = max(0, int(show))
    for h in hits[:show_n]:
        typer.echo(f"- {h['file']}: {h['line']}")
    if show_n and len(hits) > show_n:
        typer.echo(f"... (showing first {show_n})")

    if out_json is not None:
        outp = Path(out_json).expanduser().resolve()
        _ensure_dir(outp.parent)
        outp.write_text(json.dumps({"paths": [str(p) for p in scan_paths], "hits": hits}, indent=2) + "\n")
        typer.echo(f"Wrote: {outp}")

    if fail_on_hits and hits:
        raise typer.Exit(code=2)


@app.command("export-timeseries")
def export_timeseries(
    mintpy_workdir: Path = typer.Option(Path("work/mintpy_isce"), help="MintPy workdir"),
    isce_run_dir: Path = typer.Option(..., help="ISCE run dir to discover lat/lon rasters"),
    out_nc: Path = typer.Option(None, help="Output NetCDF path (default: mintpy_workdir/displacement_timeseries.nc)"),
    skip_geocode: bool = typer.Option(False, help="Skip geocode.py and export from existing geo_timeseries.h5"),
    n_workers: int = typer.Option(4, help="geocode.py workers"),
    ref_date: str | None = typer.Option(
        None,
        "--ref-date",
        help=(
            "Optional: temporal reference date (YYYYMMDD or YYYY-MM-DD). "
            "If provided, displacement is exported relative to this date (0 at this epoch)."
        ),
    ),
    clip_bbox: Optional[tuple[float, float, float, float]] = typer.Option(
        None,
        "--clip-bbox",
        help="Optional: clip NetCDF to bbox (minLon minLat maxLon maxLat).",
    ),
    dry_run: bool = typer.Option(False, help="Print actions but do not run commands"),
):
    """Geocode + export MintPy time series to NetCDF (mask-aware)."""

    root = _repo_root()
    mintpy_dir = (root / mintpy_workdir).resolve()
    isce_run_dir = Path(isce_run_dir).expanduser().resolve()

    if dry_run:
        try:
            lat, lon = _discover_geom_lookup_files(isce_run_dir)
        except Exception:
            lat, lon = Path("<lat.rdr>"), Path("<lon.rdr>")
    else:
        lat, lon = _discover_geom_lookup_files(isce_run_dir)

    out_nc_path = (mintpy_dir / "displacement_timeseries.nc") if out_nc is None else Path(out_nc).expanduser().resolve()
    clip_bbox_parsed = _parse_bbox_lonlat(clip_bbox) if clip_bbox is not None else None
    export_nc_path = out_nc_path
    temp_nc_path: Path | None = None
    if clip_bbox_parsed is not None:
        temp_nc_path = _append_suffix(out_nc_path, ".full")
        export_nc_path = temp_nc_path

    exporter = root / "scripts/export_mintpy_timeseries_to_netcdf.py"

    meta_path = isce_run_dir / "insarcol_runmeta.json"
    meta_ref_date: str | None = None
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text())
            meta_ref_date = str(meta.get("ref_date") or "") or None
        except Exception:
            meta_ref_date = None

    # Decide which reference date to use.
    # CLI arg wins; else fall back to runmeta.json; else exporter will keep MintPy REF_DATE.
    chosen_ref_date = ref_date or meta_ref_date
    if chosen_ref_date:
        chosen_ref_date = str(chosen_ref_date).strip().replace("-", "")

    # Inputs/outputs
    in_h5 = mintpy_dir / "timeseries.h5"
    geo_h5 = mintpy_dir / "geo_timeseries.h5"
    num_inv_h5 = mintpy_dir / "numInvIfgram.h5"
    mask_h5 = mintpy_dir / "maskNumInvIfgram_nonzero.h5"
    geo_mask_h5 = mintpy_dir / "geo_maskNumInvIfgram_nonzero.h5"

    if not dry_run:
        if not in_h5.exists():
            raise typer.BadParameter(f"Missing MintPy timeseries.h5 in {mintpy_dir}")
        if not num_inv_h5.exists():
            raise typer.BadParameter(f"Missing MintPy numInvIfgram.h5 in {mintpy_dir}")

    # Geocode prerequisites: geo_timeseries.h5 + geo_maskNumInvIfgram_nonzero.h5
    # (These are required by the NetCDF export script.)
    if skip_geocode:
        if not dry_run:
            missing = [str(p) for p in [geo_h5, geo_mask_h5] if not p.exists()]
            if missing:
                raise typer.BadParameter(
                    "--skip-geocode was set but required geocoded inputs are missing: " + ", ".join(missing)
                )
    else:
        # 1) Geocode timeseries
        if dry_run:
            typer.echo(f"(dry-run) would geocode {in_h5} -> {geo_h5}")
        else:
            geocode_cmd = [
                _conda_exe(),
                "run",
                "-n",
                _env_mintpy(),
                "geocode.py",
                str(in_h5),
                "--lat-file",
                str(lat),
                "--lon-file",
                str(lon),
                "-n",
                str(int(n_workers)),
                "--update",
                "-o",
                str(geo_h5),
            ]
            if clip_bbox_parsed is not None:
                geocode_cmd += [
                    "-b",
                    str(clip_bbox_parsed.min_lat),
                    str(clip_bbox_parsed.max_lat),
                    str(clip_bbox_parsed.min_lon),
                    str(clip_bbox_parsed.max_lon),
                ]
            _run(geocode_cmd, cwd=root)

        # 2) Create a radar-coordinate mask from numInvIfgram (>= 1)
        if dry_run:
            typer.echo(f"(dry-run) would generate mask {mask_h5} from {num_inv_h5}")
        else:
            if not mask_h5.exists() or mask_h5.stat().st_mtime < num_inv_h5.stat().st_mtime:
                mask_cmd = [
                    _conda_exe(),
                    "run",
                    "-n",
                    _env_mintpy(),
                    "generate_mask.py",
                    str(num_inv_h5),
                    "-m",
                    "1",
                    "-o",
                    str(mask_h5),
                ]
                _run(mask_cmd, cwd=root)

        # 3) Geocode the mask to align with geo_timeseries.h5
        if dry_run:
            typer.echo(f"(dry-run) would geocode {mask_h5} -> {geo_mask_h5}")
        else:
            geocode_mask_cmd = [
                _conda_exe(),
                "run",
                "-n",
                _env_mintpy(),
                "geocode.py",
                str(mask_h5),
                "--lat-file",
                str(lat),
                "--lon-file",
                str(lon),
                "-n",
                str(int(n_workers)),
                "--update",
                "-o",
                str(geo_mask_h5),
            ]
            if clip_bbox_parsed is not None:
                geocode_mask_cmd += [
                    "-b",
                    str(clip_bbox_parsed.min_lat),
                    str(clip_bbox_parsed.max_lat),
                    str(clip_bbox_parsed.min_lon),
                    str(clip_bbox_parsed.max_lon),
                ]
            _run(geocode_mask_cmd, cwd=root)

    cmd = [
        _conda_exe(),
        "run",
        "-n",
        _env_isce2(),
        "python",
        str(exporter),
        "--workdir",
        str(mintpy_dir),
        "--lat-file",
        str(lat),
        "--lon-file",
        str(lon),
        "--in-h5",
        str(in_h5),
        "--geo-h5",
        str(geo_h5),
        "--out-nc",
        str(export_nc_path),
        "--in-var",
        "timeseries",
        "--out-var",
        "displacement",
        "--mask-h5",
        str(geo_mask_h5),
        "--mask-dataset",
        "mask",
        "--mask-valid-min",
        "1",
        "-n",
        str(n_workers),
    ]
    if chosen_ref_date:
        cmd += ["--ref-date", chosen_ref_date]
    if meta_path.exists():
        cmd += ["--meta-json", str(meta_path)]
    if skip_geocode:
        cmd.append("--skip-geocode")

    if dry_run:
        typer.echo("(dry-run) would export NetCDF")
        typer.echo(f"lat: {lat}")
        typer.echo(f"lon: {lon}")
        typer.echo(f"out: {export_nc_path}")
        if clip_bbox_parsed is not None:
            typer.echo(f"clip bbox: {clip_bbox_parsed.min_lon} {clip_bbox_parsed.min_lat} {clip_bbox_parsed.max_lon} {clip_bbox_parsed.max_lat}")
        return

    _run(cmd, cwd=root)

    if clip_bbox_parsed is not None and temp_nc_path is not None:
        clipper = root / "scripts" / "clip_netcdf_to_bbox.py"
        clip_cmd = [
            _conda_exe(),
            "run",
            "-n",
            _env_isce2(),
            "python",
            str(clipper),
            "--in-nc",
            str(temp_nc_path),
            "--out-nc",
            str(out_nc_path),
            "--clip-bbox",
            str(clip_bbox_parsed.min_lon),
            str(clip_bbox_parsed.min_lat),
            str(clip_bbox_parsed.max_lon),
            str(clip_bbox_parsed.max_lat),
        ]
        _run(clip_cmd, cwd=root)
        try:
            temp_nc_path.unlink()
        except Exception:
            _warn(f"Could not remove temporary file: {temp_nc_path}")


@app.command("analyze-vertical")
def analyze_vertical(
    aoi: str = typer.Option(..., help="AOI name (for output naming)"),
    bbox: tuple[float, float, float, float] = typer.Option(
        ..., "--bbox", help="minLon minLat maxLon maxLat"
    ),
    path_number: int = typer.Option(..., help="Sentinel-1 track (ASF pathNumber)"),
    asc_isce_run_dir: Path = typer.Option(..., help="ASC ISCE run dir"),
    desc_isce_run_dir: Path = typer.Option(..., help="DESC ISCE run dir"),
    asc_mintpy_workdir: Path = typer.Option(..., help="ASC MintPy workdir"),
    desc_mintpy_workdir: Path = typer.Option(..., help="DESC MintPy workdir"),
    out_dir: Path = typer.Option(Path("work/analysis"), help="Output folder for vertical analysis"),
    dry_run: bool = typer.Option(False, help="Print actions but do not run commands"),
):
    """Combine ASC + DESC LOS to estimate vertical (subsidence/uplift) and horizontal components."""

    root = _repo_root()
    b = _parse_bbox_lonlat(bbox)

    asc_isce = asc_isce_run_dir.expanduser().resolve()
    desc_isce = desc_isce_run_dir.expanduser().resolve()
    asc_mintpy = (root / asc_mintpy_workdir).resolve() if not asc_mintpy_workdir.is_absolute() else asc_mintpy_workdir.resolve()
    desc_mintpy = (root / desc_mintpy_workdir).resolve() if not desc_mintpy_workdir.is_absolute() else desc_mintpy_workdir.resolve()
    out_dir = (root / out_dir).resolve() if not out_dir.is_absolute() else out_dir.resolve()

    _run_vertical_analysis(
        aoi=aoi,
        label=f"path{path_number}",
        bbox=b,
        asc_isce=asc_isce,
        desc_isce=desc_isce,
        asc_mintpy=asc_mintpy,
        desc_mintpy=desc_mintpy,
        out_dir=out_dir,
        dry_run=dry_run,
    )


if __name__ == "__main__":
    app()
