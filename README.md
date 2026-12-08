# switch-tvos-perf-kit

**[English](README.md) | [简体中文](README.zh-CN.md)**

Universal performance & memory optimization toolkit, **GPU BC → ASTC 4×4 hardware compression transcoder reference**, diagnostic CLI, and Agent Skill for **Nintendo Switch-to-Apple-Silicon / Apple TV 4K (tvOS `~2.04 GiB` Jetsam cap)** Metal ports.

> **Companion storage tool:** Need to reclaim hidden Apple TV `CacheDelete` space before installing large Switch ports? See [kneeyard126/appletv-cache-reclaim](https://github.com/kneeyard126/appletv-cache-reclaim).

---

## Why This Exists

Porting modern 4 GB Nintendo Switch games to Apple TV 4K (3rd Gen, A15 Bionic, 4 GB RAM) and A15/A16 iPhones hits two structural walls:

1. **tvOS `~2.04 GiB` Jetsam hard cap**: `com.apple.developer.kernel.increased-memory-limit` is not supported on tvOS. Crossing `~2,048 MiB` `physFootprint` triggers an immediate `per-process-limit` kill.
2. **No hardware BC1–BC7 textures on A15/A16 GPUs**: Unpacking Switch BC1–BC7 textures into uncompressed `RGBA8` inflates texture VRAM and GPU texture fetch bandwidth by **4× to 8×** (`600–1,000+ MB` of pure bloat).

This kit packages the **7 universal, engine-level optimization pillars** — headlined by a **closed-form Metal compute BC1/2/3 → ASTC 4×4 hardware transcoder (`reverse_bits()`, zero search overhead)** and **budget-driven idle packaged-texture eviction** — along with a zero-dependency Python 3 diagnostic CLI and an AI Agent Skill.

---

## Verified Real-World Impact

### Case Study 1 — Heavy Racing Title (`v4.0.1`, A15 `no_bc=1` + `DM_GUEST_FILE=1` 4,800-frame race simulation)

| Metric | Before (Unpacked RGBA8) | After (BC→ASTC 4×4 + Pool Unwire + Budget) | Delta |
|---|---:|---:|---:|
| **Resident GPU Objects (wired VRAM)** | `1,346 MB` (`1,488 MB` peak) | **`620 MB`** | **`-53.9%` (`-726 MB`)** |
| **Non-RT RGBA8/sRGB Texture Bloat** | `648 MB` (419 textures) | **`0 MB` RGBA8 → `165 MB` ASTC 4×4** | **`-74.5%` (full native mips!)** |
| **Peak / Steady GPU Allocated** | `1,850 MB` / `1,708 MB` | **`1,401 MB` / `1,239 MB`** | **`-24.3%` / `-27.5%`** |
| **Resident Memory Pools** | `342 MB` (408 pools) | **`83 MB`** (99 pools) | **`-75.7%` (`-259 MB`)** |
| **Race GPU `p95` / Frame `p99`** | `6.081 ms` / `18.178 ms` | **`5.572 ms` / `17.706 ms`** (locked 60 fps) | **`-8.4%` GPU p95** |

### Case Study 2 — Live Apple TV 4K (3rd Gen, A15) Deployments

- **Party Board Title (Jetsam crash at `2,123 MiB`)**: Right-sizing `MTL4CommandAllocator` (`ALLOC_MAX 96 → 36`), capping present width (`DM_PRESENT_MAX_WIDTH=1280`), and tightening pool/upload aging cut live `physFootprint` from **`1,532–1,589 MiB → 1,053 MiB`** (`1,044 MiB` headroom), dropped present GPU `p50` by **6×**, and eliminated Jetsam crashes over 11,700+ frames at locked 60.0 fps.
- **3D Platformer**: `DM_PRESENT_MAX_WIDTH=1280` cut present GPU `p50` by **14.5×** (`2.784 ms → 0.191 ms`) and lowered live `physFootprint` from **`852–889 MiB → 734.5 MiB`**.

---

## What's Included

| Component | Path | Purpose |
|---|---|---|
| **Diagnostic & Budget CLI** | [`src/switch_perf_kit/`](src/switch_perf_kit/) | Zero-dependency Python 3 CLI: `analyze-log`, `analyze-jetsam`, `ab-compare`, `budget` |
| **GPU BC → ASTC 4×4 Shader** | [`reference/bc_to_astc4x4.metal`](reference/bc_to_astc4x4.metal) | Standalone MIT-licensed Metal compute kernel for BC1/BC2/BC3 → ASTC 4×4 hardware transcoding |
| **7-Pillar Playbook** | [`reference/PLAYBOOK.md`](reference/PLAYBOOK.md) / [`PLAYBOOK.zh-CN.md`](reference/PLAYBOOK.zh-CN.md) | Complete engineering guide & guardrails (blue-contraction swap, cubemap safety, eviction invariants) |
| **AI Agent Skill** | [`SKILL.md`](SKILL.md) / [`skills/switch-tvos-perf-kit/SKILL.md`](skills/switch-tvos-perf-kit/SKILL.md) | Drop-in skill for Antigravity, Claude Code, and Codex |
| **Offline Unit Tests** | [`tests/test_perf_kit.py`](tests/test_perf_kit.py) | Verifies parsers, Jetsam forensics, ASTC range-47 `C=22` math, and CLI end-to-end |

---

## Quick Start

```bash
# Install locally (Python 3.9+, zero third-party dependencies)
pip install -e .

# 1. Estimate BC -> ASTC 4x4 VRAM savings & recommended Apple TV 4K env profile
switch-perf-kit budget --device appletv-4k-a15 --bc1 40 --bc23 60 --bc7 30 --bc4 20 --bc5 35

# 2. Analyze a runtime Metal/NVN log + frame timing TSV
switch-perf-kit analyze-log game.log --tsv frames.tsv --start-frame 3300

# 3. Parse an Apple TV / iOS JetsamEvent-*.ips crash report
switch-perf-kit analyze-jetsam JetsamEvent-2026-12-04.ips

# 4. Generate a Markdown Before vs After comparison table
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
