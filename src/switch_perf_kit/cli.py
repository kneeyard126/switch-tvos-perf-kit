"""Command-line interface for switch-tvos-perf-kit."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .astc_budget import DEVICE_PROFILES, estimate_texture_footprint, recommend_env_profile
from .parsers import parse_frames_tsv, parse_jetsam_ips, parse_runtime_log


def cmd_analyze_log(args: argparse.Namespace) -> int:
    text = Path(args.log).read_text(errors="replace")
    an = parse_runtime_log(text)
    tsv_stats = parse_frames_tsv(Path(args.tsv), start_frame=args.start_frame) if args.tsv else {}
    if args.json:
        payload = {
            "peak_gpu_mb": an.peak_gpu_mb,
            "steady_gpu_mb": an.steady_gpu_mb,
            "peak_resident_mb": an.peak_resident_mb,
            "steady_resident_mb": an.steady_resident_mb,
            "decompressed_rgba_mb": an.decompressed_rgba_mb,
            "astc_gpu_count": an.astc_gpu_count,
            "astc_cpu_count": an.astc_cpu_count,
            "astc_saved_mb": an.astc_saved_mb,
            "pkg_evicted_count": an.pkg_evicted_count,
            "pkg_evicted_mb": an.pkg_evicted_mb,
            "pkg_reuploaded_count": an.pkg_reuploaded_count,
            "spare_reclaimed": an.spare_reclaimed,
            "red_count": len(an.red_lines),
            "frames_tsv": tsv_stats,
            "recommendations": an.recommendations,
        }
        print(json.dumps(payload, indent=2))
        return 0
    print(f"Memory: peak GPU {an.peak_gpu_mb} MB | steady GPU {an.steady_gpu_mb} MB | peak resident {an.peak_resident_mb} MB | steady resident {an.steady_resident_mb} MB")
    print(f"Non-RT RGBA8/sRGB textures: {an.decompressed_rgba_mb} MB")
    if an.astc_gpu_count or an.astc_cpu_count or an.pkg_evicted_count:
        print(
            f"BC->ASTC / tex_age: {an.astc_gpu_count} GPU + {an.astc_cpu_count} CPU (~{an.astc_saved_mb} MB saved); "
            f"evicted {an.pkg_evicted_count} ({an.pkg_evicted_mb} MB), re-uploaded {an.pkg_reuploaded_count}, spares reclaimed {an.spare_reclaimed}"
        )
    if tsv_stats:
        print(f"\nFrame timings (frame >= {args.start_frame}):")
        for k in ("@frame_ms", "@gpu_ms", "@sub_wall_ms", "@sub_cpu_ms"):
            if k in tsv_stats:
                s = tsv_stats[k]
                print(f"  {k:12s}: avg={s['avg']:6.3f}ms  p50={s['p50']:6.3f}ms  p95={s['p95']:6.3f}ms  p99={s['p99']:6.3f}ms")
    if an.recommendations:
        print("\nRecommendations:")
        for i, rec in enumerate(an.recommendations, 1):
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
    print(f"Texture footprint: Switch BC={est.native_bc_mb} MB -> no-BC RGBA8={est.unpacked_rgba_mb} MB -> ASTC 4x4={est.astc4x4_mb} MB (saves {est.saved_vs_rgba_mb} MB / -{est.reduction_pct}%)")
    print("\nRecommended runtime environment:")
    for k, v in env.items():
        print(f"  {k}={v}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="switch-perf-kit", description="Switch-to-Apple-Silicon / tvOS Metal performance & memory toolkit")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("analyze-log", help="Analyze runtime memory/GPU log and optional frames.tsv")
    p1.add_argument("log")
    p1.add_argument("--tsv", default=None)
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
    p3.set_defaults(func=cmd_ab_compare)

    p4 = sub.add_parser("budget", help="Estimate BC->ASTC 4x4 VRAM savings and recommend tvOS/iOS env profile")
    p4.add_argument("--device", default="appletv-4k-a15", choices=sorted(DEVICE_PROFILES))
    p4.add_argument("--bc1", type=float, default=40.0, help="Native Switch BC1 working set in MB")
    p4.add_argument("--bc23", type=float, default=60.0, help="Native Switch BC2/BC3 working set in MB")
    p4.add_argument("--bc7", type=float, default=30.0, help="Native Switch BC7 working set in MB")
    p4.add_argument("--bc4", type=float, default=20.0, help="Native Switch BC4 working set in MB")
    p4.add_argument("--bc5", type=float, default=35.0, help="Native Switch BC5 working set in MB")
    p4.add_argument("--json", action="store_true")
    p4.set_defaults(func=cmd_budget)

    args = ap.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
