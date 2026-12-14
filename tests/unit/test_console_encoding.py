# -*- coding: utf-8 -*-
"""test_console_encoding.py — 回归：中文 Windows 控制台(gbk/cp936)下 CLI 不得因不可编码字符崩溃。

根因：run_*.py 打印 m³/² 等 gbk 无法编码的字符 -> UnicodeEncodeError -> 非零退出。
修法：各 main() 起始 sys.stdout/stderr.reconfigure(errors="replace")。
本测试 (1) 结构性断言每个 run_*.py 含守卫；(2) 功能上用 PYTHONIOENCODING=gbk 子进程实跑代表 CLI，
    断言 stderr 无 UnicodeEncodeError。
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

RUN_CLIS = [
    ROOT / "src" / "IFCPipeline" / "run_stage2.py",
    ROOT / "src" / "Mesh3D" / "run_mesh3d.py",
    ROOT / "src" / "Print3D" / "run_print3d.py",
    ROOT / "src" / "Fabrication" / "run_fabrication.py",
    ROOT / "src" / "QuantityTakeoff" / "run_takeoff.py",
    ROOT / "src" / "RenderEvidence" / "run_render.py",
]


class TestConsoleEncoding(unittest.TestCase):
    def test_every_run_cli_has_gbk_guard(self) -> None:
        for p in RUN_CLIS:
            self.assertTrue(p.exists(), f"缺少 CLI: {p}")
            src = p.read_text(encoding="utf-8")
            self.assertIn("reconfigure", src, f"{p.name} 应含 stdout reconfigure(errors=...) 守卫")

    def test_print3d_list_printers_ok_on_gbk(self) -> None:
        env = dict(os.environ, PYTHONIOENCODING="gbk", PYTHONUTF8="0")
        r = subprocess.run([sys.executable, str(ROOT / "src" / "Print3D" / "run_print3d.py"),
                            "--list-printers"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env=env, timeout=120)
        combined = (r.stdout or "") + (r.stderr or "")
        self.assertNotIn("UnicodeEncodeError", combined)
        self.assertEqual(r.returncode, 0)
        self.assertIn("bambu_a1", combined)

    def test_fabrication_cli_ok_on_gbk(self) -> None:
        # run_fabrication 之前打印 m³ 崩溃 -> exit 1 + UnicodeEncodeError
        # 必须显式给临时 outdir：默认 --outdir 是 examples/fabrication（入库证据），
        # 测试写回去会把工作树改脏，CI 的 git diff --exit-code 就会红。
        env = dict(os.environ, PYTHONIOENCODING="gbk", PYTHONUTF8="0")
        with tempfile.TemporaryDirectory() as d:
            r = subprocess.run([sys.executable, str(ROOT / "src" / "Fabrication" / "run_fabrication.py"),
                                "--outdir", d],
                               capture_output=True, text=True, encoding="utf-8", errors="replace",
                               env=env, timeout=300)
        combined = (r.stdout or "") + (r.stderr or "")
        self.assertNotIn("UnicodeEncodeError", combined, combined[-400:])

    def test_mesh3d_cli_ok_on_gbk(self) -> None:
        env = dict(os.environ, PYTHONIOENCODING="gbk", PYTHONUTF8="0")
        with tempfile.TemporaryDirectory() as d:
            r = subprocess.run([sys.executable, str(ROOT / "src" / "Mesh3D" / "run_mesh3d.py"),
                                str(ROOT / "examples" / "mecha_room.dsl"), "--outdir", d],
                               capture_output=True, text=True, encoding="utf-8", errors="replace",
                               env=env, timeout=300)
        combined = (r.stdout or "") + (r.stderr or "")
        self.assertNotIn("UnicodeEncodeError", combined, combined[-400:])
        self.assertEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
