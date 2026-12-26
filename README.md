# switch-tvos-perf-kit

<p align="center">
  <strong>English</strong> | <a href="./README.zh-CN.md">简体中文</a>
</p>

[![Version](https://img.shields.io/badge/Version-2.0.0-blue.svg)](./pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](./LICENSE)
[![Python](https://img.shields.io/badge/Python-3.9%2B%20%7C%20Zero%20Deps-brightgreen.svg)](#quick-start)
[![Agent Skill](https://img.shields.io/badge/Agent%20Skill-Antigravity%20%7C%20Claude%20Code%20%7C%20Codex-purple.svg)](#whats-included)

Universal **v2.0** performance & memory optimization toolkit, **Full-Mode GPU BC1–BC7 → ASTC 4×4 & EAC R11/RG11 hardware compression transcoder shaders**, multi-game **Fleet Diagnostic CLI**, **10-Pillar Playbook**, and **Agent Skill** for **Switch-to-Apple-Silicon / Apple TV 4K (tvOS `~2.04 GiB` Jetsam cap)** Metal & Vulkan-on-Metal ports.

> **Companion storage tool:** Need to reclaim 20+ GB of hidden Apple TV `CacheDelete` space before installing large ports? See [kneeyard126/appletv-cache-reclaim](https://github.com/kneeyard126/appletv-cache-reclaim).

---

## What's New in v2.0 (10 Pillars)

1. **Full-Mode (`0..7`) GPU `BC7 → ASTC 4×4` (`bc7_to_astc`)**: Moves all 8 Khronos/D3D11 BC7 modes (`0..7` + reserved mode `8` safety guard) onto the GPU (`BlockMode 0x053` 3-bit/8-level opaque + `0x442` dual-plane translucent), eliminating CPU BC7 upload stalls.
2. **Closed-Form GPU `BC4/BC5 → Hardware EAC R11/RG11` (`bc45_to_eac`)**: Transcodes Unorm & Snorm single/dual-channel and tangent-space normal maps directly into `MTLPixelFormatEAC_R11{Unorm,Snorm}` (4 bpp) and `EAC_RG11{Unorm,Snorm}` (8 bpp) — **2× smaller** than `R8`/`RG8` with native **11-bit** precision.
3. **Unified Vulkan-on-Metal (`hle_vk`) Hardware Compression**: Extends the same private-staging GPU compute transcode + blit architecture to `VK_FORMAT_BC1..BC7` titles.
4. **tvOS `DM_RT=0` P-Core Scheduling & `DM_FPS=60` Anti-30Hz-Throttle**: Prevents Mach real-time thread contention on dual-P-core A15 and eliminates 30 Hz VSync half-rate drops.
5. **Siri Remote `GCMicroGamepad` + `TCP_NODELAY` One-Hand Accessibility Assist**: Native Siri Remote rotation/stick/chord `L+R` applet support plus companion sticky `Auto-A`, `Auto-Run`, and `L+R`/`SL+SR` macros.
6. **Multi-Game Fleet Analyzer (`switch-perf-kit fleet` / `--fleet` + `--json`)**: Side-by-side Markdown comparison tables and machine-readable JSON health reports across an entire game fleet.

---

## Why This Exists

Porting modern 4 GB console titles to Apple TV 4K (3rd Gen, A15 Bionic, 4 GB RAM) and A15/A16 iPhones hits two hard walls:

1. **tvOS `~2.04 GiB` Jetsam hard cap**: `com.apple.developer.kernel.increased-memory-limit` is unsupported on tvOS. Crossing `~2,048 MiB` `physFootprint` triggers an immediate `per-process-limit` kill.
2. **No hardware BC1–BC7 textures on A15/A16 GPUs**: Unpacking BC1–BC7 textures into uncompressed `RGBA8` / `RG8` inflates texture VRAM and GPU texture fetch bandwidth by **2× to 8×** (`600–1,000+ MB` of pure bloat).

---

## Verified Real-World Impact

### Case Study 1 — Heavy Racing Title (A15 `no_bc=1` + `DM_GUEST_FILE=1`, 4,800-frame race simulation)

| Metric | Before (Unpacked RGBA8/RG8) | After (GPU BC→ASTC/EAC + Pool Unwire + Budget) | Delta |
|---|---:|---:|---:|
| **Resident GPU Objects (wired VRAM)** | `1,346 MB` (`1,488 MB` peak) | **`620 MB`** | **`-53.9%` (`-726 MB`)** |
| **Non-RT RGBA8/sRGB Texture Bloat** | `648 MB` (419 textures) | **`0 MB` RGBA8 → `165 MB` ASTC 4×4** | **`-74.5%` (full native mips!)** |
| **Peak / Steady GPU Allocated** | `1,850 MB` / `1,708 MB` | **`1,401 MB` / `1,239 MB`** | **`-24.3%` / `-27.5%`** |
| **Resident Memory Pools** | `342 MB` (408 pools) | **`83 MB`** (99 pools) | **`-75.7%` (`-259 MB`)** |
| **Race GPU `p95` / Frame `p99`** | `6.081 ms` / `18.178 ms` | **`5.572 ms` / `17.706 ms`** (locked 60 fps) | **`-8.4%` GPU p95** |

### Case Study 2 — Live Apple TV 4K (3rd Gen, A15) Fleet Deployments

- **Party Board Title (previously Jetsam-killed at `2,123 MiB`)**: Right-sizing `MTL4CommandAllocator` (`ALLOC_MAX 96 → 36`), `DM_PRESENT_MAX_WIDTH=1280`, `DM_RT=0`, `DM_FPS=60`, and tight pool aging lowered live `physFootprint` from **`1,589 MiB → 1,053 MiB`** (`+995 MiB` headroom), cut present GPU `p50` by **6×**, and locked 60.0 fps over 11,700+ frames.
- **3D Platformer**: `DM_PRESENT_MAX_WIDTH=1280` cut present GPU `p50` by **14.5×** (`2.784 ms → 0.191 ms`) and lowered live `physFootprint` from **`889 MiB → 734.5 MiB`**.

---

## What's Included

| Component | Path | Purpose |
|---|---|---|
| **Diagnostic, Budget & Fleet CLI** | [`src/switch_perf_kit/`](src/switch_perf_kit/) | Zero-dependency Python 3 CLI: `analyze-log`, `analyze-jetsam`, `ab-compare`, `budget`, `fleet` (`--fleet` / `--json`) |
| **v2 GPU BC1–7 → ASTC 4×4 & EAC Shader** | [`reference/bc_to_astc_eac_v2.metal`](reference/bc_to_astc_eac_v2.metal) | Full-mode GPU `bc_to_astc` (BC1–3), `bc7_to_astc` (Modes 0–7), and `bc45_to_eac` (EAC R11/RG11 Unorm/Snorm) |
| **v1 Classic BC1–3 → ASTC 4×4 Shader** | [`reference/bc_to_astc4x4.metal`](reference/bc_to_astc4x4.metal) | Backward-compatible compact BC1/BC2/BC3 → ASTC 4×4 kernel |
| **10-Pillar Playbook (EN / 中文)** | [`docs/PLAYBOOK.md`](docs/PLAYBOOK.md) / [`docs/PLAYBOOK.zh-CN.md`](docs/PLAYBOOK.zh-CN.md) | Full v2.0 engineering architecture & guardrails (also mirrored in `reference/`) |
| **AI Agent Skill** | [`SKILL.md`](SKILL.md) / [`skills/switch-tvos-perf-kit/SKILL.md`](skills/switch-tvos-perf-kit/SKILL.md) | Drop-in v2.0 skill for Antigravity, Claude Code, and Codex |
| **Offline Unit Tests** | [`tests/test_perf_kit.py`](tests/test_perf_kit.py) | 25+ offline tests covering parsers, fleet analysis, EAC/BC7/ASTC math, and Metal compilation |

---

## Quick Start

```bash
# Install locally (Python 3.9+, zero third-party dependencies)
pip install -e .

# 1. Estimate v1 (ASTC) vs v2 (GPU ASTC + EAC R11/RG11) VRAM savings & tvOS env profile
switch-perf-kit budget --device appletv-4k-a15 --bc1 40 --bc23 60 --bc7 30 --bc4 20 --bc5 35

# 2. Analyze a single runtime Metal/NVN/Vulkan log + frame timing TSV
switch-perf-kit analyze-log game.log --tsv frames.tsv --start-frame 3300

# 3. Generate a Multi-Game Fleet comparison table (or --json report)
switch-perf-kit fleet \
  --entry "RacingTitle=racing.log:racing_frames.tsv" \
  --entry "PartyBoard=party.log:party_frames.tsv" \
  --entry "Platformer3D=platformer.log" \
  --device appletv-4k-a15

#    (Or via --fleet shorthand + --json)
switch-perf-kit --fleet "RacingTitle=racing.log:racing_frames.tsv" --fleet "PartyBoard=party.log" --json

# 4. Parse an Apple TV / iOS JetsamEvent-*.ips crash report
switch-perf-kit analyze-jetsam JetsamEvent-2026-12-04.ips

# 5. Generate a Before vs After Markdown or JSON comparison
switch-perf-kit ab-compare \
  --before-log before.log --after-log after.log \
  --before-tsv before.tsv --after-tsv after.tsv \
  --start-frame 3300
```

---

## Running Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

---

## Scope & Compliance

This repository contains **only original engineering tools, reference shaders, documentation, and unit tests**. It contains **no game files, ROMs, decryption keys, firmware, or copyrighted assets**.

## License

[MIT](LICENSE)
