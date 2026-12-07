import json
import unittest
from unittest import mock

from scripts.probe_machine import (
    apple_machine_record,
    build_ssh_argv,
    machine_record,
    measure_memory_bandwidth,
    paging_delta,
    parse_linux_major_faults,
    parse_rocm_json,
    parse_vm_stat,
)


class MachineProbeTests(unittest.TestCase):
    def test_builds_portable_machine_facts_without_host_identity(self):
        record = machine_record(
            machine_id="personal-4060ti",
            nvidia_csv="NVIDIA GeForce RTX 4060 Ti, 16380, 577.00\n",
            nvidia_banner="| NVIDIA-SMI 577.00 Driver Version: 577.00 CUDA Version: 12.9 |",
            cpuinfo="model name\t: AMD Ryzen 9 5900X 12-Core Processor\n",
            meminfo="MemTotal: 131072000 kB\n",
            os_release='PRETTY_NAME="Ubuntu 24.04.5 LTS"\nNAME="Ubuntu"\n',
            llama_version="llama-server b12652-212c547fe\n",
            os_label="Windows 11 host; WSL2",
        )

        self.assertEqual(record["id"], "personal-4060ti")
        self.assertEqual(record["gpu"], "NVIDIA GeForce RTX 4060 Ti")
        self.assertEqual(record["vram_mib"], 16380)
        self.assertEqual(record["driver"], "577.00")
        self.assertEqual(record["cuda"], "12.9")
        self.assertEqual(record["cpu"], "AMD Ryzen 9 5900X 12-Core Processor")
        self.assertEqual(record["ram_mib"], 131072000 // 1024)
        self.assertEqual(record["os"], "Ubuntu 24.04.5 LTS (Windows 11 host; WSL2)")
        self.assertEqual(record["llama_cpp_build"], "b12652-212c547fe")
        serialized = __import__("json").dumps(record, sort_keys=True).lower()
        self.assertNotIn("hostname", serialized)
        self.assertNotIn("username", serialized)

    def test_preserves_legacy_fields_and_normalizes_multiple_nvidia_devices(self):
        record = machine_record(
            machine_id="remote-cuda",
            nvidia_csv=(
                "NVIDIA RTX A6000, 49140, 555.42, 1800, 8001, 300, 4, 16, 00000000:17:00.0\n"
                "NVIDIA RTX 3090, 24576, 555.42, 1695, 9501, 350, 3, 16, 00000000:65:00.0\n"
            ),
            nvidia_banner="CUDA Version: 12.8",
            cpuinfo="model name\t: Intel Xeon Test Processor\n",
            meminfo="MemTotal: 67108864 kB\n",
            os_release='PRETTY_NAME="Ubuntu 24.04 LTS"\n',
            llama_version="llama-server b13034-1234abcd\n",
            lscpu=(
                "Architecture: x86_64\nCPU(s): 16\nCore(s) per socket: 8\n"
                "Socket(s): 1\nThread(s) per core: 2\nNUMA node(s): 2\nVirtualization: VT-x\n"
            ),
            numa="available: 2 nodes (0-1)\n",
            disk_free_bytes=123456789,
        )

        self.assertEqual(record["gpu"], "NVIDIA RTX A6000")
        self.assertEqual(record["vram_mib"], 49140)
        self.assertEqual(record["architecture"], "x86_64")
        self.assertEqual(record["cpu_cores"], 8)
        self.assertEqual(record["cpu_threads"], 16)
        self.assertEqual(record["numa"]["nodes"], 2)
        self.assertEqual(record["disk_free_bytes"], 123456789)
        self.assertEqual(len(record["gpu_devices"]), 2)
        self.assertEqual(record["gpu_devices"][0]["pcie"], {"generation": 4, "width": 16, "slot": "17:00.0"})
        self.assertEqual(record["gpu_devices"][1]["power_limit_w"], 350)
        self.assertEqual(record["backends"]["cuda"]["version"], "12.8")

    def test_unknown_nvidia_values_are_null_and_have_reasons(self):
        record = machine_record(
            machine_id="remote-cuda",
            nvidia_csv="",
            nvidia_banner="",
            cpuinfo="",
            meminfo="",
            os_release="",
            llama_version="",
        )

        self.assertIsNone(record["gpu"])
        self.assertEqual(record["gpu_devices"], [])
        self.assertIn("architecture", record["unknown_reasons"])
        self.assertIn("memory_bandwidth", record["unknown_reasons"])
        self.assertIn("gpu_devices", record["unknown_reasons"])

    def test_parses_rocm_json_without_guessing_missing_facts(self):
        raw = json.dumps({
            "card0": {
                "Card series": "AMD Radeon AI PRO R9700",
                "Driver version": "6.12.0",
                "VRAM Total Used Memory (B)": "1073741824",
                "VRAM Total Memory (B)": "34359738368",
                "Average Graphics Package Power (W)": "110.0",
                "PCI Bus": "0000:41:00.0",
            }
        })

        devices = parse_rocm_json(raw)

        self.assertEqual(devices[0]["name"], "AMD Radeon AI PRO R9700")
        self.assertEqual(devices[0]["vram_mib"], 32768)
        self.assertEqual(devices[0]["driver"], "6.12.0")
        self.assertEqual(devices[0]["pcie"]["slot"], "41:00.0")
        self.assertIsNone(devices[0]["clocks_mhz"])

    def test_measures_sequential_memory_copy_with_method_limits(self):
        with mock.patch("scripts.probe_machine.time.perf_counter_ns", side_effect=[1000, 2000, 3000, 4000]):
            measurement = measure_memory_bandwidth(buffer_mib=1, repetitions=2)

        self.assertGreater(measurement["bytes_per_second"], 0)
        self.assertEqual(measurement["buffer_bytes"], 1024 * 1024)
        self.assertEqual(measurement["repetitions"], 2)
        self.assertIn("memory-to-memory copy", measurement["method"])
        self.assertTrue(measurement["limits"])

    def test_builds_portable_apple_manifest_from_measured_commands(self):
        hardware = {
            "SPHardwareDataType": [{
                "machine_model": "Mac Mini",
                "chip_type": "Apple M6",
                "number_processors": 10,
                "physical_memory": "24 GB",
                "os_version": "macOS 27.2.1 (25C56)",
            }]
        }
        displays = {"SPDisplaysDataType": [{"sppci_model": "Apple M6", "_name": "spdisplays_mtlgpufamilysupport"}]}
        record = apple_machine_record(
            machine_id="apple-test",
            hardware_json=json.dumps(hardware),
            display_json=json.dumps(displays),
            sw_vers="ProductVersion:\t27.2.1\nBuildVersion:\t25C56\n",
            sysctl="arm64\n10\n10\n25769803776\n",
            llama_version="llama-server b13034-7fbcf0ab\n",
            disk_free_bytes=42,
            virtualization="none",
        )

        self.assertEqual(record["architecture"], "arm64")
        self.assertEqual(record["cpu_threads"], 10)
        self.assertEqual(record["cpu_cores"], 10)
        self.assertEqual(record["ram_mib"], 24576)
        self.assertEqual(record["gpu_devices"][0]["backend"], "metal")
        self.assertEqual(record["gpu_devices"][0]["vram_mib"], None)
        self.assertIn("unified memory is not a dedicated GPU allocation", record["unknown_reasons"]["gpu_devices.vram_mib"])

    def test_records_macos_and_linux_paging_deltas(self):
        start_vm = parse_vm_stat(
            "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
            "Pages wired down: 100000.\nPageins: 12.\nPageouts: 3.\n",
            "vm.swapusage: total = 4096.00M  used = 1000.00M  free = 3096.00M",
        )
        end_vm = parse_vm_stat(
            "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
            "Pages wired down: 100010.\nPageins: 112.\nPageouts: 5.\n",
            "vm.swapusage: total = 4096.00M  used = 1100.00M  free = 2996.00M",
        )
        mac_delta = paging_delta(start_vm, end_vm)

        self.assertEqual(mac_delta["pageins_delta"], 100)
        self.assertEqual(mac_delta["pageouts_delta"], 2)
        self.assertEqual(mac_delta["swap_used_bytes_delta"], 104857600)
        self.assertIsNone(parse_linux_major_faults("not measured\n"))
        self.assertEqual(parse_linux_major_faults("17\n"), 17)

    def test_remote_probe_preserves_valid_manifest_with_documented_unknowns(self):
        from scripts import probe_machine

        completed = mock.Mock(returncode=1, stdout=b'{"schema_version":2,"unknown_reasons":{"field":"unavailable"}}', stderr=b"")
        args = mock.Mock(ssh_host_ref="opaque-host", id="remote-test", llama_build=None)
        with mock.patch("scripts.probe_machine.subprocess.run", return_value=completed):
            document = probe_machine._remote_probe(args)

        self.assertEqual(document["schema_version"], 2)
        self.assertIn("field", document["unknown_reasons"])

    def test_failed_probe_commands_return_empty_data_not_diagnostics(self):
        from scripts import probe_machine

        completed = mock.Mock(returncode=1, stdout="", stderr="not a GPU record")
        with mock.patch("scripts.probe_machine.subprocess.run", return_value=completed):
            self.assertEqual(probe_machine._run(["nvidia-smi"]), "")

    def test_build_ssh_argv_streams_probe_source_and_keeps_alias_separate(self):
        argv, source = build_ssh_argv("m6-mini", b"print('safe')\n", machine_id="apple-m6")

        self.assertEqual(argv[:3], ["ssh", "-o", "BatchMode=yes"])
        self.assertEqual(argv[-1], "python3 - --id apple-m6")
        self.assertIn("m6-mini", argv)
        self.assertNotIn("m6-mini", argv[-1])
        self.assertEqual(source, b"print('safe')\n")

        with self.assertRaisesRegex(ValueError, "host"):
            build_ssh_argv("m6-mini; true", b"", machine_id="apple-m6")


if __name__ == "__main__":
    unittest.main()
