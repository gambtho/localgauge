import unittest
from unittest import mock

from scripts.remote.paging_probe import (
    mac_process_rusage,
    nvidia_smi_path,
    parse_mac_snapshot,
    parse_ps_snapshot,
    parse_rocm_vram_free,
    phase_delta,
)


class RemotePagingTests(unittest.TestCase):
    def test_parses_mac_paging_pressure_compressor_footprint_and_iostat(self):
        snapshot = parse_mac_snapshot(
            vm_stat=(
                "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
                "Pageins: 100.\nPageouts: 5.\n"
                "Pages occupied by compressor: 2000.\n"
                "Pages wired down: 300.\n"
            ),
            swap="vm.swapusage: total = 4096.00M used = 100.00M free = 3996.00M",
            pressure="kern.memorystatus_vm_pressure_level: 1\n",
            footprint="Auxiliary data:\n    phys_footprint: 12 GB\n    phys_footprint_peak: 13 GB\n",
            iostat=(
                " disk0\n KB/t tps MB/s\n"
                " 10 5 0.50\n"
                " 20 10 1.25\n"
            ),
            ps="2048000 2048000",
            ioreg=(
                '"PerformanceStatistics" = {"In use system memory (driver)"=100,'
                '"Alloc system memory"=12000,"In use system memory"=800}'
            ),
            captured_at="2026-12-06T00:00:00+00:00",
        )

        self.assertEqual(snapshot["captured_at"], "2026-12-06T00:00:00+00:00")
        self.assertEqual(snapshot["pageins"], 100)
        self.assertEqual(snapshot["compressor_pages"], 2000)
        self.assertEqual(snapshot["pressure_level"], "normal")
        self.assertAlmostEqual(snapshot["iostat_mb_per_second"], 1.25)
        self.assertEqual(snapshot["process_physical_footprint_bytes"], 12 * 1024 ** 3)
        self.assertEqual(snapshot["process_rss_bytes"], 2048000 * 1024)
        self.assertEqual(snapshot["wired_pages"], 300)
        self.assertEqual(snapshot["metal_allocated_system_memory_bytes"], 12000)
        self.assertEqual(snapshot["metal_in_use_system_memory_bytes"], 900)

    def test_mac_delta_separates_disk_pagein_rate_from_static_iostat_sample(self):
        start = {"pageins": 100, "pageouts": 5, "compressor_pages": 2000, "page_size_bytes": 16384,
                 "swap_used_bytes": 1024, "iostat_mb_per_second": 1.0,
                 "process_physical_footprint_bytes": 12 * 1024 ** 3}
        end = {"pageins": 132, "pageouts": 5, "compressor_pages": 2002, "page_size_bytes": 16384,
               "swap_used_bytes": 2048, "iostat_mb_per_second": 4.0,
               "process_physical_footprint_bytes": 13 * 1024 ** 3}

        delta = phase_delta(start, end, duration_seconds=8, platform="mac")

        self.assertEqual(delta["pageins_delta"], 32)
        self.assertEqual(delta["pageins_bytes_per_second"], 32 * 16384 / 8)
        self.assertEqual(delta["compressor_pages_delta"], 2)
        self.assertEqual(delta["process_footprint_bytes_delta"], 1024 ** 3)
        self.assertEqual(delta["end_iostat_mb_per_second"], 4.0)

    def test_mac_snapshot_records_server_process_pageins_and_disk_reads(self):
        common = dict(vm_stat="Pageins: 1.\n", swap="", pressure="", footprint="", iostat="", ps="")

        with_counters = parse_mac_snapshot(**common, rusage={"pageins": 7, "disk_read_bytes": 4096})
        without = parse_mac_snapshot(**common)

        self.assertEqual(with_counters["process_pageins"], 7)
        self.assertEqual(with_counters["process_disk_read_bytes"], 4096)
        self.assertIsNone(without["process_pageins"])
        self.assertIsNone(without["process_disk_read_bytes"])
        self.assertNotIn("process_pageins", without["unknown_reasons"])
        delta = phase_delta(
            {"process_pageins": 7, "process_disk_read_bytes": 4096},
            {"process_pageins": 9, "process_disk_read_bytes": 8192},
            duration_seconds=4, platform="mac",
        )
        self.assertEqual(delta["process_pageins_delta"], 2)
        self.assertEqual(delta["process_disk_read_bytes_delta"], 4096)
        self.assertIsNone(mac_process_rusage(0))

    def test_finds_wsl_nvidia_smi_outside_path(self):
        with mock.patch("scripts.remote.paging_probe.shutil.which", return_value=None), mock.patch("scripts.remote.paging_probe.Path.exists", return_value=True):
            self.assertEqual(nvidia_smi_path(), "/usr/lib/wsl/lib/nvidia-smi")

    def test_parses_rocm_free_vram_from_total_and_used_bytes(self):
        document = '{"card0":{"VRAM Total Used Memory (B)":1073741824,"VRAM Total Memory (B)":34359738368}}'
        self.assertEqual(parse_rocm_vram_free(document), 31744)
        self.assertIsNone(parse_rocm_vram_free("not json"))

    def test_linux_snapshot_records_major_faults_disk_reads_and_rss(self):
        snapshot = parse_ps_snapshot("17 2048000\nread_bytes: 4096\nwrite_bytes: 8192\n")
        self.assertEqual(snapshot["major_faults"], 17)
        self.assertEqual(snapshot["process_rss_bytes"], 2048000 * 1024)
        self.assertEqual(snapshot["read_bytes"], 4096)


if __name__ == "__main__":
    unittest.main()
