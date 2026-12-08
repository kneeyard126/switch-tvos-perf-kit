---
name: switch-tvos-perf-kit
description: Optimize Nintendo Switch-to-Apple-Silicon / Apple TV 4K (tvOS 2.04 GiB Jetsam cap, A15 no-BC GPU) Metal ports using GPU BC-to-ASTC 4x4 hardware transcoding, idle packaged-texture eviction, sparse-file guest RAM, allocator right-sizing, and empirical A/B profiling.
---

# Switch-to-Apple-Silicon & tvOS Metal Performance / Memory Optimization Skill

Use this skill when diagnosing or optimizing high memory usage (`JetsamEvent` `per-process-limit` kills near Apple TV 4K's `~2.04 GiB` cap), GPU texture bloat on no-BC Apple GPUs (A15/A16), or frame pacing / GPU pass bottlenecks on Switch-to-Metal ports.

## Core Principles

1. **Measure tvOS-equivalent footprint before changing code**:
   - Never confuse macOS resident RAM with tvOS `physFootprint`.
   - Simulate Apple TV 4K A15 accurately on Mac using `DM_TEST_NO_BC=1 DM_GUEST_FILE=1 DM_OPMODE=0 DM_NVN_ALLOCPROF=1 DM_NVN_GPUPROF=every:900`.
   - Parse logs and `JetsamEvent-*.ips` crash files with `switch-perf-kit analyze-log` and `switch-perf-kit analyze-jetsam`.
2. **Apply the 7 Universal Pillars in priority order**:
   - **Pillar 1 — Hardware BC1/2/3 (GPU) & BC7 (CPU) → ASTC 4×4 Transcoding (`DM_BC_ASTC=1`)**: Cuts RGBA BC VRAM and sampling bandwidth by **75% (4×)** vs uncompressed RGBA8 with **zero mip dropping** and **no `MTLTextureUsageShaderWrite`**.
     - *Guardrails*: Only transcode storage-backed packaged textures (never uninitialized GPU-only cubemaps, whose all-zero bytes decode as ASTC magenta!), never transcode `snorm` (`BC4_S`, `BC5_S`), `BC6H`, or 3D textures, register `{ASTC_4x4_LDR, ASTC_4x4_sRGB}` as a free sRGB view pair, prevent ASTC `CEM=8/12` blue-contraction via unquantized RGB sum swap (`C=22`), and block `mirror_readback()` from writing ASTC bytes into guest BC storage.
   - **Pillar 2 — Budget-Driven Idle Packaged-Texture Eviction + `spare` Reclamation (`DM_NVN_TEX_BUDGET_MB=384`)**: Evict LRU read-only packaged textures whose canonical bytes live in `DM_GUEST_FILE`, drop descriptor & `vc` views so parent allocations actually free, protect bindless-pool (`pinned`) and GPU-written (`gpu_wr`) textures, and release immediately on suspend (`mtl_drain`).
   - **Pillar 3 — Sparse-File Guest RAM (`DM_GUEST_FILE=1`)**: Maps 3.2 GiB guest heap over an unlinked sparse file in `Library/Caches` (`F_PUNCHHOLE + MADV_DONTNEED`) so guest RAM stays outside `physFootprint`.
   - **Pillar 4 — Command Allocator Right-Sizing (`ALLOC_MAX`)**: Keep `MTL4CommandAllocator` pool tight (`8–36` instead of `96`); every extra allocator permanently wires `~3–10 MiB` of `physFootprint`.
   - **Pillar 5 — Present-Pass Width Cap (`DM_PRESENT_MAX_WIDTH=1280`)**: Eliminates 4K spatial upscaling overhead on tvOS (`6–14×` faster present GPU pass).
   - **Pillar 6 — Residency & Pool Aging (`DM_NVN_POOL_UNWIRE=1`, `DM_NVN_UPLOAD_IDLE=180`)**: Reclaim one-shot asset pools and upload staging blocks after level loads settle; cap static fill-buffer caches with bounded LRU + fence-deferred release.
   - **Pillar 7 — Empirical A/B Verification**: Always A/B test `DM_NVN_BARRIER=game`, `DM_RENDER_SCALE`, and `DM_BC_MAX_DIM` on real gameplay routes, inspect rendered screenshots, and run `switch-perf-kit ab-compare`.

## Quick Commands

```bash
# 1. Analyze a runtime log + frames.tsv
switch-perf-kit analyze-log game.log --tsv frames.tsv --start-frame 3300

# 2. Parse an Apple TV Jetsam crash report
switch-perf-kit analyze-jetsam JetsamEvent-*.ips

# 3. Estimate BC->ASTC 4x4 VRAM savings & recommended tvOS env
switch-perf-kit budget --device appletv-4k-a15 --bc1 40 --bc23 60 --bc7 30

# 4. Generate a Before vs After Markdown comparison table
switch-perf-kit ab-compare --before-log before.log --after-log after.log --before-tsv before.tsv --after-tsv after.tsv --start-frame 3300
```
