"""Zero-dependency parsers for Metal/NVN logs, frame timing TSVs, and tvOS/iOS Jetsam .ips reports."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class MemorySnapshot:
    frame: int
    resident_mb: int
    gpu_alloc_mb: int
    residency_objs: int
    deferred_q: int
    pools_live: int = 0
    pools_res_mb: int = 0
    pools_total_mb: int = 0
    headroom_mb: int | None = None
    kinds: list[tuple[str, int, int]] = field(default_factory=list)


@dataclass
class GpuProfSample:
    frame: int
    render_ms: float
    compute_ms: float
    encoders: int
    render_passes: int
    load_mb: float
    store_mb: float
    span_ms: float


@dataclass
class LogAnalysis:
    snapshots: list[MemorySnapshot] = field(default_factory=list)
    gpuprof: list[GpuProfSample] = field(default_factory=list)
    astc_gpu_count: int = 0
    astc_cpu_count: int = 0
    astc_saved_mb: int = 0
    pkg_evicted_count: int = 0
    pkg_evicted_mb: int = 0
    pkg_reuploaded_count: int = 0
    spare_reclaimed: int = 0
    red_lines: list[str] = field(default_factory=list)
    peak_gpu_mb: int = 0
    peak_resident_mb: int = 0
    steady_gpu_mb: int = 0
    steady_resident_mb: int = 0
    decompressed_rgba_mb: int = 0
    recommendations: list[str] = field(default_factory=list)


MEM_RE = re.compile(
    r"memory up to frame (\d+): resident (\d+) MB, GPU allocated (\d+) MB, "
    r"deferred-release queue (\d+), residency set (\d+).*?"
    r"memory pools (\d+) \(resident \d+, (\d+) of (\d+) MB.*?"
    r"headroom to the system memory limit (\S+)"
)
KIND_HDR_RE = re.compile(r"GPU allocated by kind:.*?readbacks not landed \d+, \d+ MB(.*)")
KIND_ITEM_RE = re.compile(r";\s*([^:]+):\s*(\d+),\s*(\d+)\s*MB")
GPUPROF_RE = re.compile(
    r"\[gpuprof\] frame (\d+): render ([0-9.]+) ms, compute / copy ([0-9.]+) ms "
    r"over (\d+) encoders \((\d+) render passes, attachments load ([0-9.]+) MB store ([0-9.]+) MB\), "
    r"first start to last end ([0-9.]+) ms"
)
ASTC_STAT_RE = re.compile(
    r"BC->ASTC / tex_age stats: ASTC transcoded (\d+) GPU \+ (\d+) CPU \(~(\d+) MB saved vs RGBA8\); "
    r"pkg evicted (\d+) \((\d+) MB\), re-uploaded (\d+), idle spares reclaimed (\d+)"
)


def parse_runtime_log(text: str) -> LogAnalysis:
    res = LogAnalysis()
    last_snap: MemorySnapshot | None = None
    for line in text.splitlines():
        if "[RED]" in line and len(res.red_lines) < 50:
            res.red_lines.append(line.strip())
        m = MEM_RE.search(line)
        if m:
            hd_raw = m.group(9)
            hd = int(hd_raw) if hd_raw.isdigit() else None
            snap = MemorySnapshot(
                frame=int(m.group(1)),
                resident_mb=int(m.group(2)),
                gpu_alloc_mb=int(m.group(3)),
                deferred_q=int(m.group(4)),
                residency_objs=int(m.group(5)),
                pools_live=int(m.group(6)),
                pools_res_mb=int(m.group(7)),
                pools_total_mb=int(m.group(8)),
                headroom_mb=hd,
            )
            res.snapshots.append(snap)
            last_snap = snap
            if snap.gpu_alloc_mb > res.peak_gpu_mb:
                res.peak_gpu_mb = snap.gpu_alloc_mb
            if snap.resident_mb > res.peak_resident_mb:
                res.peak_resident_mb = snap.resident_mb
            continue
        km = KIND_HDR_RE.search(line)
        if km and last_snap is not None:
            for item in KIND_ITEM_RE.finditer(km.group(1)):
                label, cnt, mb = item.group(1).strip(), int(item.group(2)), int(item.group(3))
                last_snap.kinds.append((label, cnt, mb))
            continue
        gm = GPUPROF_RE.search(line)
        if gm:
            res.gpuprof.append(
                GpuProfSample(
                    frame=int(gm.group(1)),
                    render_ms=float(gm.group(2)),
                    compute_ms=float(gm.group(3)),
                    encoders=int(gm.group(4)),
                    render_passes=int(gm.group(5)),
                    load_mb=float(gm.group(6)),
                    store_mb=float(gm.group(7)),
                    span_ms=float(gm.group(8)),
                )
            )
            continue
        am = ASTC_STAT_RE.search(line)
        if am:
            res.astc_gpu_count = int(am.group(1))
            res.astc_cpu_count = int(am.group(2))
            res.astc_saved_mb = int(am.group(3))
            res.pkg_evicted_count = int(am.group(4))
            res.pkg_evicted_mb = int(am.group(5))
            res.pkg_reuploaded_count = int(am.group(6))
            res.spare_reclaimed = int(am.group(7))

    if res.snapshots:
        last = res.snapshots[-1]
        res.steady_gpu_mb = last.gpu_alloc_mb
        res.steady_resident_mb = last.resident_mb
        rgba_non_rt = 0
        for label, _cnt, mb in last.kinds:
            if ("format 70 " in label or "format 71 " in label) and "render target" not in label:
                rgba_non_rt += mb
        res.decompressed_rgba_mb = rgba_non_rt

        # Generate concrete, data-driven recommendations
        if rgba_non_rt >= 120 and res.astc_gpu_count == 0 and res.astc_cpu_count == 0:
            est_save = int(rgba_non_rt * 0.75)
            res.recommendations.append(
                f"Detected {rgba_non_rt} MB of non-RT RGBA8/sRGB textures (likely decompressed BC on no-BC GPU). "
                f"Enable hardware BC->ASTC 4x4 transcoding (DM_BC_ASTC=1) to reclaim ~{est_save} MB VRAM and 4x texture bandwidth with zero mip drop."
            )
        if last.pools_res_mb >= 180:
            res.recommendations.append(
                f"{last.pools_res_mb} MB of guest memory pools are resident. Enable DM_NVN_POOL_UNWIRE=1 "
                f"(and tighter DM_NVN_POOL_AGE_EVERY=150 / IDLE=90 on 4 GB tvOS devices)."
            )
        if res.peak_gpu_mb >= 1400:
            res.recommendations.append(
                f"Peak GPU allocated reached {res.peak_gpu_mb} MB (dangerous near tvOS 2.04 GiB Jetsam cap). "
                f"Enable DM_GUEST_FILE=1, cap ALLOC_MAX (8-36), and set DM_NVN_TEX_BUDGET_MB=384."
            )
        if res.gpuprof:
            avg_passes = sum(g.render_passes for g in res.gpuprof) / len(res.gpuprof)
            if avg_passes >= 30:
                res.recommendations.append(
                    f"Frame uses ~{avg_passes:.0f} render passes. Run an empirical A/B check with DM_NVN_BARRIER=game "
                    f"(verify zero visual/stall regressions before shipping)."
                )
    return res


def parse_frames_tsv(path: Path, start_frame: int = 0) -> dict[str, dict[str, float]]:
    buckets: dict[str, list[float]] = {}
    wanted = {"@frame_ms", "@gpu_ms", "@sub_wall_ms", "@sub_cpu_ms", "@work_ms", "@wait_ms"}
    with path.open("r", errors="replace") as f:
        for line in f:
            parts = line.rstrip("\n").split("\t")
            if len(parts) != 3 or not parts[0].isdigit():
                continue
            if int(parts[0]) < start_frame:
                continue
            name = parts[1]
            if name in wanted:
                try:
                    buckets.setdefault(name, []).append(float(parts[2]))
                except ValueError:
                    pass
    out: dict[str, dict[str, float]] = {}
    for k, vals in buckets.items():
        if not vals:
            continue
        vals.sort()
        n = len(vals)
        out[k] = {
            "count": float(n),
            "avg": sum(vals) / n,
            "p50": vals[int(n * 0.50)],
            "p95": vals[min(n - 1, int(n * 0.95))],
            "p99": vals[min(n - 1, int(n * 0.99))],
        }
    return out


def parse_jetsam_ips(text: str) -> dict[str, Any]:
    """Parse an Apple tvOS/iOS JetsamEvent-*.ips JSON report (header line + body JSON)."""
    lines = text.splitlines()
    body = text
    if lines and lines[0].lstrip().startswith("{") and len(lines) > 1 and lines[1].lstrip().startswith("{"):
        body = "\n".join(lines[1:])
    data = json.loads(body)
    page_size = int(data.get("pageSize", 16384))
    processes = data.get("processes", [])
    killed = []
    top = []
    for p in processes:
        rpages = int(p.get("rpages", 0))
        mb = round(rpages * page_size / (1024 * 1024), 1)
        reason = p.get("reason") or ""
        entry = {
            "name": p.get("name", "unknown"),
            "pid": p.get("pid"),
            "footprint_mb": mb,
            "reason": reason,
            "states": p.get("states", []),
        }
        top.append(entry)
        if reason:
            killed.append(entry)
    top.sort(key=lambda x: x["footprint_mb"], reverse=True)
    return {
        "product": data.get("product", "unknown"),
        "build": data.get("build", "unknown"),
        "page_size": page_size,
        "memory_status": data.get("memoryStatus", {}),
        "killed": killed,
        "top_processes": top[:10],
    }
