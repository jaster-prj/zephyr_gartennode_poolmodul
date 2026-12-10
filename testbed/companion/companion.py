"""Opaque MQTT-to-UDP and UDP-to-MQTT relay for the native-sim testbed."""

import logging
import json
import math
from pathlib import Path
import socket
import sys
import threading
import time
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ipc import decode_frame, encode_frame
from topics import ModuleTopics
from node_behavior import (
    ORPSensorBehavior,
    PHSensorBehavior,
    PoolNodeBehavior,
    load_profile,
)

LOG = logging.getLogger("pool-test-companion")


def _reason_value(reason_code: Any) -> int:
    return int(getattr(reason_code, "value", reason_code))


class MqttSocketCompanion:
    def __init__(
        self,
        client: Any,
        ipc_socket: socket.socket,
        simulator_address: tuple[str, int],
        topics: ModuleTopics,
        node_configuration: dict[str, Any] | None = None,
    ) -> None:
        self.client = client
        self.ipc_socket = ipc_socket
        self.simulator_address = simulator_address
        self.topics = topics
        self.ph_sensor = PHSensorBehavior(
            node_configuration or load_profile()["node_configuration"]
        )
        self.orp_sensor = ORPSensorBehavior(
            node_configuration or load_profile()["node_configuration"]
        )
        self.node_behavior = PoolNodeBehavior()
        self.input_topics = {
            topics.ph_input, topics.orp_input, topics.temperature_environment,
            topics.temperature_rom_id, topics.node_configuration,
        }
        self.state_topics = {
            topics.ph_state, topics.orp_state, topics.peristaltic_gpio_state
        }
        self.connected = False
        self.temperature_rom_payload: bytes | None = None
        self.latest_inputs: dict[str, bytes] = {}
        self.last_model_frames: dict[str, bytes] = {}
        self.last_voltage_states: dict[str, str] = {}
        self.waterpump_running = False
        self.model_lock = threading.RLock()
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message

    def _on_connect(self, client: Any, userdata: Any, flags: Any, reason_code: Any, properties: Any = None) -> None:
        if _reason_value(reason_code) != 0:
            self.connected = False
            LOG.warning("MQTT connection failed: %s", reason_code)
            return
        self.connected = True
        # A clean session and a new subscription cause the broker to replay
        # retained input values after startup or a connection loss.
        client.subscribe([
            (self.topics.ph_input, 1),
            (self.topics.orp_input, 1),
            (self.topics.temperature_environment, 1),
            (self.topics.temperature_rom_id, 1),
            (self.topics.node_configuration, 1),
        ])
        LOG.info("Subscribed to pool environment inputs and node configuration")

    def _on_disconnect(
        self, client: Any, userdata: Any, disconnect_flags: Any, reason_code: Any, properties: Any = None
    ) -> None:
        del client, userdata, disconnect_flags, properties
        self.connected = False
        if _reason_value(reason_code) != 0:
            LOG.info("MQTT connection lost; client will reconnect: %s", reason_code)

    def _on_message(self, client: Any, userdata: Any, message: Any) -> None:
        del client, userdata
        if message.topic not in self.input_topics:
            return
        if message.topic == self.topics.node_configuration:
            try:
                config = json.loads(bytes(message.payload).decode("utf-8"))
                if not isinstance(config, dict):
                    raise ValueError("node configuration must be a JSON object")
                with self.model_lock:
                    self.ph_sensor.configure(config)
                    self.orp_sensor.configure(config)
                rom_id = config.get("water_sensor_rom_id")
                if isinstance(rom_id, str) and len(rom_id) == 16:
                    self.temperature_rom_payload = rom_id.encode("ascii")
                    self.ipc_socket.sendto(
                        encode_frame(
                            self.topics.temperature_rom_id,
                            self.temperature_rom_payload,
                        ),
                        self.simulator_address,
                    )
                LOG.info("Applied Poolmodule pH node configuration")
            except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
                LOG.warning("Ignoring invalid Poolmodule node configuration: %s", exc)
            return
        if message.topic == self.topics.temperature_rom_id:
            # Keep the retained virtual sensor identity available for a module
            # process restart; the companion itself normally stays running.
            self.temperature_rom_payload = bytes(message.payload)
            self._send_model_frame(message.topic, self.temperature_rom_payload)
        else:
            with self.model_lock:
                self.latest_inputs[message.topic] = bytes(message.payload)
        self.recalculate_inputs()

    def _send_model_frame(self, topic: str, payload: bytes) -> None:
        with self.model_lock:
            if self.last_model_frames.get(topic) == payload:
                return
        try:
            self.ipc_socket.sendto(
                encode_frame(topic, payload), self.simulator_address
            )
            with self.model_lock:
                self.last_model_frames[topic] = payload
        except (OSError, TypeError, ValueError):
            LOG.exception("Could not forward modeled input topic %s", topic)

    def recalculate_inputs(self) -> None:
        """Recalculate all cached sensor inputs from the current node model."""
        with self.model_lock:
            inputs = dict(self.latest_inputs)
            is_fluent = self.waterpump_running
        for topic, payload in inputs.items():
            if topic == self.topics.orp_input:
                try:
                    orp = float(payload.decode("ascii").strip())
                    if not math.isfinite(orp):
                        raise ValueError("environment ORP must be finite")
                    with self.model_lock:
                        sensor_voltage = self.orp_sensor.sensor_voltage_v(
                            orp, is_fluent=is_fluent
                        )
                        adc_voltage_mv = self.orp_sensor.adc_voltage_mv(
                            orp, is_fluent=is_fluent
                        )
                    state_topic = self.topics.orp_sensor_voltage_state
                    frame_topic = self.topics.orp_sensor_voltage_input
                except (UnicodeDecodeError, ValueError) as exc:
                    LOG.warning("Ignoring invalid Poolmodule ORP input: %s", exc)
                    continue
            elif topic == self.topics.ph_input:
                try:
                    ph = float(payload.decode("ascii").strip())
                    if not math.isfinite(ph):
                        raise ValueError("environment pH must be finite")
                    with self.model_lock:
                        sensor_voltage = self.ph_sensor.sensor_voltage_v(
                            ph, is_fluent=is_fluent
                        )
                        adc_voltage_mv = self.ph_sensor.adc_voltage_mv(
                            ph, is_fluent=is_fluent
                        )
                    state_topic = self.topics.ph_sensor_voltage_state
                    frame_topic = self.topics.ph_sensor_voltage_input
                except (UnicodeDecodeError, ValueError) as exc:
                    LOG.warning("Ignoring invalid Poolmodule pH input: %s", exc)
                    continue
            else:
                self._send_model_frame(topic, payload)
                continue

            state = f"{sensor_voltage:.3f}"
            with self.model_lock:
                publish_state = self.last_voltage_states.get(state_topic) != state
                self.last_voltage_states[state_topic] = state
            if publish_state:
                self.client.publish(state_topic, state, qos=1, retain=True)
            self._send_model_frame(
                frame_topic, str(adc_voltage_mv).encode("ascii")
            )

    def serve(self, stop: Any) -> None:
        """Publish simulator state events until the supplied stop event is set."""
        next_rom_replay = 0.0
        next_model_tick = time.monotonic()
        while not stop.is_set():
            now = time.monotonic()
            if now >= next_model_tick:
                self.recalculate_inputs()
                next_model_tick = now + 0.01
            if (
                self.connected
                and self.temperature_rom_payload is not None
                and now >= next_rom_replay
            ):
                try:
                    self.ipc_socket.sendto(
                        encode_frame(
                            self.topics.temperature_rom_id,
                            self.temperature_rom_payload,
                        ),
                        self.simulator_address,
                    )
                except OSError:
                    LOG.exception("Could not replay the virtual DS18B20 ROM ID")
                next_rom_replay = now + 1.0
            try:
                datagram, _ = self.ipc_socket.recvfrom(65536)
            except socket.timeout:
                continue
            except OSError:
                if stop.is_set():
                    break
                raise
            try:
                frame = decode_frame(datagram)
            except ValueError:
                LOG.warning("Ignoring malformed simulator datagram")
                continue
            if frame.topic not in self.state_topics and not frame.topic.startswith(
                self.topics.actor_state.removesuffix("#")
            ):
                LOG.warning("Ignoring unsupported simulator state topic %s", frame.topic)
                continue
            if frame.topic == self.topics.peristaltic_gpio_state:
                try:
                    states = self.node_behavior.actors_from_native_levels(frame.payload)
                except ValueError:
                    LOG.warning("Ignoring invalid peristaltic GPIO snapshot")
                    continue
                for actor_id, running in states.items():
                    self.client.publish(
                        f"{self.topics.actor_state.removesuffix('#')}{actor_id}",
                        "RUNNING" if running else "NOT RUNNING",
                        qos=1,
                        retain=True,
                    )
                continue
            waterpump_topic = (
                f"{self.topics.actor_state.removesuffix('#')}waterpump"
            )
            if frame.topic == waterpump_topic:
                try:
                    payload = frame.payload.decode("ascii").strip().upper()
                except UnicodeDecodeError:
                    LOG.warning("Ignoring invalid waterpump state payload")
                else:
                    if payload in ("ON", "RUNNING"):
                        running = True
                    elif payload in ("OFF", "NOT RUNNING"):
                        running = False
                    else:
                        LOG.warning("Ignoring unknown waterpump state %r", payload)
                        running = self.waterpump_running
                    with self.model_lock:
                        changed = self.waterpump_running != running
                        self.waterpump_running = running
                    if changed:
                        self.recalculate_inputs()
            # Measurement ownership remains in the firmware. Do not decode,
            # normalize, or otherwise transform the MQTT payload.
            is_actor_state = frame.topic.startswith(
                self.topics.actor_state.removesuffix("#")
            )
            self.client.publish(
                frame.topic,
                frame.payload,
                qos=1,
                retain=is_actor_state,
            )


def run_from_environment() -> None:
    import os
    import threading

    import paho.mqtt.client as mqtt

    garden_id = os.environ["GARDEN_ID"]
    module_id = os.environ["MODULE_ID"]
    broker_host = os.environ.get("MQTT_HOST", "mosquitto")
    broker_port = int(os.environ.get("MQTT_PORT", "1883"))
    sim_host = os.environ.get("SIMULATOR_HOST", "127.0.0.1")
    sim_port = int(os.environ.get("SIMULATOR_IPC_PORT", "46003"))
    companion_port = int(os.environ.get("COMPANION_IPC_PORT", "46004"))
    client_id = os.environ.get("MQTT_CLIENT_ID", f"pool-{module_id}-test")

    ipc_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    ipc_socket.bind(("0.0.0.0", companion_port))
    ipc_socket.settimeout(0.01)
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id, clean_session=True)
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    relay = MqttSocketCompanion(
        client,
        ipc_socket,
        (sim_host, sim_port),
        ModuleTopics.for_module(garden_id, module_id),
    )
    stop = threading.Event()
    try:
        client.connect(broker_host, broker_port, keepalive=30)
        client.loop_start()
        relay.serve(stop)
    finally:
        stop.set()
        client.loop_stop()
        client.disconnect()
        ipc_socket.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run_from_environment()
