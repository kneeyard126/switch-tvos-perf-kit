"""Offline unit tests for switch-tvos-perf-kit (zero external deps, no device required)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from switch_perf_kit.astc_budget import (
    BC_FORMATS,
    DEVICE_PROFILES,
    estimate_texture_footprint,
    recommend_env_profile,
)
from switch_perf_kit.parsers import parse_frames_tsv, parse_jetsam_ips, parse_runtime_log

SAMPLE_LOG_BEFORE = """
[dm] [nvn-mtl] memory up to frame 3300: resident 2589 MB, GPU allocated 1850 MB, deferred-release queue 16, residency set 1553, serial objects 1580, memory pools 1665 (resident 406, 296 of 632 MB; peak 1665 / tracking table capacity 262144; freed but alive 0, 0 MB), shared textures 301 (0 of them unreferenced; evicted with pools 158, on storage takeover 25 in total), texture re-uploads 0 in total, per-frame arena blocks created 1 in total, finalized textures still referenced 512 (small table, 7694 put in total); headroom to the system memory limit none
[dm] [nvn-mtl] GPU allocated by kind: 1850 MB in all, 1553 resident objects 1488 MB (not resident 361 MB); readbacks not landed 0, 0 MB; textures format 71 type 2 storage 2: 314, 369 MB; buffers storage 0: 418, 342 MB; textures format 70 type 2 storage 2: 42, 263 MB; buffers storage 2: 6, 168 MB
[dm] [nvn-mtl] [gpuprof] frame 4500: render 3.17 ms, compute / copy 0.00 ms over 60 encoders (40 render passes, attachments load 76.9 MB store 70.6 MB), first start to last end 3.95 ms
"""

SAMPLE_LOG_AFTER = """
[dm] [nvn-mtl] memory up to frame 4200: resident 1650 MB, GPU allocated 980 MB, deferred-release queue 8, residency set 900, serial objects 1735, memory pools 1637 (resident 120, 82 of 628 MB; peak 1637 / tracking table capacity 262144; freed but alive 0, 0 MB), shared textures 318 (23 of them unreferenced; evicted with pools 158, on storage takeover 26 in total), texture re-uploads 0 in total, per-frame arena blocks created 1 in total, finalized textures still referenced 512 (small table, 8319 put in total); headroom to the system memory limit 1050 MB
[dm] [nvn-mtl] BC->ASTC / tex_age stats: ASTC transcoded 345 GPU + 7 CPU (~478 MB saved vs RGBA8); pkg evicted 42 (110 MB), re-uploaded 0, idle spares reclaimed 3
[dm] [nvn-mtl] GPU allocated by kind: 980 MB in all, 900 resident objects 620 MB (not resident 360 MB); readbacks not landed 0, 0 MB; textures format 186 type 2 storage 2: 295, 99 MB; textures format 204 type 2 storage 2: 46, 67 MB; buffers storage 0: 120, 82 MB
[dm] [nvn-mtl] [gpuprof] frame 4500: render 2.40 ms, compute / copy 0.00 ms over 60 encoders (40 render passes, attachments load 76.9 MB store 70.6 MB), first start to last end 3.10 ms
"""

SAMPLE_JETSAM = (
    '{"bug_type":"298","os_version":"Apple TVOS 26.2"}\n'
    + json.dumps(
        {
            "product": "AppleTV14,1",
            "build": "23K54",
            "pageSize": 16384,
            "memoryStatus": {"memoryPages": {"free": 4000}},
            "processes": [
                {"name": "GamePort", "pid": 412, "rpages": 135872, "reason": "per-process-limit", "states": ["frontmost"]},
                {"name": "PineBoard", "pid": 55, "rpages": 12000, "states": ["daemon"]},
            ],
        }
    )
)


class TestParsers(unittest.TestCase):
    def test_runtime_log_before_recommendations(self):
        an = parse_runtime_log(SAMPLE_LOG_BEFORE)
        self.assertEqual(an.peak_gpu_mb, 1850)
        self.assertEqual(an.steady_resident_mb, 2589)
        self.assertEqual(an.decompressed_rgba_mb, 632)
        self.assertEqual(len(an.gpuprof), 1)
        self.assertEqual(an.gpuprof[0].render_passes, 40)
        joined = "\n".join(an.recommendations)
        self.assertIn("DM_BC_ASTC=1", joined)
        self.assertIn("DM_NVN_POOL_UNWIRE=1", joined)
        self.assertIn("DM_NVN_BARRIER=game", joined)

    def test_runtime_log_after_astc_stats(self):
        an = parse_runtime_log(SAMPLE_LOG_AFTER)
        self.assertEqual(an.peak_gpu_mb, 980)
        self.assertEqual(an.astc_gpu_count, 345)
        self.assertEqual(an.astc_cpu_count, 7)
        self.assertEqual(an.astc_saved_mb, 478)
        self.assertEqual(an.pkg_evicted_count, 42)
        self.assertEqual(an.pkg_evicted_mb, 110)
        self.assertEqual(an.spare_reclaimed, 3)
        self.assertEqual(an.decompressed_rgba_mb, 0)

    def test_jetsam_parser(self):
        rep = parse_jetsam_ips(SAMPLE_JETSAM)
        self.assertEqual(rep["product"], "AppleTV14,1")
        self.assertEqual(len(rep["killed"]), 1)
        self.assertEqual(rep["killed"][0]["name"], "GamePort")
        self.assertAlmostEqual(rep["killed"][0]["footprint_mb"], 2123.0, places=1)
        self.assertEqual(rep["killed"][0]["reason"], "per-process-limit")

    def test_frames_tsv_percentiles(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "frames.tsv"
            lines = ["frame\tname\tvalue"]
            for f in range(1, 101):
                lines.append(f"{f}\t@gpu_ms\t{f * 0.1:.3f}")
                lines.append(f"{f}\t@frame_ms\t16.667")
            p.write_text("\n".join(lines) + "\n")
            stats = parse_frames_tsv(p, start_frame=51)
            self.assertEqual(stats["@gpu_ms"]["count"], 50.0)
            self.assertAlmostEqual(stats["@gpu_ms"]["p50"], 7.6, places=1)
            self.assertAlmostEqual(stats["@frame_ms"]["p95"], 16.667, places=3)


class TestAstcBudget(unittest.TestCase):
    def test_footprint_estimate(self):
        est = estimate_texture_footprint(bc1_mb=40, bc23_mb=60, bc7_mb=30, bc4_mb=20, bc5_mb=35)
        # RGBA8 = 40*8 + 60*4 + 30*4 + 20*2 + 35*2 = 320 + 240 + 120 + 40 + 70 = 790 MB
        # ASTC  = 40*2 + 60*1 + 30*1 + 20*2 + 35*2 =  80 +  60 +  30 + 40 + 70 = 280 MB
        self.assertEqual(est.unpacked_rgba_mb, 790.0)
        self.assertEqual(est.astc4x4_mb, 280.0)
        self.assertEqual(est.saved_vs_rgba_mb, 510.0)
        self.assertGreater(est.reduction_pct, 60.0)

    def test_snorm_and_bc6h_marked_unsafe(self):
        self.assertFalse(BC_FORMATS["BC4_S"]["astc_safe"])
        self.assertFalse(BC_FORMATS["BC5_S"]["astc_safe"])
        self.assertFalse(BC_FORMATS["BC6H"]["astc_safe"])
        self.assertTrue(BC_FORMATS["BC1"]["astc_safe"])
        self.assertTrue(BC_FORMATS["BC3"]["astc_safe"])
        self.assertTrue(BC_FORMATS["BC7"]["astc_safe"])

    def test_device_env_profiles(self):
        tv = recommend_env_profile("appletv-4k-a15")
        self.assertEqual(tv["DM_GUEST_FILE"], "1")
        self.assertEqual(tv["DM_BC_ASTC"], "1")
        self.assertEqual(tv["DM_PRESENT_MAX_WIDTH"], "1280")
        self.assertEqual(tv["DM_NVN_TEX_BUDGET_MB"], "384")
        mac = recommend_env_profile("apple-silicon-bc")
        self.assertEqual(mac["DM_BC_ASTC"], "0")
        self.assertIn("appletv-4k-a15", DEVICE_PROFILES)


class TestCliEndToEnd(unittest.TestCase):
    def test_cli_ab_compare_and_budget(self):
        with tempfile.TemporaryDirectory() as td:
            b = Path(td) / "before.log"
            a = Path(td) / "after.log"
            b.write_text(SAMPLE_LOG_BEFORE)
            a.write_text(SAMPLE_LOG_AFTER)
            env = {"PYTHONPATH": str(ROOT / "src")}
            out = subprocess.check_output(
                [sys.executable, "-m", "switch_perf_kit.cli", "ab-compare", "--before-log", str(b), "--after-log", str(a)],
                env=env,
                text=True,
            )
            self.assertIn("Peak GPU allocated (MB)", out)
            self.assertIn("-47.0%", out)
            out2 = subprocess.check_output(
                [sys.executable, "-m", "switch_perf_kit.cli", "budget", "--device", "appletv-4k-a15", "--json"],
                env=env,
                text=True,
            )
            parsed = json.loads(out2)
            self.assertEqual(parsed["env"]["DM_BC_ASTC"], "1")


class TestReferenceMetalShader(unittest.TestCase):
    def test_metal_shader_exists_and_has_key_invariants(self):
        msl = (ROOT / "reference/bc_to_astc4x4.metal").read_text()
        self.assertIn("kernel void bc_to_astc", msl)
        self.assertIn("reverse_bits", msl)
        self.assertIn("0x10042ul", msl)
        self.assertIn("0x10051ul", msl)
        self.assertIn("0x18442ul", msl)
        # Verify Khronos ASTC range-47 unquantization C=22 math matches 48 distinct bytes 0..255
        unq = []
        for v in range(48):
            t = v >> 4
            a, b, c, d = v & 1, (v >> 1) & 1, (v >> 2) & 1, (v >> 3) & 1
            A = 0x1FF if a else 0
            B = (d << 8) | (c << 7) | (b << 6) | (d << 2) | (c << 1) | b
            T = (t * 22 + B) ^ A
            unq.append((A & 0x80) | (T >> 2))
        self.assertEqual(len(set(unq)), 48)
        self.assertEqual(min(unq), 0)
        self.assertEqual(max(unq), 255)


if __name__ == "__main__":
    unittest.main()
