"""Command-line interface for switch-tvos-perf-kit v2.0."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .astc_budget import DEVICE_PROFILES, estimate_texture_footprint, recommend_env_profile
from .parsers import (
    FleetEntryReport,
    detect_pacing_recommendations,
    evaluate_fleet_entry,
    parse_fleet_spec,
    parse_frames_tsv,
    parse_jetsam_ips,
    parse_runtime_log,
)


def _render_fleet_output(entries: list[FleetEntryReport], device_key: str, as_json: bool) -> int:
    prof = DEVICE_PROFILES[device_key]
    summary: dict[str, Any] = {
        "device": device_key,
        "device_label": prof["label"],
        "jetsam_cap_mb": int(prof["jetsam_cap_mb"]),
        "game_count": len(entries),
        "safe_count": sum(1 for e in entries if e.status == "SAFE"),
        "warn_count": sum(1 for e in entries if e.status == "WARN"),
        "jetsam_risk_count": sum(1 for e in entries if e.status == "JETSAM_RISK"),
        "total_compressed_saved_mb": sum(e.compressed_saved_mb for e in entries),
        "max_peak_gpu_mb": max((e.peak_gpu_mb for e in entries), default=0),
        "entries": [e.to_dict() for e in entries],
    }
    if as_json:
        print(json.dumps(summary, indent=2))
        return 0

    print(f"Fleet Target: {prof['label']} (Jetsam Cap: {prof['jetsam_cap_mb']} MB)\n")
    print(
        "| Title | Peak GPU (MB) | Steady GPU (MB) | Headroom (MB) | RGBA8 Bloat (MB) | "
        "ASTC+EAC Saved (MB) | GPU p50 / p95 (ms) | Est. FPS | Status |"
    )
    print("|---|---:|---:|---:|---:|---:|---:|---:|---|")
    for e in entries:
        gpu_cell = (
            f"{e.gpu_p50_ms:.2f} / {e.gpu_p95_ms:.2f}"
            if (e.gpu_p50_ms is not None and e.gpu_p95_ms is not None)
            else "n/a"
        )
        fps_cell = f"{e.est_fps:.1f}" if e.est_fps is not None else "n/a"
        print(
            f"| {e.label} | {e.peak_gpu_mb} | {e.steady_gpu_mb} | {e.jetsam_headroom_mb:+d} | "
            f"{e.decompressed_rgba_mb} | {e.compressed_saved_mb} | {gpu_cell} | {fps_cell} | {e.status} |"
        )
    print(
        f"\nFleet Summary: {summary['game_count']} title(s) — "
        f"{summary['safe_count']} SAFE, {summary['warn_count']} WARN, {summary['jetsam_risk_count']} JETSAM_RISK | "
        f"Total ASTC+EAC VRAM Saved: {summary['total_compressed_saved_mb']} MB"
    )
    return 0


def cmd_fleet(args: argparse.Namespace) -> int:
    raw_specs: list[str] = list(args.entry or []) + list(args.positional_specs or [])
    if not raw_specs:
        print("ERROR: Provide at least one --entry 'Title=game.log[:frames.tsv]' specification.", file=sys.stderr)
        return 2
    jetsam_cap = int(DEVICE_PROFILES[args.device]["jetsam_cap_mb"])
    reports = []
    for spec in raw_specs:
        label, log_path, tsv_path = parse_fleet_spec(spec)
        reports.append(
            evaluate_fleet_entry(
                label,
                log_path,
                tsv_path,
                start_frame=args.start_frame,
                jetsam_cap_mb=jetsam_cap,
            )
        )
    return _render_fleet_output(reports, args.device, args.json)


def cmd_analyze_log(args: argparse.Namespace) -> int:
    if getattr(args, "fleet", None):
        jetsam_cap = int(DEVICE_PROFILES[args.device]["jetsam_cap_mb"])
        specs = list(args.fleet)
        if args.log:
            specs.insert(0, f"{Path(args.log).stem}={args.log}" + (f":{args.tsv}" if args.tsv else ""))
        reports = []
        for spec in specs:
            label, log_path, tsv_path = parse_fleet_spec(spec)
            reports.append(
                evaluate_fleet_entry(
                    label,
                    log_path,
                    tsv_path,
                    start_frame=args.start_frame,
                    jetsam_cap_mb=jetsam_cap,
                )
            )
        return _render_fleet_output(reports, args.device, args.json)

    if not args.log:
        print("ERROR: log file path is required unless --fleet is specified.", file=sys.stderr)
        return 2

    text = Path(args.log).read_text(errors="replace")
    an = parse_runtime_log(text)
    tsv_stats = parse_frames_tsv(Path(args.tsv), start_frame=args.start_frame) if args.tsv else {}
    recs = list(an.recommendations) + detect_pacing_recommendations(tsv_stats)

    if args.json:
        payload = {
            "peak_gpu_mb": an.peak_gpu_mb,
            "steady_gpu_mb": an.steady_gpu_mb,
            "peak_resident_mb": an.peak_resident_mb,
            "steady_resident_mb": an.steady_resident_mb,
            "decompressed_rgba_mb": an.decompressed_rgba_mb,
            "decompressed_rg_mb": an.decompressed_rg_mb,
            "astc_gpu_count": an.astc_gpu_count,
            "astc_cpu_count": an.astc_cpu_count,
            "astc_saved_mb": an.astc_saved_mb,
            "eac_gpu_count": an.eac_gpu_count,
            "eac_saved_mb": an.eac_saved_mb,
            "pkg_evicted_count": an.pkg_evicted_count,
            "pkg_evicted_mb": an.pkg_evicted_mb,
            "pkg_reuploaded_count": an.pkg_reuploaded_count,
            "spare_reclaimed": an.spare_reclaimed,
            "red_count": len(an.red_lines),
            "frames_tsv": tsv_stats,
            "recommendations": recs,
        }
        print(json.dumps(payload, indent=2))
        return 0
    print(
        f"Memory: peak GPU {an.peak_gpu_mb} MB | steady GPU {an.steady_gpu_mb} MB | "
        f"peak resident {an.peak_resident_mb} MB | steady resident {an.steady_resident_mb} MB"
    )
    print(f"Non-RT RGBA8/sRGB textures: {an.decompressed_rgba_mb} MB | Non-RT R8/RG8 textures: {an.decompressed_rg_mb} MB")
    if an.astc_gpu_count or an.astc_cpu_count or an.eac_gpu_count or an.pkg_evicted_count:
        print(
            f"BC->ASTC/EAC / tex_age: ASTC {an.astc_gpu_count} GPU + {an.astc_cpu_count} CPU (~{an.astc_saved_mb} MB saved), "
            f"EAC {an.eac_gpu_count} GPU (~{an.eac_saved_mb} MB saved); "
            f"evicted {an.pkg_evicted_count} ({an.pkg_evicted_mb} MB), re-uploaded {an.pkg_reuploaded_count}, spares reclaimed {an.spare_reclaimed}"
        )
    if tsv_stats:
        print(f"\nFrame timings (frame >= {args.start_frame}):")
        for k in ("@frame_ms", "@gpu_ms", "@sub_wall_ms", "@sub_cpu_ms"):
            if k in tsv_stats:
                s = tsv_stats[k]
                print(f"  {k:12s}: avg={s['avg']:6.3f}ms  p50={s['p50']:6.3f}ms  p95={s['p95']:6.3f}ms  p99={s['p99']:6.3f}ms")
    if recs:
        print("\nRecommendations:")
        for i, rec in enumerate(recs, 1):
            print(f"  {i}. {rec}")
    print(f"\n[RED] lines observed: {len(an.red_lines)}")
    return 0


def cmd_analyze_jetsam(args: argparse.Namespace) -> int:
    text = Path(args.ips).read_text(errors="replace")
    rep = parse_jetsam_ips(text)
    if args.json:
        print(json.dumps(rep, indent=2))
        return 0
    print(f"Device: {rep['product']} ({rep['build']}), pageSize={rep['page_size']} B")
    if rep["killed"]:
        print("Killed processes:")
        for p in rep["killed"]:
            print(f"  - {p['name']} (pid {p['pid']}): {p['footprint_mb']} MiB  reason={p['reason']}")
    print("Top memory consumers:")
    for p in rep["top_processes"][:5]:
        print(f"  - {p['name']}: {p['footprint_mb']} MiB {p['states']}")
    return 0


def cmd_ab_compare(args: argparse.Namespace) -> int:
    b_log = parse_runtime_log(Path(args.before_log).read_text(errors="replace"))
    a_log = parse_runtime_log(Path(args.after_log).read_text(errors="replace"))
    b_tsv = parse_frames_tsv(Path(args.before_tsv), start_frame=args.start_frame) if args.before_tsv else {}
    a_tsv = parse_frames_tsv(Path(args.after_tsv), start_frame=args.start_frame) if args.after_tsv else {}

    def pct(before: float, after: float) -> str:
        if before <= 0:
            return "n/a"
        delta = (after - before) / before * 100.0
        return f"{delta:+.1f}%"

    rows = [
        ("Peak GPU allocated (MB)", str(b_log.peak_gpu_mb), str(a_log.peak_gpu_mb), pct(b_log.peak_gpu_mb, a_log.peak_gpu_mb)),
        ("Steady GPU allocated (MB)", str(b_log.steady_gpu_mb), str(a_log.steady_gpu_mb), pct(b_log.steady_gpu_mb, a_log.steady_gpu_mb)),
        ("Steady Resident (MB)", str(b_log.steady_resident_mb), str(a_log.steady_resident_mb), pct(b_log.steady_resident_mb, a_log.steady_resident_mb)),
        ("Non-RT RGBA8/sRGB (MB)", str(b_log.decompressed_rgba_mb), str(a_log.decompressed_rgba_mb), pct(b_log.decompressed_rgba_mb, a_log.decompressed_rgba_mb)),
    ]
    for metric, label in (("@gpu_ms", "GPU p50 (ms)"), ("@sub_wall_ms", "Submit wall p50 (ms)"), ("@frame_ms", "Frame p95 (ms)")):
        if metric in b_tsv and metric in a_tsv:
            key = "p95" if "p95" in label else "p50"
            bv, av = b_tsv[metric][key], a_tsv[metric][key]
            rows.append((label, f"{bv:.3f}", f"{av:.3f}", pct(bv, av)))

    if getattr(args, "json", False):
        print(
            json.dumps(
                {
                    "rows": [
                        {"metric": m, "before": bv, "after": av, "delta": dv}
                        for m, bv, av, dv in rows
                    ]
                },
                indent=2,
            )
        )
        return 0

    print("| Metric | Before | After | Delta |")
    print("|---|---:|---:|---:|")
    for m, bv, av, dv in rows:
        print(f"| {m} | {bv} | {av} | {dv} |")
    return 0


def cmd_budget(args: argparse.Namespace) -> int:
    est = estimate_texture_footprint(args.bc1, args.bc23, args.bc7, args.bc4, args.bc5)
    env = recommend_env_profile(args.device)
    if args.json:
        print(json.dumps({"estimate": est.__dict__, "device": DEVICE_PROFILES[args.device], "env": env}, indent=2))
        return 0
    print(f"Device profile: {DEVICE_PROFILES[args.device]['label']}")
    print(
        f"Texture footprint (v1 ASTC 4x4 + R8/RG8): Switch BC={est.native_bc_mb} MB -> "
        f"no-BC RGBA8={est.unpacked_rgba_mb} MB -> ASTC 4x4={est.astc4x4_mb} MB "
        f"(saves {est.saved_vs_rgba_mb} MB / -{est.reduction_pct}%)"
    )
    print(
        f"Texture footprint (v2 GPU ASTC 4x4 + EAC R11/RG11): Switch BC={est.native_bc_mb} MB -> "
        f"no-BC RGBA8={est.unpacked_rgba_mb} MB -> ASTC+EAC={est.astc_eac_v2_mb} MB "
        f"(saves {est.saved_v2_vs_rgba_mb} MB / -{est.reduction_v2_pct}%)"
    )
    print("\nRecommended runtime environment:")
    for k, v in env.items():
        print(f"  {k}={v}")
    return 0


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    # Convenience shorthand: allow top-level `switch-perf-kit --fleet Title=game.log ...`
    if raw_argv and raw_argv[0] == "--fleet":
        converted: list[str] = ["fleet"]
        i = 0
        while i < len(raw_argv):
            if raw_argv[i] == "--fleet" and i + 1 < len(raw_argv):
                converted.extend(["--entry", raw_argv[i + 1]])
                i += 2
            else:
                converted.append(raw_argv[i])
                i += 1
        raw_argv = converted

    ap = argparse.ArgumentParser(
        prog="switch-perf-kit",
        description="Switch-to-Apple-Silicon / tvOS Metal & Vulkan performance & memory toolkit (v2.0)",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("analyze-log", help="Analyze runtime memory/GPU log, optional frames.tsv, or --fleet entries")
    p1.add_argument("log", nargs="?", default=None)
    p1.add_argument("--tsv", default=None)
    p1.add_argument("--fleet", action="append", default=[], help="Compare multiple games: 'Title=game.log[:frames.tsv]'")
    p1.add_argument("--device", default="appletv-4k-a15", choices=sorted(DEVICE_PROFILES))
    p1.add_argument("--start-frame", type=int, default=0)
    p1.add_argument("--json", action="store_true")
    p1.set_defaults(func=cmd_analyze_log)

    p2 = sub.add_parser("analyze-jetsam", help="Parse tvOS/iOS JetsamEvent-*.ips crash report")
    p2.add_argument("ips")
    p2.add_argument("--json", action="store_true")
    p2.set_defaults(func=cmd_analyze_jetsam)

    p3 = sub.add_parser("ab-compare", help="Compare Before vs After benchmark logs/TSVs")
    p3.add_argument("--before-log", required=True)
    p3.add_argument("--after-log", required=True)
    p3.add_argument("--before-tsv", default=None)
    p3.add_argument("--after-tsv", default=None)
    p3.add_argument("--start-frame", type=int, default=0)
    p3.add_argument("--json", action="store_true")
    p3.set_defaults(func=cmd_ab_compare)

    p4 = sub.add_parser("budget", help="Estimate BC->ASTC 4x4 + EAC R11/RG11 VRAM savings and recommend env profile")
    p4.add_argument("--device", default="appletv-4k-a15", choices=sorted(DEVICE_PROFILES))
    p4.add_argument("--bc1", type=float, default=40.0, help="Native Switch BC1 working set in MB")
    p4.add_argument("--bc23", type=float, default=60.0, help="Native Switch BC2/BC3 working set in MB")
    p4.add_argument("--bc7", type=float, default=30.0, help="Native Switch BC7 working set in MB")
    p4.add_argument("--bc4", type=float, default=20.0, help="Native Switch BC4 working set in MB")
    p4.add_argument("--bc5", type=float, default=35.0, help="Native Switch BC5 working set in MB")
    p4.add_argument("--json", action="store_true")
    p4.set_defaults(func=cmd_budget)

    p5 = sub.add_parser("fleet", help="Generate multi-game fleet comparison table or JSON report across titles")
    p5.add_argument("--entry", action="append", default=[], help="Fleet game spec 'Title=game.log[:frames.tsv]' (repeatable)")
    p5.add_argument("positional_specs", nargs="*", help="Optional positional 'Title=game.log[:frames.tsv]' specs")
    p5.add_argument("--device", default="appletv-4k-a15", choices=sorted(DEVICE_PROFILES))
    p5.add_argument("--start-frame", type=int, default=0)
    p5.add_argument("--json", action="store_true")
    p5.set_defaults(func=cmd_fleet)

    args = ap.parse_args(raw_argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
