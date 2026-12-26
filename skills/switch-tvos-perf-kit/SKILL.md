---
name: switch-tvos-perf-kit
description: Optimize Switch-to-Apple-Silicon / Apple TV 4K (tvOS 2.04 GiB Jetsam cap, A15 no-BC GPU) Metal & Vulkan-on-Metal ports using v2.0 10-pillar engineering: Full-Mode GPU BC1-7 to ASTC 4x4, GPU BC4/5 to EAC R11/RG11 normal-map compression, idle packaged-texture eviction, sparse-file guest RAM, tvOS DM_RT=0 / DM_FPS=60 pacing, Siri Remote + One-Hand Assist input, and multi-game fleet profiling.
---

# Switch-to-Apple-Silicon & tvOS Metal / Vulkan Performance & Memory Skill (v2.0 — 10 Pillars)

Use this skill when diagnosing or optimizing high memory usage (`JetsamEvent` `per-process-limit` kills near Apple TV 4K's `~2.04 GiB` cap), GPU texture bloat on no-BC Apple GPUs (A15/A16), 30 Hz VSync half-rate drops, Siri Remote / one-hand accessibility input, or multi-game fleet readiness.

See [../../docs/PLAYBOOK.md](../../docs/PLAYBOOK.md) (English) and [../../docs/PLAYBOOK.zh-CN.md](../../docs/PLAYBOOK.zh-CN.md) (简体中文) for full architectural details and [../../reference/bc_to_astc_eac_v2.metal](../../reference/bc_to_astc_eac_v2.metal) for the complete GPU compute shaders.

## The 10 Universal Pillars (Apply in Priority Order)

1. **Pillar 1 — Full-Mode GPU BC1/2/3/7 → Hardware ASTC 4×4 (`DM_BC_ASTC=1`)**: Closed-form `bc_to_astc` (BC1–3) + full 8-mode GPU `bc7_to_astc` (`BlockMode 0x053` 3-bit/8-level opaque + `0x442` dual-plane translucent) into staging buffers + `copyFromBuffer:toTexture:` blit (cuts RGBA8 VRAM/bandwidth by **4×**, zero mip drop, no `ShaderWrite`). Guard against blue-contraction (`C=22` unquantized RGB swap), uninitialized GPU-only cubemaps (all-zero ASTC = magenta), `BC6H` HDR, and `mirror_readback()` ASTC→BC corruption.
2. **Pillar 2 — Closed-Form GPU BC4/BC5 → Hardware EAC R11/RG11 (`DM_BC_EAC=1`)**: `bc45_to_eac` transcodes Unorm & Snorm masks/normal maps to `MTLPixelFormatEAC_{R11,RG11}{Unorm,Snorm}` (4 / 8 bpp, **2× smaller** than `R8`/`RG8` at **11-bit** hardware precision; column-major 48-bit indices, `-127` snorm base clamp, big-endian 64-bit EAC words).
3. **Pillar 3 — Unified Vulkan-on-Metal (`hle_vk`) Hardware Compression**: Route `VK_FORMAT_BC1..BC7` buffer-to-image uploads on no-BC Apple GPUs through the same GPU ASTC/EAC compute + blit pipeline.
4. **Pillar 4 — Budget-Driven Idle Packaged-Texture Eviction (`DM_NVN_TEX_BUDGET_MB=384`)**: Evict LRU read-only packaged textures backed by `DM_GUEST_FILE`, clearing descriptor & view-cache references; protect `gpu_wr` and `pinned` bindless pools.
5. **Pillar 5 — Sparse-File Guest RAM (`DM_GUEST_FILE=1`)**: Back guest heap with an unlinked sparse file (`F_PUNCHHOLE + MADV_DONTNEED`) outside tvOS `physFootprint`.
6. **Pillar 6 — Command Allocator Right-Sizing (`ALLOC_MAX`)**: Cap `MTL4CommandAllocator` pool to `8–36` (`~3–10 MiB` wired savings per allocator).
7. **Pillar 7 — Present-Pass Width Cap (`DM_PRESENT_MAX_WIDTH=1280`) & Encoder Fusion (`DM_NVN_FUSE=1`)**: Delegate 4K upscaling to tvOS compositor (`6–14×` faster present pass) and fuse back-to-back encoders.
8. **Pillar 8 — Pool Unwiring & Upload Staging Reclaim (`DM_NVN_POOL_UNWIRE=1`, `DM_NVN_UPLOAD_IDLE=180`)**: Reclaim one-shot loading pools and transient staging buffers post-load.
9. **Pillar 9 — tvOS `DM_RT=0` P-Core Scheduling & `DM_FPS=60` Anti-30Hz-Throttle**: Use cooperative `USER_INTERACTIVE` P-core scheduling (`DM_RT=0`) so dual-P-core A15 never starves Metal/audio threads, and explicitly lock 60 Hz display pacing (`DM_FPS=60`).
10. **Pillar 10 — Siri Remote `GCMicroGamepad` (`DM_SIRI_REMOTE=1`) & `TCP_NODELAY` One-Hand Assist**: Enable `allowsRotation = YES`, relative D-pad analog steering, chord/double-tap `L+R` applet pulse, `TCP_NODELAY` companion sockets, and sticky `Auto-A` / `Auto-Run` / `L+R` / `SL+SR` assist buttons.

## Quick Commands

```bash
# 1. Estimate v1 (ASTC) vs v2 (GPU ASTC + EAC R11/RG11) VRAM budget & tvOS env
switch-perf-kit budget --device appletv-4k-a15 --bc1 40 --bc23 60 --bc7 30 --bc4 20 --bc5 35

# 2. Analyze single title runtime log + frames.tsv (includes 30Hz throttle check)
switch-perf-kit analyze-log game.log --tsv frames.tsv --start-frame 3300

# 3. Multi-game fleet comparison table or JSON report
switch-perf-kit fleet --entry "TitleA=a.log:a.tsv" --entry "TitleB=b.log" --device appletv-4k-a15 --json

# 4. Parse Apple TV Jetsam crash report & run Before/After A/B diff
switch-perf-kit analyze-jetsam JetsamEvent-*.ips
switch-perf-kit ab-compare --before-log before.log --after-log after.log --before-tsv before.tsv --after-tsv after.tsv --json
```
