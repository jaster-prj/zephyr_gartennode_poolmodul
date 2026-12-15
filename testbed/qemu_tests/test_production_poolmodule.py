"""Standalone production pool-module sensor and calibration test cases."""

import os
import json
from contextlib import contextmanager
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
QEMU_REPO = ROOT.parent / "zephyr_gartennode_qemu"
sys.path.insert(0, str(ROOT / "testbed"))
sys.path.insert(0, str(QEMU_REPO / "tools"))
from udp_can_protocol import CanFrame, decode, encode  # noqa: E402
from qemu_support.gpio_environment import (  # noqa: E402
    PoolAnalogEnvironment,
    PoolGpioEnvironment,
)

QEMU = Path(os.environ.get("QEMU_SYSTEM_ARM", QEMU_REPO / "build/qemu-system-arm"))
FIRMWARE = os.environ.get("GARTENNODE_FIRMWARE")
NODE_ID = int(os.environ.get("GARTENNODE_NODE_ID", "9"), 0)
BOOT_VECTOR_OFFSET = os.environ.get("GARTENNODE_BOOT_VECTOR_OFFSET", "0x10400")


class ProductionPoolSensorsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not FIRMWARE or not Path(FIRMWARE).is_file():
            raise unittest.SkipTest("set GARTENNODE_FIRMWARE to a pool firmware ELF")
        if not QEMU.is_file():
            raise unittest.SkipTest(f"QEMU binary not found: {QEMU}")

    @contextmanager
    def _running_firmware(self, ph_mv=1650, orp_mv=1320, temperature_c=23.125):
        with tempfile.TemporaryDirectory(prefix="pool-prod-", dir="/tmp") as temp:
            flash = Path(temp) / "w25q128.img"
            flash.write_bytes(b"\xff" * (16 * 1024 * 1024))
            qmp_path = Path(temp) / "qmp.sock"

            peer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            peer.bind(("127.0.0.1", 0))
            peer.settimeout(0.1)
            probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            probe.bind(("127.0.0.1", 0))
            local_port = probe.getsockname()[1]
            probe.close()

            qemu = subprocess.Popen(
                [
                    str(QEMU), "-M",
                    f"gartennode,canbus=bus0,boot-vector-offset={BOOT_VECTOR_OFFSET}",
                    "-object", "can-bus,id=bus0",
                    "-object",
                    f"can-host-udp,id=udp0,canbus=bus0,host=127.0.0.1,"
                    f"port={peer.getsockname()[1]},local-port={local_port}",
                    "-drive", f"if=pflash,index=0,format=raw,file={flash}",
                    "-kernel", FIRMWARE, "-nographic",
                    "-monitor", "none",
                    "-qmp", f"unix:{qmp_path},server=on,wait=off",
                    "-S", "-icount", "shift=0,sleep=off",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            qmp = None
            try:
                deadline = time.monotonic() + 5
                while not qmp_path.exists() and time.monotonic() < deadline:
                    if qemu.poll() is not None:
                        self.fail(f"QEMU exited: {qemu.stderr.read().decode(errors='replace')}")
                    time.sleep(0.01)
                self.assertTrue(qmp_path.exists(), "QMP socket did not appear")
                qmp = QMPClient(str(qmp_path))
                qmp.execute(
                    "object-add",
                    {
                        "qom-type": "gartennode-poolmodule-behavior",
                        "id": "poolmodule",
                    },
                )
                qmp.set_property("/machine/soc/adc1", "input-mv-7", ph_mv)
                qmp.set_property("/machine/soc/adc1", "input-mv-8", orp_mv)
                qmp.set_property("/machine/soc/w1", "rom-id-0", int("281111111111117e", 16))
                qmp.set_property(
                    "/machine/soc/w1", "temperature-milli-c-0",
                    round(temperature_c * 1000),
                )
                qmp.execute("cont")
                self._sdo_download(peer, local_port, 0x2102, 0, 1, 1)
                yield peer, local_port, qmp
            finally:
                if qmp is not None:
                    qmp.close()
                qemu.terminate()
                try:
                    qemu.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    qemu.kill()
                    qemu.wait()
                if qemu.stdout and not qemu.stdout.closed:
                    qemu.stdout.close()
                peer.close()

    def test_ph_sensor_input_edges_update_measurement(self):
        with self._running_firmware(ph_mv=1650) as (peer, port, qmp):
            self._wait_float_equal(peer, port, 0x2109, 7.0)
            for voltage_mv, expected in ((0, 0.0), (3300, 14.0)):
                qmp.set_property("/machine/soc/adc1", "input-mv-7", voltage_mv)
                self._wait_float_equal(peer, port, 0x2109, expected)

    def test_environment_ph_is_mapped_through_node_behavior_to_qemu_adc(self):
        with self._running_firmware(ph_mv=2500) as (peer, port, qmp):
            self._sdo_download(peer, port, 0x2104, 0, 1, 1)
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                output = qmp.get_property("/machine/soc/gpioa", "output-state")
                if output & (1 << 1):
                    break
                time.sleep(0.01)
            self.assertTrue(output & (1 << 1), "waterpump GPIO did not turn on")

            environment = PoolAnalogEnvironment(qmp)
            sensor_voltage, adc_mv = environment.set_ph(7.0)
            self.assertAlmostEqual(sensor_voltage, 2.675, places=3)
            self.assertEqual(adc_mv, 1771)
            self.assertEqual(
                qmp.get_property("/machine/soc/adc1", "input-mv-7"), adc_mv
            )
            sensor_voltage, adc_mv = environment.set_ph(4.01)
            self.assertAlmostEqual(sensor_voltage, 3.205, places=3)
            self.assertEqual(adc_mv, 2123)
            self.assertEqual(
                qmp.get_property("/machine/soc/adc1", "input-mv-7"), adc_mv
            )

    def test_node_configuration_json_changes_qemu_ph_behavior(self):
        with self._running_firmware() as (_peer, _port, qmp):
            environment = PoolAnalogEnvironment(qmp, {
                "offset_resistor_ph1_ohms": 2550,
            })
            voltage, adc_mv = environment.set_ph(7.0)
            self.assertAlmostEqual(voltage, 5.0, places=3)
            self.assertEqual(adc_mv, 3300)
            self.assertEqual(
                qmp.get_property("/machine/soc/adc1", "input-mv-7"), adc_mv
            )

    def test_orp_sensor_input_updates_measurement(self):
        with self._running_firmware(orp_mv=1320) as (peer, port, qmp):
            self.assertAlmostEqual(self._wait_signed16(peer, port, 0x2113), 0, delta=2)
            for voltage_mv, expected_orp in ((1500, -180), (1140, 180)):
                qmp.set_property("/machine/soc/adc1", "input-mv-8", voltage_mv)
                self._wait_signed16_equal(peer, port, 0x2113, expected_orp, delta=2)

    def test_temperature_input_updates_measurement(self):
        with self._running_firmware(temperature_c=23.125) as (peer, port, qmp):
            self._wait_float_equal(peer, port, 0x2117, 23.125)
            for temperature in (-5.5, 30.25):
                qmp.set_property(
                    "/machine/soc/w1", "temperature-milli-c-0",
                    round(temperature * 1000),
                )
                self._wait_float_equal(peer, port, 0x2117, temperature)

    def test_peristaltic_gpio_outputs_report_actor_running_states(self):
        with self._running_firmware() as (peer, port, qmp):
            node = PoolGpioEnvironment(qmp)
            self.assertEqual(
                node.actor_states(),
                {"peristaltic1": False, "peristaltic2": False},
            )
            self._sdo_download(peer, port, 0x2118, 1, 1, 1)
            self.assertEqual(
                node.actor_states(),
                {"peristaltic1": True, "peristaltic2": False},
            )
            self._sdo_download(peer, port, 0x2118, 2, 1, 1)
            self.assertEqual(
                node.actor_states(),
                {"peristaltic1": True, "peristaltic2": True},
            )
            self._sdo_download(peer, port, 0x2118, 1, 0, 1)
            self.assertEqual(
                node.actor_states(),
                {"peristaltic1": False, "peristaltic2": True},
            )

    def test_ph_calibration_points_recalculate_measurement(self):
        with self._running_firmware(ph_mv=1650) as (peer, port, _qmp):
            raw = self._wait_nonzero(peer, port, 0x2105, 2)
            initial = self._wait_float(peer, port, 0x2109)
            self.assertAlmostEqual(initial, 7.0, delta=0.15)
            # At the first calibration ADC value, changing the first point
            # directly changes the measured pH.
            self._sdo_download(peer, port, 0x2106, 1, 80, 1)
            expected = 8.0 + ((raw - 2048) * (14.0 / 3500.0))
            self._wait_float_equal(peer, port, 0x2109, expected)

    def test_orp_calibration_offset_recalculates_measurement(self):
        with self._running_firmware(orp_mv=1320) as (peer, port, _qmp):
            self.assertAlmostEqual(self._wait_signed16(peer, port, 0x2113), 0, delta=2)
            self._sdo_download(peer, port, 0x2111, 0, 125, 2)
            self._wait_signed16_equal(peer, port, 0x2113, -125, delta=2)

    def _exchange(self, peer, port, index, subindex, request, command):
        packet = encode(CanFrame(0x600 + NODE_ID, 8, 0, request.ljust(8, b"\0")))
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            peer.sendto(packet, ("127.0.0.1", port))
            peer.settimeout(0.2)
            try:
                frame = decode(peer.recvfrom(128)[0])
            except socket.timeout:
                continue
            if frame.can_id != 0x580 + NODE_ID or frame.dlc != 8:
                continue
            if frame.data[1:4] != index.to_bytes(2, "little") + bytes((subindex,)):
                continue
            if frame.data[0] == 0x80:
                self.fail(f"SDO abort 0x{int.from_bytes(frame.data[4:8], 'little'):08x} at {index:04x}")
            if frame.data[0] == command or (
                command == 0x43 and frame.data[0] & 0xE0 == 0x40
            ):
                return frame.data
        self.fail(f"SDO timeout at {index:04x}:{subindex:02x}")

    def _upload(self, peer, port, index, subindex=0):
        req = b"\x40" + index.to_bytes(2, "little") + bytes((subindex,))
        return self._exchange(peer, port, index, subindex, req, 0x43)[4:8]

    def _sdo_download(self, peer, port, index, subindex, value, size):
        command = {1: 0x2F, 2: 0x2B, 4: 0x23}[size]
        req = bytes((command,)) + index.to_bytes(2, "little") + bytes((subindex,))
        self._exchange(peer, port, index, subindex, req + value.to_bytes(size, "little"), 0x60)

    def _wait_bootup(self, peer):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            try:
                frame = decode(peer.recvfrom(128)[0])
            except socket.timeout:
                continue
            if frame.can_id == 0x700 + NODE_ID and frame.data == b"\0":
                return
        self.fail("CANopen boot-up not observed")

    def _wait_float(self, peer, port, index):
        return struct.unpack("<f", self._upload(peer, port, index))[0]

    def _wait_float_equal(self, peer, port, index, expected):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            if abs(self._wait_float(peer, port, index) - expected) < 0.06:
                return
        self.fail(f"{index:04x} did not reach {expected}")

    def _wait_nonzero(self, peer, port, index, size):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            value = int.from_bytes(self._upload(peer, port, index)[:size], "little")
            if value:
                return value
        self.fail(f"{index:04x} remained zero")

    def _wait_changed(self, peer, port, index, previous):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            value = int.from_bytes(self._upload(peer, port, index)[:2], "little")
            if value != previous:
                return value
        self.fail(f"{index:04x} did not change")

    def _wait_signed16(self, peer, port, index):
        return int.from_bytes(self._upload(peer, port, index)[:2], "little", signed=True)

    def _wait_signed16_equal(self, peer, port, index, expected, delta=0):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            value = self._wait_signed16(peer, port, index)
            if abs(value - expected) <= delta:
                return value
        self.fail(f"{index:04x} did not reach {expected}; last value={value}")


class QMPClient:
    """Minimal synchronous QMP control client for sensor properties."""

    def __init__(self, path):
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.socket.settimeout(3)
        self.socket.connect(path)
        self.reader = self.socket.makefile("r", encoding="utf-8")
        self._read()
        self.execute("qmp_capabilities")

    def _read(self):
        while True:
            response = json.loads(self.reader.readline())
            if "event" not in response:
                return response

    def execute(self, command, arguments=None):
        request = {"execute": command}
        if arguments is not None:
            request["arguments"] = arguments
        self.socket.sendall((json.dumps(request) + "\r\n").encode())
        response = self._read()
        if "error" in response:
            raise RuntimeError(f"QMP {command}: {response['error']}")
        return response.get("return")

    def set_property(self, path, name, value):
        self.execute("qom-set", {"path": path, "property": name, "value": value})

    def get_property(self, path, name):
        return self.execute("qom-get", {"path": path, "property": name})

    def close(self):
        self.reader.close()
        self.socket.close()


if __name__ == "__main__":
    unittest.main()
