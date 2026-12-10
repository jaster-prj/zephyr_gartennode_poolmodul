import json
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from node_behavior import (  # noqa: E402
    ORPSensorBehavior,
    PHSensorBehavior,
    PoolNodeBehavior,
    load_profile,
)
from qemu_support.gpio_environment import PoolAnalogEnvironment  # noqa: E402


class PHSensorBehaviorTests(unittest.TestCase):
    def setUp(self):
        self.behavior = PHSensorBehavior(load_profile()["node_configuration"])

    def test_fixed_nominal_sensor_transfer(self):
        expected = 3 * (2.5 * 5100 / (9200 + 5100))
        self.assertAlmostEqual(self.behavior.sensor_voltage_v(7.0), expected)
        self.assertEqual(self.behavior.adc_voltage_mv(7.0), 1771)

    def test_firmware_calibration_values_do_not_reconfigure_sensor_model(self):
        baseline = self.behavior.sensor_voltage_v(5.5)
        config = dict(
            self.behavior.config,
            calibration_ph_1=6.0,
            calibration_voltage_1_v=2.2,
            calibration_ph_2=3.0,
            calibration_voltage_2_v=3.4,
        )
        self.behavior.configure(config)
        self.assertAlmostEqual(self.behavior.sensor_voltage_v(5.5), baseline)

    def test_circuit_supply_is_an_input_but_static_components_are_not_adjustable(self):
        baseline = self.behavior.adc_voltage_mv(7.0)
        config = dict(
            self.behavior.config,
            adc_prescaler=0.5,
            offset_reference_resistor_ohms=1000,
            gain_reference_resistor_ohms=1000,
        )
        self.behavior.configure(config)
        self.assertAlmostEqual(
            self.behavior.sensor_voltage_v(7.0),
            3 * 2.5 * 5100 / (9200 + 5100),
        )
        self.assertEqual(self.behavior.adc_voltage_mv(7.0), baseline)

    def test_opamp_output_is_limited_by_its_5v_supply(self):
        expected_low = 3 * (2.5 * 5100 / (9200 + 5100) + 0.05916 * 7)
        expected_high = 3 * (2.5 * 5100 / (9200 + 5100) - 0.05916 * 7)
        self.assertAlmostEqual(self.behavior.sensor_voltage_v(0.0), expected_low)
        self.assertAlmostEqual(self.behavior.sensor_voltage_v(14.0), expected_high)
        self.assertLessEqual(self.behavior.sensor_voltage_v(0.0), 5.0)

    def test_r1h_is_configurable_from_zero_to_ten_kilohms(self):
        config = dict(self.behavior.config, ph_r1h_ohms=0)
        self.behavior.configure(config)
        self.assertEqual(self.behavior.ph_r1h_ohms, 0)
        with self.assertRaises(ValueError):
            self.behavior.configure(dict(self.behavior.config, ph_r1h_ohms=10001))


class ORPSensorBehaviorTests(unittest.TestCase):
    def setUp(self):
        self.behavior = ORPSensorBehavior(load_profile()["node_configuration"])

    def test_orp_transfer_and_default_5k1_10k_divider(self):
        self.assertAlmostEqual(self.behavior.sensor_voltage_v(0), 2.5)
        self.assertAlmostEqual(self.behavior.sensor_voltage_v(1000), 1.5)
        self.assertAlmostEqual(self.behavior.sensor_voltage_v(-1000), 3.5)
        self.assertEqual(self.behavior.adc_voltage_mv(0), 1656)
        self.assertEqual(self.behavior.adc_voltage_mv(2000), 331)
        self.assertEqual(self.behavior.adc_voltage_mv(-2000), 2980)

    def test_orp_divider_values_are_configurable(self):
        self.behavior.configure({
            "orp_divider_top_resistor_ohms": 10000,
            "orp_divider_bottom_resistor_ohms": 5100,
        })
        self.assertEqual(self.behavior.adc_voltage_mv(0), 844)

    def test_invalid_orp_and_divider_values_are_rejected(self):
        with self.assertRaises(ValueError):
            self.behavior.adc_voltage_mv(2001)
        with self.assertRaises(ValueError):
            self.behavior.configure({
                "orp_divider_top_resistor_ohms": 0,
                "orp_divider_bottom_resistor_ohms": 10000,
            })


class PoolNodeBehaviorTests(unittest.TestCase):
    def test_native_snapshot_maps_gpio_levels_to_actor_ids(self):
        behavior = PoolNodeBehavior()
        self.assertEqual(
            behavior.actors_from_native_levels(bytes((1, 0))),
            {"peristaltic1": True, "peristaltic2": False},
        )

    def test_qemu_gpio_output_bits_map_to_actor_ids(self):
        behavior = PoolNodeBehavior()
        self.assertEqual(
            behavior.actors_from_qemu_gpio({"b": 0b10}),
            {"peristaltic1": False, "peristaltic2": True},
        )

    def test_qemu_analog_adapter_applies_node_behavior_to_adc(self):
        class FakeQmp:
            def __init__(self):
                self.commands = []

            def set_property(self, path, prop, value):
                self.commands.append(("qom-set", {
                    "path": path, "property": prop, "value": value,
                }))

            def get_property(self, path, prop):
                self.commands.append(("qom-get", {"path": path, "property": prop}))
                return {
                    "sensor-voltage-ph": 3.03,
                    "ph-adc-mv": 3030,
                    "sensor-voltage-orp": 2.5,
                    "orp-adc-mv": 1656,
                }[prop]

        qmp = FakeQmp()
        node_configuration = {
            "circuit_supply_voltage_v": 5.0,
            "offset_resistor_ph1_ohms": 4000,
            "gain_resistor_ph2_ohms": 5000,
        }
        adapter = PoolAnalogEnvironment(qmp, node_configuration)
        voltage, millivolts = adapter.set_ph(4.01)
        self.assertAlmostEqual(voltage, 3.03)
        self.assertEqual(millivolts, 3030)
        self.assertEqual(
            qmp.commands,
            [
                ("qom-set", {
                    "path": "/objects/poolmodule",
                    "property": "node-configuration",
                    "value": json.dumps(node_configuration),
                }),
                ("qom-set", {
                    "path": "/objects/poolmodule",
                    "property": "environment-ph",
                    "value": 4.01,
                }),
                ("qom-get", {
                    "path": "/objects/poolmodule",
                    "property": "sensor-voltage-ph",
                }),
                ("qom-get", {
                    "path": "/objects/poolmodule",
                    "property": "ph-adc-mv",
                }),
            ],
        )
        voltage, millivolts = adapter.set_orp(0)
        self.assertAlmostEqual(voltage, 2.5)
        self.assertEqual(millivolts, 1656)
        self.assertEqual(qmp.commands[-3][1]["property"], "environment-orp-mv")
        self.assertEqual(qmp.commands[-2][1]["property"], "sensor-voltage-orp")
        self.assertEqual(qmp.commands[-1][1]["property"], "orp-adc-mv")


if __name__ == "__main__":
    unittest.main()
