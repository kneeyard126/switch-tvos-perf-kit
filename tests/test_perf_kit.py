"""Offline unit tests for switch-tvos-perf-kit v2.0 (zero external deps, no device required)."""
from __future__ import annotations

import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import switch_perf_kit  # noqa: E402
from switch_perf_kit import cli  # noqa: E402
from switch_perf_kit.astc_budget import (  # noqa: E402
    BC_FORMATS,
    DEVICE_PROFILES,
    estimate_texture_footprint,
    recommend_env_profile,
)
from switch_perf_kit.parsers import (  # noqa: E402
    detect_pacing_recommendations,
    evaluate_fleet_entry,
    parse_fleet_spec,
    parse_frames_tsv,
    parse_jetsam_ips,
    parse_runtime_log,
)

SAMPLE_LOG_BEFORE = """
[dm] [nvn-mtl] memory up to frame 3300: resident 2589 MB, GPU allocated 1850 MB, deferred-release queue 16, residency set 1553, serial objects 1580, memory pools 1665 (resident 406, 296 of 632 MB; peak 1665 / tracking table capacity 262144; freed but alive 0, 0 MB), shared textures 301 (0 of them unreferenced; evicted with pools 158, on storage takeover 25 in total), texture re-uploads 0 in total, per-frame arena blocks created 1 in total, finalized textures still referenced 512 (small table, 7694 put in total); headroom to the system memory limit none
[dm] [nvn-mtl] GPU allocated by kind: 1850 MB in all, 1553 resident objects 1488 MB (not resident 361 MB); readbacks not landed 0, 0 MB; textures format 71 type 2 storage 2: 314, 369 MB; buffers storage 0: 418, 342 MB; textures format 70 type 2 storage 2: 42, 263 MB; textures format 30 type 2 storage 2: 95, 110 MB; buffers storage 2: 6, 168 MB
[dm] [nvn-mtl] [gpuprof] frame 4500: render 3.17 ms, compute / copy 0.00 ms over 60 encoders (40 render passes, attachments load 76.9 MB store 70.6 MB), first start to last end 3.95 ms
"""

SAMPLE_LOG_AFTER = """
[dm] [nvn-mtl] memory up to frame 4200: resident 1650 MB, GPU allocated 980 MB, deferred-release queue 8, residency set 900, serial objects 1735, memory pools 1637 (resident 120, 82 of 628 MB; peak 1637 / tracking table capacity 262144; freed but alive 0, 0 MB), shared textures 318 (23 of them unreferenced; evicted with pools 158, on storage takeover 26 in total), texture re-uploads 0 in total, per-frame arena blocks created 1 in total, finalized textures still referenced 512 (small table, 8319 put in total); headroom to the system memory limit 1050 MB
[dm] [nvn-mtl] BC->ASTC / tex_age stats: ASTC transcoded 352 GPU + 0 CPU (~478 MB saved vs RGBA8); EAC transcoded 95 GPU (~55 MB saved vs R8/RG8); pkg evicted 42 (110 MB), re-uploaded 0, idle spares reclaimed 3
[dm] [nvn-mtl] GPU allocated by kind: 980 MB in all, 900 resident objects 620 MB (not resident 360 MB); readbacks not landed 0, 0 MB; textures format 186 type 2 storage 2: 295, 99 MB; textures format 204 type 2 storage 2: 57, 67 MB; textures format 174 type 2 storage 2: 95, 55 MB; buffers storage 0: 120, 82 MB
[dm] [nvn-mtl] [gpuprof] frame 4500: render 2.40 ms, compute / copy 0.00 ms over 60 encoders (40 render passes, attachments load 76.9 MB store 70.6 MB), first start to last end 3.10 ms
"""

SAMPLE_LOG_V1_STATS = """
[dm] [nvn-mtl] memory up to frame 4200: resident 1650 MB, GPU allocated 1035 MB, deferred-release queue 8, residency set 900, serial objects 1735, memory pools 1637 (resident 120, 82 of 628 MB; peak 1637 / tracking table capacity 262144; freed but alive 0, 0 MB), shared textures 318 (23 of them unreferenced; evicted with pools 158, on storage takeover 26 in total), texture re-uploads 0 in total, per-frame arena blocks created 1 in total, finalized textures still referenced 512 (small table, 8319 put in total); headroom to the system memory limit 1000 MB
[dm] [nvn-mtl] BC->ASTC / tex_age stats: ASTC transcoded 330 GPU + 22 CPU (~478 MB saved vs RGBA8); pkg evicted 42 (110 MB), re-uploaded 0, idle spares reclaimed 3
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


class TestParsersAndPacing(unittest.TestCase):
    def test_version_is_2_0_0(self) -> None:
        self.assertEqual(switch_perf_kit.__version__, "2.0.0")

    def test_runtime_log_before_recommendations_astc_and_eac(self) -> None:
        an = parse_runtime_log(SAMPLE_LOG_BEFORE)
        self.assertEqual(an.peak_gpu_mb, 1850)
        self.assertEqual(an.steady_resident_mb, 2589)
        self.assertEqual(an.decompressed_rgba_mb, 632)
        self.assertEqual(an.decompressed_rg_mb, 110)
        self.assertEqual(len(an.gpuprof), 1)
        self.assertEqual(an.gpuprof[0].render_passes, 40)
        joined = "\n".join(an.recommendations)
        self.assertIn("DM_BC_ASTC=1", joined)
        self.assertIn("DM_BC_EAC=1", joined)
        self.assertIn("DM_NVN_POOL_UNWIRE=1", joined)
        self.assertIn("DM_NVN_BARRIER=game", joined)

    def test_runtime_log_v2_astc_and_eac_stats(self) -> None:
        an = parse_runtime_log(SAMPLE_LOG_AFTER)
        self.assertEqual(an.peak_gpu_mb, 980)
        self.assertEqual(an.astc_gpu_count, 352)
        self.assertEqual(an.astc_cpu_count, 0)
        self.assertEqual(an.astc_saved_mb, 478)
        self.assertEqual(an.eac_gpu_count, 95)
        self.assertEqual(an.eac_saved_mb, 55)
        self.assertEqual(an.pkg_evicted_count, 42)
        self.assertEqual(an.pkg_evicted_mb, 110)
        self.assertEqual(an.spare_reclaimed, 3)
        self.assertEqual(an.decompressed_rgba_mb, 0)

    def test_runtime_log_v1_backward_compat_and_cpu_bc7_hint(self) -> None:
        an = parse_runtime_log(SAMPLE_LOG_V1_STATS)
        self.assertEqual(an.astc_gpu_count, 330)
        self.assertEqual(an.astc_cpu_count, 22)
        self.assertEqual(an.eac_gpu_count, 0)
        self.assertIn("bc7_to_astc", "\n".join(an.recommendations))

    def test_jetsam_parser(self) -> None:
        rep = parse_jetsam_ips(SAMPLE_JETSAM)
        self.assertEqual(rep["product"], "AppleTV14,1")
        self.assertEqual(len(rep["killed"]), 1)
        self.assertEqual(rep["killed"][0]["name"], "GamePort")
        self.assertAlmostEqual(rep["killed"][0]["footprint_mb"], 2123.0, places=1)
        self.assertEqual(rep["killed"][0]["reason"], "per-process-limit")

    def test_frames_tsv_percentiles(self) -> None:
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

    def test_detects_tvos_30hz_half_rate_throttling(self) -> None:
        tsv_30hz = {
            "@frame_ms": {"count": 300.0, "avg": 33.33, "p50": 33.33, "p95": 33.40, "p99": 33.50},
            "@gpu_ms": {"count": 300.0, "avg": 5.2, "p50": 5.1, "p95": 6.4, "p99": 7.0},
        }
        recs = detect_pacing_recommendations(tsv_30hz)
        self.assertEqual(len(recs), 1)
        self.assertIn("DM_FPS=60", recs[0])
        self.assertIn("DM_RT=0", recs[0])

        tsv_60hz = {
            "@frame_ms": {"count": 300.0, "avg": 16.67, "p50": 16.67, "p95": 16.80, "p99": 17.10},
            "@gpu_ms": {"count": 300.0, "avg": 5.2, "p50": 5.1, "p95": 6.4, "p99": 7.0},
        }
        self.assertEqual(detect_pacing_recommendations(tsv_60hz), [])


class TestAstcAndEacBudget(unittest.TestCase):
    def test_footprint_estimate_v1_and_v2_eac_savings(self) -> None:
        est = estimate_texture_footprint(bc1_mb=40, bc23_mb=60, bc7_mb=30, bc4_mb=20, bc5_mb=35)
        # RGBA8 = 40*8 + 60*4 + 30*4 + 20*2 + 35*2 = 790 MB
        # v1 (ASTC + R8/RG8) = 80 + 60 + 30 + 40 + 70 = 280 MB (saves 510 MB)
        # v2 (ASTC + EAC R11/RG11) = 80 + 60 + 30 + 20 + 35 = 225 MB (saves 565 MB = -71.5%!)
        self.assertEqual(est.unpacked_rgba_mb, 790.0)
        self.assertEqual(est.astc4x4_mb, 280.0)
        self.assertEqual(est.saved_vs_rgba_mb, 510.0)
        self.assertEqual(est.astc_eac_v2_mb, 225.0)
        self.assertEqual(est.saved_v2_vs_rgba_mb, 565.0)
        self.assertGreater(est.reduction_v2_pct, est.reduction_pct)

    def test_bc_format_safety_matrix(self) -> None:
        self.assertFalse(BC_FORMATS["BC4_S"]["astc_safe"])
        self.assertFalse(BC_FORMATS["BC5_S"]["astc_safe"])
        self.assertFalse(BC_FORMATS["BC6H"]["astc_safe"])
        self.assertFalse(BC_FORMATS["BC6H"]["eac_safe"])
        self.assertTrue(BC_FORMATS["BC4_U"]["eac_safe"])
        self.assertTrue(BC_FORMATS["BC4_S"]["eac_safe"])
        self.assertTrue(BC_FORMATS["BC5_U"]["eac_safe"])
        self.assertTrue(BC_FORMATS["BC5_S"]["eac_safe"])
        self.assertTrue(BC_FORMATS["BC1"]["astc_safe"])
        self.assertTrue(BC_FORMATS["BC3"]["astc_safe"])
        self.assertTrue(BC_FORMATS["BC7"]["astc_safe"])

    def test_device_env_profiles_include_v2_pillars(self) -> None:
        tv = recommend_env_profile("appletv-4k-a15")
        self.assertEqual(tv["DM_GUEST_FILE"], "1")
        self.assertEqual(tv["DM_BC_ASTC"], "1")
        self.assertEqual(tv["DM_BC_EAC"], "1")
        self.assertEqual(tv["DM_RT"], "0")
        self.assertEqual(tv["DM_FPS"], "60")
        self.assertEqual(tv["DM_SIRI_REMOTE"], "1")
        self.assertEqual(tv["DM_PRESENT_MAX_WIDTH"], "1280")
        self.assertEqual(tv["DM_NVN_TEX_BUDGET_MB"], "384")

        mac = recommend_env_profile("apple-silicon-bc")
        self.assertEqual(mac["DM_BC_ASTC"], "0")
        self.assertEqual(mac["DM_BC_EAC"], "0")
        self.assertNotIn("DM_SIRI_REMOTE", mac)
        self.assertIn("appletv-4k-a15", DEVICE_PROFILES)

    def test_unknown_device_profile_raises(self) -> None:
        with self.assertRaises(ValueError):
            recommend_env_profile("unknown-console")


class TestFleetAndCliEndToEnd(unittest.TestCase):
    def test_parse_fleet_spec_variants(self) -> None:
        label, log_p, tsv_p = parse_fleet_spec("RacingTitle=/tmp/r.log:/tmp/r.tsv")
        self.assertEqual(label, "RacingTitle")
        self.assertEqual(log_p, Path("/tmp/r.log"))
        self.assertEqual(tsv_p, Path("/tmp/r.tsv"))

        label2, log_p2, tsv_p2 = parse_fleet_spec("/tmp/platformer.log")
        self.assertEqual(label2, "platformer")
        self.assertEqual(log_p2, Path("/tmp/platformer.log"))
        self.assertIsNone(tsv_p2)

    def test_evaluate_fleet_entry_risk_classification(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            b = Path(td) / "before.log"
            a = Path(td) / "after.log"
            tsv = Path(td) / "after.tsv"
            b.write_text(SAMPLE_LOG_BEFORE)
            a.write_text(SAMPLE_LOG_AFTER)
            tsv.write_text("100\t@gpu_ms\t4.500\n100\t@frame_ms\t16.667\n")

            risk_rep = evaluate_fleet_entry("HeavyBefore", b, jetsam_cap_mb=2048)
            self.assertEqual(risk_rep.status, "JETSAM_RISK")
            self.assertEqual(risk_rep.jetsam_headroom_mb, 198)

            safe_rep = evaluate_fleet_entry("OptimizedAfter", a, tsv, jetsam_cap_mb=2048)
            self.assertEqual(safe_rep.status, "SAFE")
            self.assertEqual(safe_rep.compressed_saved_mb, 533)
            self.assertAlmostEqual(safe_rep.est_fps or 0.0, 60.0, places=1)

    def test_cli_fleet_subcommand_markdown_and_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            b = Path(td) / "before.log"
            a = Path(td) / "after.log"
            b.write_text(SAMPLE_LOG_BEFORE)
            a.write_text(SAMPLE_LOG_AFTER)

            buf_md = io.StringIO()
            with redirect_stdout(buf_md):
                rc = cli.main(["fleet", "--entry", f"Before={b}", "--entry", f"After={a}"])
            self.assertEqual(rc, 0)
            md_out = buf_md.getvalue()
            self.assertIn("| Title | Peak GPU (MB) |", md_out)
            self.assertIn("JETSAM_RISK", md_out)
            self.assertIn("SAFE", md_out)

            buf_json = io.StringIO()
            with redirect_stdout(buf_json):
                rc2 = cli.main(["--fleet", f"Before={b}", "--fleet", f"After={a}", "--json"])
            self.assertEqual(rc2, 0)
            payload = json.loads(buf_json.getvalue())
            self.assertEqual(payload["game_count"], 2)
            self.assertEqual(payload["safe_count"], 1)
            self.assertEqual(payload["jetsam_risk_count"], 1)
            self.assertEqual(payload["total_compressed_saved_mb"], 533)

    def test_cli_analyze_log_fleet_flag(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            a = Path(td) / "after.log"
            a.write_text(SAMPLE_LOG_AFTER)
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli.main(["analyze-log", "--fleet", f"TitleA={a}", "--json"])
            self.assertEqual(rc, 0)
            data = json.loads(buf.getvalue())
            self.assertEqual(data["entries"][0]["label"], "TitleA")

    def test_cli_ab_compare_markdown_and_json(self) -> None:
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

            buf_j = io.StringIO()
            with redirect_stdout(buf_j):
                rc = cli.main(["ab-compare", "--before-log", str(b), "--after-log", str(a), "--json"])
            self.assertEqual(rc, 0)
            j = json.loads(buf_j.getvalue())
            self.assertEqual(len(j["rows"]), 4)

    def test_cli_budget_json_and_text(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(["budget", "--device", "appletv-4k-a15", "--json"])
        self.assertEqual(rc, 0)
        parsed = json.loads(buf.getvalue())
        self.assertEqual(parsed["env"]["DM_BC_ASTC"], "1")
        self.assertEqual(parsed["env"]["DM_BC_EAC"], "1")
        self.assertEqual(parsed["estimate"]["astc_eac_v2_mb"], 225.0)

    def test_cli_analyze_jetsam_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ips = Path(td) / "JetsamEvent.ips"
            ips.write_text(SAMPLE_JETSAM)
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli.main(["analyze-jetsam", str(ips), "--json"])
            self.assertEqual(rc, 0)
            parsed = json.loads(buf.getvalue())
            self.assertEqual(parsed["killed"][0]["reason"], "per-process-limit")


class TestReferenceMetalShadersAndMath(unittest.TestCase):
    def test_v1_metal_shader_preserved_for_backward_compat(self) -> None:
        msl = (ROOT / "reference/bc_to_astc4x4.metal").read_text()
        self.assertIn("kernel void bc_to_astc", msl)
        self.assertIn("reverse_bits", msl)
        self.assertIn("0x10042ul", msl)
        self.assertIn("0x10051ul", msl)
        self.assertIn("0x18442ul", msl)

    def test_v2_metal_shader_contains_bc7_and_eac_kernels(self) -> None:
        msl = (ROOT / "reference/bc_to_astc_eac_v2.metal").read_text()
        self.assertIn("kernel void bc_to_astc", msl)
        self.assertIn("kernel void bc7_to_astc", msl)
        self.assertIn("kernel void bc45_to_eac", msl)
        self.assertIn("0x10053ul", msl)
        self.assertIn("bswap64", msl)

    def test_astc_range47_c22_unquantization_bijection(self) -> None:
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

    def test_astc_blockmode_0x053_48bit_weight_reversal_no_collision(self) -> None:
        def rev32(x: int) -> int:
            x = ((x & 0x55555555) << 1) | ((x >> 1) & 0x55555555)
            x = ((x & 0x33333333) << 2) | ((x >> 2) & 0x33333333)
            x = ((x & 0x0F0F0F0F) << 4) | ((x >> 4) & 0x0F0F0F0F)
            x = ((x & 0x00FF00FF) << 8) | ((x >> 8) & 0x00FF00FF)
            return ((x << 16) | (x >> 16)) & 0xFFFFFFFF

        # Set all 48 weight bits to 1 -> must populate hi[63:16] and leave hi[15:0] == 0
        w48 = 0x0000FFFFFFFFFFFF
        hi_weights = (rev32(w48 & 0xFFFFFFFF) << 32) | rev32((w48 >> 32) & 0xFFFF)
        self.assertEqual(hi_weights, 0xFFFFFFFFFFFF0000)
        self.assertEqual(hi_weights & 0xFFFF, 0)

    def test_bc7_tables_and_eac_modifiers_in_v2_shader(self) -> None:
        msl = (ROOT / "reference/bc_to_astc_eac_v2.metal").read_text()
        p2_hex = re.findall(r"0x[0-9A-Fa-f]{4}", msl.split("BC7_PART2[64]")[1].split("};")[0])
        self.assertEqual(len(p2_hex), 64)
        for h in p2_hex:
            self.assertEqual(int(h, 16) & 1, 0)

        p3_hex = re.findall(r"0x[0-9A-Fa-f]{8}u", msl.split("BC7_PART3[64]")[1].split("};")[0])
        self.assertEqual(len(p3_hex), 64)
        for h in p3_hex:
            self.assertEqual(int(h[:-1], 16) & 3, 0)

    def test_ten_pillars_documented_in_bilingual_playbooks_and_skills(self) -> None:
        for rel in ("docs/PLAYBOOK.md", "reference/PLAYBOOK.md", "SKILL.md", "skills/switch-tvos-perf-kit/SKILL.md"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("Pillar 10", text, f"{rel} missing Pillar 10")
            self.assertIn("EAC", text, f"{rel} missing EAC documentation")
            self.assertIn("DM_RT=0", text, f"{rel} missing DM_RT=0 documentation")
        for rel_zh in ("docs/PLAYBOOK.zh-CN.md", "reference/PLAYBOOK.zh-CN.md"):
            text_zh = (ROOT / rel_zh).read_text(encoding="utf-8")
            self.assertIn("支柱 10", text_zh, f"{rel_zh} missing 支柱 10")
        # Language switcher links in README pair
        self.assertIn("README.zh-CN.md", (ROOT / "README.md").read_text(encoding="utf-8"))
        self.assertIn("README.md", (ROOT / "README.zh-CN.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
