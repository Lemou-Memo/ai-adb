"""Synthetic metrics fixtures only. No adb process, hardware or real logs."""

import subprocess
from unittest import TestCase
from unittest.mock import Mock, sentinel

from metrics import sample


_UNKNOWN = dict(cpu_pct=None, gpu_pct=None, mem_available_mib=None,
                mem_total_mib=None, thermal_status=None, battery_c=None)


class MetricsTest(TestCase):
    def read(self, fixture):
        fake = Mock(return_value=fixture)
        result = sample(sentinel.device, fake)
        fake.assert_called_once()
        args, kwargs = fake.call_args
        self.assertEqual(args[:2], (sentinel.device, "shell"))
        self.assertEqual(len(args), 3)
        self.assertGreater(kwargs["timeout"], 0)
        self.assertLessEqual(kwargs["timeout"], 5)
        return result

    def test_full_synthetic_snapshot(self):
        # 100 ticks, idle 45 and iowait 5. Guest ticks must not be counted twice.
        fixture = """cpu   100 10 10 1000 30 20 1 0 10 1
cpu   130 12 20 1045 35 23 6 0 20 1
MemAvailable:    1536 kB
MemTotal:   4194304 kB
gpu_loading 27
Thermal Status: 4
 HAL Ready: true
  temperature: 335
"""
        self.assertEqual(self.read(fixture.replace("\n", "\r\n")), {
            "cpu_pct": 50.0, "gpu_pct": 27, "mem_available_mib": 1.5,
            "mem_total_mib": 4096, "thermal_status": 4, "battery_c": 33.5,
        })

    def test_absent_or_invalid_measurements(self):
        self.assertEqual(self.read(""), _UNKNOWN)
        self.assertEqual(self.read("""Permission denied
cpu0 500 20 10 3
MemFree: 1536 kB
MemTotal: 0 kB
MemAvailable: 11 MB
gpu_loading 101
gpu_utilization 0 0 0
gpubusy 0 0
Temperature{mValue=3.0, mStatus=3}
Thermal Status: 9
temperature: 35500
"""), _UNKNOWN)

    def test_legitimate_zero_measurements(self):
        fixture = """cpu 100 1 3 0
cpu 100 1 3 7
MemAvailable: 0 kB
gpu_loading 0
ThermalStatus=0
temperature: 0"""
        self.assertEqual(self.read(fixture), dict(_UNKNOWN, cpu_pct=0, gpu_pct=0,
                                                   mem_available_mib=0, thermal_status=0, battery_c=0))

    def test_invalid_cpu_preserves_other_readings(self):
        for other in ("cpu 10 1 1 1", "cpu 11 1 1", "cpu 11 0 1 1",
                      "cpu 11 1 xxx 1", "cpu 15 1 1 2 0 0", ""):
            with self.subTest(other=other):
                data = self.read(f"cpu 10 1 1 1\n{other}\ntemperature: -12")
                self.assertEqual(data, dict(_UNKNOWN, battery_c=-1.2))

    def test_driver_formats_and_fallbacks(self):
        for payload, expected in (
            ("gpu_utilization 35 5 60", 35),
            ("gpu_utilization   0  0  100", 0),
            ("gpu_loading invalid\ngpu_busy_percentage 19 %", 19),
            ("gpu_load 35.5%", 35.5),
            ("gpu_busy_percentage -1\ngpubusy 1 3", 33.3),
            ("gpu_load 123456\ngpubusy 3 1", None),
        ):
            with self.subTest(payload=payload):
                self.assertEqual(self.read(payload), dict(_UNKNOWN, gpu_pct=expected))

    def test_dont_substitute_sensor_temperature_for_severity(self):
        self.assertEqual(self.read("temperature: 36"), dict(_UNKNOWN, battery_c=3.6))
        self.assertEqual(self.read("Thermal Status: 5"), dict(_UNKNOWN, thermal_status=5))
        for invalid in ("HAL Ready: false", "IsStatusOverride: true"):
            for battery in ("(UPDATES STOPPED)", "present: false"):
                self.assertEqual(self.read(f"{invalid}\nThermal Status: 0\n{battery}\ntemperature: 232"),
                                 _UNKNOWN)

    def test_transport_errors(self):
        for exc in (OSError(), RuntimeError(), subprocess.TimeoutExpired("mock", 1)):
            fake = Mock(side_effect=exc)
            self.assertEqual(sample(sentinel.device, fake), _UNKNOWN)
            fake.assert_called_once()
        with self.assertRaises(TypeError):
            sample(sentinel.device, Mock(side_effect=TypeError()))
