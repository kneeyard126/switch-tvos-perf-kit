"""Texture memory & Jetsam budget calculator for Switch -> Apple Silicon / tvOS ports."""
from __future__ import annotations

from dataclasses import dataclass

# Bytes per 4x4 block (16 pixels) for Switch NVN BC formats vs Apple GPU representations
BC_FORMATS: dict[str, dict[str, float | bool | str]] = {
    "BC1":   {"bc_bpb": 8,  "rgba_bpp": 4, "astc4x4_bpb": 16, "astc_safe": True,  "notes": "8x bloat as RGBA8; 4x smaller as ASTC 4x4"},
    "BC2":   {"bc_bpb": 16, "rgba_bpp": 4, "astc4x4_bpb": 16, "astc_safe": True,  "notes": "4x bloat as RGBA8; 1:1 block parity with ASTC 4x4"},
    "BC3":   {"bc_bpb": 16, "rgba_bpp": 4, "astc4x4_bpb": 16, "astc_safe": True,  "notes": "4x bloat as RGBA8; 1:1 block parity with ASTC 4x4"},
    "BC4_U": {"bc_bpb": 8,  "rgba_bpp": 1, "astc4x4_bpb": 16, "astc_safe": False, "notes": "Keep R8Unorm (already 1 B/px, exact)"},
    "BC4_S": {"bc_bpb": 8,  "rgba_bpp": 1, "astc4x4_bpb": 16, "astc_safe": False, "notes": "Keep R8Snorm (signed, do not transcode to ASTC LDR)"},
    "BC5_U": {"bc_bpb": 16, "rgba_bpp": 2, "astc4x4_bpb": 16, "astc_safe": False, "notes": "Keep RG8Unorm for full normal-map precision"},
    "BC5_S": {"bc_bpb": 16, "rgba_bpp": 2, "astc4x4_bpb": 16, "astc_safe": False, "notes": "Keep RG8Snorm (signed normal map)"},
    "BC6H":  {"bc_bpb": 16, "rgba_bpp": 8, "astc4x4_bpb": 16, "astc_safe": False, "notes": "HDR half-float -> keep RGBA16Float"},
    "BC7":   {"bc_bpb": 16, "rgba_bpp": 4, "astc4x4_bpb": 16, "astc_safe": True,  "notes": "4x bloat as RGBA8; 4x smaller as ASTC 4x4"},
}

DEVICE_PROFILES: dict[str, dict[str, int | str]] = {
    "appletv-4k-a15": {
        "label": "Apple TV 4K (3rd Gen, A15, 4 GB RAM)",
        "jetsam_cap_mb": 2048,
        "safe_target_mb": 1550,
        "has_bc_hw": 0,
        "recommended_alloc_max": 8,
        "recommended_present_max_width": 1280,
        "recommended_tex_budget_mb": 384,
        "recommended_pool_age_every": 150,
        "recommended_pool_age_idle": 90,
        "recommended_upload_idle": 180,
    },
    "iphone-a15-a16": {
        "label": "iPhone 13/14 (A15/A16, 4-6 GB RAM, no BC)",
        "jetsam_cap_mb": 2800,
        "safe_target_mb": 2100,
        "has_bc_hw": 0,
        "recommended_alloc_max": 16,
        "recommended_present_max_width": 1280,
        "recommended_tex_budget_mb": 512,
        "recommended_pool_age_every": 180,
        "recommended_pool_age_idle": 90,
        "recommended_upload_idle": 180,
    },
    "apple-silicon-bc": {
        "label": "Apple Silicon Mac / A17 Pro+ / M-series iPad (Native BC)",
        "jetsam_cap_mb": 6144,
        "safe_target_mb": 4500,
        "has_bc_hw": 1,
        "recommended_alloc_max": 16,
        "recommended_present_max_width": 0,
        "recommended_tex_budget_mb": 0,
        "recommended_pool_age_every": 300,
        "recommended_pool_age_idle": 150,
        "recommended_upload_idle": 300,
    },
}


@dataclass
class TextureBudgetEstimate:
    native_bc_mb: float
    unpacked_rgba_mb: float
    astc4x4_mb: float
    saved_vs_rgba_mb: float
    reduction_pct: float


def estimate_texture_footprint(
    bc1_mb: float = 0.0,
    bc23_mb: float = 0.0,
    bc7_mb: float = 0.0,
    bc4_mb: float = 0.0,
    bc5_mb: float = 0.0,
) -> TextureBudgetEstimate:
    """Given Switch native compressed BC working-set sizes in MB, compute no-BC RGBA8 vs ASTC 4x4 VRAM."""
    native = bc1_mb + bc23_mb + bc7_mb + bc4_mb + bc5_mb
    # Unpacked multipliers on no-BC GPU: BC1=8x, BC2/3=4x, BC7=4x, BC4=2x, BC5=2x
    rgba = bc1_mb * 8.0 + bc23_mb * 4.0 + bc7_mb * 4.0 + bc4_mb * 2.0 + bc5_mb * 2.0
    # ASTC 4x4 (16 B/block): BC1=2x native (4x smaller than RGBA8), BC2/3/7=1x native (4x smaller than RGBA8), BC4/5 stay R8/RG8
    astc = bc1_mb * 2.0 + bc23_mb * 1.0 + bc7_mb * 1.0 + bc4_mb * 2.0 + bc5_mb * 2.0
    saved = max(0.0, rgba - astc)
    pct = (saved / rgba * 100.0) if rgba > 0 else 0.0
    return TextureBudgetEstimate(
        native_bc_mb=round(native, 1),
        unpacked_rgba_mb=round(rgba, 1),
        astc4x4_mb=round(astc, 1),
        saved_vs_rgba_mb=round(saved, 1),
        reduction_pct=round(pct, 1),
    )


def recommend_env_profile(device: str) -> dict[str, str]:
    if device not in DEVICE_PROFILES:
        raise ValueError(f"Unknown device profile {device!r}; choose from {sorted(DEVICE_PROFILES)}")
    p = DEVICE_PROFILES[device]
    env = {
        "DM_GUEST_FILE": "1" if p["jetsam_cap_mb"] <= 3000 else "0",
        "DM_BC_ASTC": "1" if not p["has_bc_hw"] else "0",
        "DM_NVN_POOL_UNWIRE": "1" if p["jetsam_cap_mb"] <= 3000 else "0",
        "DM_NVN_POOL_AGE_EVERY": str(p["recommended_pool_age_every"]),
        "DM_NVN_POOL_AGE_IDLE": str(p["recommended_pool_age_idle"]),
        "DM_NVN_UPLOAD_IDLE": str(p["recommended_upload_idle"]),
        "DM_NVN_TEX_BUDGET_MB": str(p["recommended_tex_budget_mb"]),
    }
    if p["recommended_present_max_width"]:
        env["DM_PRESENT_MAX_WIDTH"] = str(p["recommended_present_max_width"])
    return env
