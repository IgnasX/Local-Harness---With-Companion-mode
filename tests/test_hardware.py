import unittest

from harness.hardware import classify, parse_rocm_device_names, parse_rocm_vram_csv, specs, _to_gb


class HardwareTests(unittest.TestCase):
    def test_laptop(self):
        self.assertEqual(classify(7.1, 0.0), "tiny")

    def test_mid(self):
        self.assertEqual(classify(32.0, 8.0), "medium")
        self.assertEqual(classify(16.0, 0.0), "medium")

    def test_og_box(self):
        self.assertEqual(classify(64.0, 32.0), "large")
        self.assertEqual(classify(32.0, 24.0), "large")

    def test_specs_keys(self):
        data = specs()
        for key in ("host", "os", "cpu", "cores", "threads", "ram_gb", "gpu", "disk_gb", "profile"):
            self.assertIn(key, data)
        self.assertGreater(data["ram_gb"], 0)
        self.assertTrue(data["cpu"])
        self.assertLess(data["vram_gb"], 256, "VRAM should be GiB, not raw bytes")

    def test_rocm_csv_bytes(self):
        csv = (
            "device,VRAM Total Memory (B),VRAM Total Used Memory (B)\n"
            "card0,34208743424,27701358592\n"
            "card1,536870912,49139712\n"
        )
        rows = parse_rocm_vram_csv(csv)
        by_dev = dict(rows)
        self.assertAlmostEqual(by_dev["card0"], 31.86, places=1)
        self.assertAlmostEqual(by_dev["card1"], 0.5, places=1)
        best = max(rows, key=lambda row: row[1])
        self.assertEqual(best[0], "card0")

    def test_rocm_names(self):
        text = (
            "GPU[0]: Device Name: AMD Radeon AI PRO R9700\n"
            "GPU[1]: Device Name: AMD Radeon Graphics\n"
        )
        names = parse_rocm_device_names(text)
        self.assertEqual(names[0], "AMD Radeon AI PRO R9700")
        self.assertEqual(names[1], "AMD Radeon Graphics")

    def test_rocm_names_tabbed(self):
        text = (
            "GPU[0]\t\t: Device Name: \t\tAMD Radeon AI PRO R9700\n"
            "GPU[1]\t\t: Device Name: \t\tAMD Radeon Graphics\n"
        )
        names = parse_rocm_device_names(text)
        self.assertEqual(names[0], "AMD Radeon AI PRO R9700")
        self.assertEqual(names[1], "AMD Radeon Graphics")

    def test_to_gb_units(self):
        self.assertAlmostEqual(_to_gb(34208743424, "B"), 31.86, places=1)
        self.assertAlmostEqual(_to_gb(32768, "MB"), 32.0, places=1)
        self.assertAlmostEqual(_to_gb(32, "GB"), 32.0, places=1)


if __name__ == "__main__":
    unittest.main()
