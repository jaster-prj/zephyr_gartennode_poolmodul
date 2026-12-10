import json
import threading
import unittest
from types import SimpleNamespace

from companion import MqttSocketCompanion
from ipc import decode_frame, encode_frame
from node_behavior import load_profile
from topics import ModuleTopics


class FakeSocket:
    def __init__(self):
        self.sent = []

    def sendto(self, data, address):
        self.sent.append((data, address))


class FakeClient:
    def __init__(self):
        self.subscriptions = []
        self.publications = []

    def subscribe(self, topics):
        self.subscriptions.append(topics)

    def publish(self, topic, payload, qos, retain):
        self.publications.append((topic, payload, qos, retain))


class CompanionTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient()
        self.sock = FakeSocket()
        self.topics = ModuleTopics.for_module("g1", "pool1")
        self.relay = MqttSocketCompanion(
            self.client, self.sock, ("127.0.0.1", 46003), self.topics
        )
        self.relay.waterpump_running = True

    def test_subscribes_again_after_reconnect(self):
        for _ in range(2):
            self.relay._on_connect(self.client, None, None, 0)
        self.assertEqual(len(self.client.subscriptions), 2)
        self.assertEqual(
            self.client.subscriptions[0],
            [
                (self.topics.ph_input, 1),
                (self.topics.orp_input, 1),
                (self.topics.temperature_environment, 1),
                (self.topics.temperature_rom_id, 1),
                (self.topics.node_configuration, 1),
            ],
        )

    def test_connection_loss_and_reconnect_resubscribe(self):
        self.relay._on_connect(self.client, None, None, 0)
        self.relay._on_disconnect(self.client, None, None, 1)
        self.assertFalse(self.relay.connected)
        self.relay._on_connect(self.client, None, None, 0)
        self.assertTrue(self.relay.connected)
        self.assertEqual(len(self.client.subscriptions), 2)

    def test_models_ph4502c_and_forwards_adc_voltage(self):
        payload = b"7.25"
        message = SimpleNamespace(topic=self.topics.ph_input, payload=payload)
        self.relay._on_message(self.client, None, message)
        frame = decode_frame(self.sock.sent[0][0])
        self.assertEqual(frame.topic, self.topics.ph_sensor_voltage_input)
        self.assertEqual(frame.payload, b"1742")
        self.assertEqual(self.sock.sent[0][1], ("127.0.0.1", 46003))
        self.assertEqual(
            self.client.publications,
            [(self.topics.ph_sensor_voltage_state, "2.630", 1, True)],
        )

    def test_ph_configuration_changes_sensor_voltage_through_two_resistors(self):
        config = {
            "circuit_supply_voltage_v": 5.0,
            "offset_resistor_ph1_ohms": 4000,
            "gain_resistor_ph2_ohms": 5000,
        }
        self.relay._on_message(
            self.client, None,
            SimpleNamespace(
                topic=self.topics.node_configuration,
                payload=json.dumps(config).encode(),
            ),
        )
        self.relay._on_message(
            self.client, None,
            SimpleNamespace(topic=self.topics.ph_input, payload=b"7"),
        )
        frame = decode_frame(self.sock.sent[0][0])
        self.assertEqual(frame.topic, self.topics.ph_sensor_voltage_input)
        self.assertEqual(frame.payload, b"2784")
        self.assertEqual(
            self.client.publications,
            [(self.topics.ph_sensor_voltage_state, "4.203", 1, True)],
        )

    def test_forwards_dashboard_temperature_to_simulator(self):
        payload = b"-4.75"
        self.relay._on_message(
            self.client, None,
            SimpleNamespace(topic=self.topics.temperature_environment, payload=payload),
        )
        frame = decode_frame(self.sock.sent[0][0])
        self.assertEqual(frame.topic, self.topics.temperature_environment)
        self.assertEqual(frame.payload, payload)

    def test_forwards_dashboard_rom_id_to_simulator(self):
        payload = b"2801000000000029"
        self.relay._on_message(
            self.client, None,
            SimpleNamespace(topic=self.topics.temperature_rom_id, payload=payload),
        )
        frame = decode_frame(self.sock.sent[0][0])
        self.assertEqual(frame.topic, self.topics.temperature_rom_id)
        self.assertEqual(frame.payload, payload)

    def test_replays_dashboard_rom_id_after_module_restart(self):
        payload = b"2801000000000029"
        self.relay._on_message(
            self.client, None,
            SimpleNamespace(topic=self.topics.temperature_rom_id, payload=payload),
        )
        self.sock.sent.clear()
        self.relay.connected = True

        stop = threading.Event()

        class RestartingSimulatorSocket(FakeSocket):
            def recvfrom(self, _size):
                stop.set()
                raise TimeoutError

        self.relay.ipc_socket = RestartingSimulatorSocket()
        self.relay.serve(stop)

        frame = decode_frame(self.relay.ipc_socket.sent[0][0])
        self.assertEqual(frame.topic, self.topics.temperature_rom_id)
        self.assertEqual(frame.payload, payload)
        self.assertEqual(
            self.relay.ipc_socket.sent[0][1], ("127.0.0.1", 46003)
        )

    def test_models_orp_transfer_and_divider_before_native_sim_adc(self):
        self.relay._on_message(
            self.client, None,
            SimpleNamespace(topic=self.topics.orp_input, payload=b"0"),
        )
        frame = decode_frame(self.sock.sent[0][0])
        self.assertEqual(frame.topic, self.topics.orp_sensor_voltage_input)
        self.assertEqual(frame.payload, b"1656")
        self.assertEqual(
            self.client.publications,
            [(self.topics.orp_sensor_voltage_state, "2.500", 1, True)],
        )

    def test_node_configuration_updates_orp_divider_and_water_sensor_id(self):
        config = {
            **load_profile()["node_configuration"],
            "orp_divider_top_resistor_ohms": 10000,
            "orp_divider_bottom_resistor_ohms": 5100,
            "water_sensor_rom_id": "2801000000000029",
        }
        self.relay._on_message(
            self.client, None,
            SimpleNamespace(
                topic=self.topics.node_configuration,
                payload=json.dumps(config).encode(),
            ),
        )
        self.assertAlmostEqual(
            self.relay.orp_sensor.adc_voltage_mv(0) / 1000.0, 0.844
        )
        frame = decode_frame(self.sock.sent[0][0])
        self.assertEqual(frame.topic, self.topics.temperature_rom_id)
        self.assertEqual(frame.payload, b"2801000000000029")

    def test_invalid_orp_payload_does_not_change_native_sim_adc(self):
        for payload in (b"", b"not-a-number", b"\x00\xff"):
            self.relay._on_message(
                self.client, None,
                SimpleNamespace(topic=self.topics.orp_input, payload=payload),
            )
        self.assertEqual(self.sock.sent, [])

    def test_sensor_inputs_are_held_until_waterpump_is_running(self):
        self.relay._on_message(
            self.client, None,
            SimpleNamespace(topic=self.topics.ph_input, payload=b"6"),
        )
        self.relay._on_message(
            self.client, None,
            SimpleNamespace(topic=self.topics.orp_input, payload=b"100"),
        )
        flowing_payloads = [decode_frame(item[0]).payload for item in self.sock.sent]

        self.relay.waterpump_running = False
        self.relay._on_message(
            self.client, None,
            SimpleNamespace(topic=self.topics.ph_input, payload=b"9"),
        )
        self.relay._on_message(
            self.client, None,
            SimpleNamespace(topic=self.topics.orp_input, payload=b"900"),
        )
        held_payloads = [decode_frame(item[0]).payload for item in self.sock.sent]
        self.assertEqual(held_payloads[-2:], flowing_payloads)

        self.relay.waterpump_running = True
        self.relay.recalculate_inputs()
        updated_payloads = [decode_frame(item[0]).payload for item in self.sock.sent]
        self.assertNotEqual(updated_payloads[-2:], flowing_payloads)

    def test_ignores_unsubscribed_topics(self):
        self.relay._on_message(
            self.client, None, SimpleNamespace(topic="other/topic", payload=b"x")
        )
        self.assertEqual(self.sock.sent, [])

    def test_publishes_simulator_state_payload_unchanged(self):
        topic = self.topics.ph_state

        class ReceivingSocket:
            def __init__(self):
                self.first = True

            def recvfrom(self, _size):
                if self.first:
                    self.first = False
                    return encode_frame(topic, b"\x00 7.25 \xff"), ("127.0.0.1", 0)
                stop.set()
                raise TimeoutError

        # Exercise the state validation and publish path with a one-event socket.
        self.relay.ipc_socket = ReceivingSocket()
        stop = threading.Event()

        def serve_once():
            try:
                self.relay.serve(stop)
            except TimeoutError:
                pass

        serve_once()
        self.assertEqual(
            self.client.publications,
            [(self.topics.ph_state, b"\x00 7.25 \xff", 1, False)],
        )

    def test_retains_pump_actor_state(self):
        topic = f"{self.topics.actor_state.removesuffix('#')}waterpump"

        class ReceivingSocket:
            def __init__(self):
                self.first = True

            def recvfrom(self, _size):
                if self.first:
                    self.first = False
                    return encode_frame(topic, b"ON"), ("127.0.0.1", 0)
                stop.set()
                raise TimeoutError

        self.relay.ipc_socket = ReceivingSocket()
        stop = threading.Event()
        try:
            self.relay.serve(stop)
        except TimeoutError:
            pass
        self.assertTrue(self.relay.waterpump_running)
        self.assertEqual(self.client.publications, [(topic, b"ON", 1, True)])

    def test_native_gpio_snapshot_becomes_peristaltic_actor_states(self):
        topic = self.topics.peristaltic_gpio_state

        class ReceivingSocket:
            def __init__(self):
                self.calls = 0

            def recvfrom(self, _size):
                self.calls += 1
                if self.calls == 1:
                    return encode_frame(topic, b"\x01\x00"), ("127.0.0.1", 0)
                stop.set()
                raise TimeoutError

        self.relay.ipc_socket = ReceivingSocket()
        stop = threading.Event()
        try:
            self.relay.serve(stop)
        except TimeoutError:
            pass
        self.assertEqual(
            self.client.publications,
            [
                (
                    f"{self.topics.actor_state.removesuffix('#')}peristaltic1",
                    "RUNNING",
                    1,
                    True,
                ),
                (
                    f"{self.topics.actor_state.removesuffix('#')}peristaltic2",
                    "NOT RUNNING",
                    1,
                    True,
                ),
            ],
        )


if __name__ == "__main__":
    unittest.main()
