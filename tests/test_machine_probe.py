import unittest

from scripts.probe_machine import machine_record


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


if __name__ == "__main__":
    unittest.main()
