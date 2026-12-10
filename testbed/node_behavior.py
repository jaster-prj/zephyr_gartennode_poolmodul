"""Hardware-independent Poolmodule analog node behavior."""

from __future__ import annotations

import json
import ctypes
import hashlib
import math
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
MODEL_SOURCE = ROOT / "pool_model" / "pool_model.c"
MODEL_HEADER = ROOT / "pool_model" / "pool_model.h"


class _PoolConfig(ctypes.Structure):
    _fields_ = [(name, ctypes.c_double) for name in (
        "supply_v", "ph_sensor", "ph_r1h_ohms", "ph_rh2_ohms",
        "ph_adc_dev1_ohms", "ph_adc_dev2_ohms",
        "orp_adc_dev1_ohms", "orp_adc_dev2_ohms",
    )]


class _PoolOutput(ctypes.Structure):
    _fields_ = [("sensor_voltage_v", ctypes.c_double), ("adc_voltage_mv", ctypes.c_uint32)]


def _load_model():
    configured = os.environ.get("POOL_MODEL_LIBRARY")
    if configured:
        path = Path(configured)
    else:
        digest = hashlib.sha256(MODEL_SOURCE.read_bytes() + MODEL_HEADER.read_bytes()).hexdigest()[:16]
        cache = Path(tempfile.gettempdir()) / "zephyr-pool-model"
        cache.mkdir(parents=True, exist_ok=True)
        path = cache / f"libpool_model-{digest}.so"
        if not path.is_file():
            subprocess.run([
                os.environ.get("CC", "cc"), "-std=c99", "-O2", "-fPIC", "-shared",
                str(MODEL_SOURCE), "-lm", "-o", str(path),
            ], check=True, capture_output=True, text=True)
    lib = ctypes.CDLL(str(path))
    for fn in ("pool_sensor_model_ph", "pool_sensor_model_orp"):
        function = getattr(lib, fn)
        function.argtypes = [
            ctypes.POINTER(_PoolConfig), ctypes.c_double, ctypes.c_bool,
            ctypes.POINTER(_PoolOutput),
        ]
        function.restype = ctypes.c_int
    return lib


_MODEL = _load_model()


def _config_from_values(supply, ph1, ph2, orp_top, orp_bottom):
    return _PoolConfig(supply, 59.16, ph1, ph2, 5100.0, 10000.0, orp_top, orp_bottom)


def load_profile() -> dict[str, Any]:
    path = Path(__file__).resolve().parent / "profiles" / "poolmodule.json"
    profile = json.loads(path.read_text(encoding="utf-8"))
    if profile.get("name") != "poolmodule":
        raise ValueError(f"invalid Poolmodule node profile: {path}")
    return profile


class PHSensorBehavior:
    """Model the PH-4502C output, PH1/PH2 resistors, and ADC divider."""

    def __init__(self, config: dict[str, Any]):
        self.configure(config)

    def configure(self, config: dict[str, Any]) -> None:
        candidate = dict(config)
        if candidate.get("ph_r1h_ohms") is None:
            candidate["ph_r1h_ohms"] = candidate.get(
                "offset_resistor_ph1_ohms", 9200
            )
        if candidate.get("gain_resistor_ph2_ohms") is None:
            candidate["gain_resistor_ph2_ohms"] = 10000
        supply = self._number(candidate, "circuit_supply_voltage_v", 0.1, 12.0)
        # PH1 is modeled as an offset divider against a fixed 5.1 kΩ leg.
        # PH2 adjusts the amplifier gain inversely against its 10 kΩ nominal.
        r1h = self._number(
            candidate, "ph_r1h_ohms", 0.0, 10000.0
        )
        gain_resistor = self._number(
            candidate, "gain_resistor_ph2_ohms", 1.0, 10000.0
        )
        self.config = candidate
        self.supply_voltage_v = supply
        self.ph_r1h_ohms = r1h
        self.gain_resistor_ph2_ohms = gain_resistor
        self._model_config = _config_from_values(
            supply, r1h, gain_resistor, 5100.0, 10000.0
        )

    @staticmethod
    def _number(config: dict[str, Any], key: str, minimum: float, maximum: float) -> float:
        value = config.get(key)
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or not minimum <= value <= maximum
        ):
            raise ValueError(f"{key} must be between {minimum} and {maximum}")
        return float(value)

    def sensor_voltage_v(self, ph: float, *, is_fluent: bool = True) -> float:
        if isinstance(ph, bool) or not math.isfinite(ph) or not 0.0 <= ph <= 14.0:
            raise ValueError("environment pH must be between 0 and 14")
        output = _PoolOutput()
        if _MODEL.pool_sensor_model_ph(
            ctypes.byref(self._model_config), ph, is_fluent, ctypes.byref(output)
        ):
            raise ValueError("invalid pH sensor model configuration")
        return output.sensor_voltage_v

    def adc_voltage_mv(
        self, ph: float, *, adc_reference_mv: int = 3300, is_fluent: bool = True
    ) -> int:
        output = _PoolOutput()
        if _MODEL.pool_sensor_model_ph(
            ctypes.byref(self._model_config), ph, is_fluent, ctypes.byref(output)
        ):
            raise ValueError("invalid pH sensor model configuration")
        return min(adc_reference_mv, output.adc_voltage_mv)


class ORPSensorBehavior:
    """Model the ORP board transfer and its physical ADC voltage divider."""

    def __init__(self, config: dict[str, Any]):
        self.configure(config)

    def configure(self, config: dict[str, Any]) -> None:
        candidate = dict(config)
        candidate.setdefault("orp_divider_top_resistor_ohms", 5100)
        candidate.setdefault("orp_divider_bottom_resistor_ohms", 10000)
        self.top_resistor_ohms = PHSensorBehavior._number(
            candidate, "orp_divider_top_resistor_ohms", 1.0, 1_000_000.0
        )
        self.bottom_resistor_ohms = PHSensorBehavior._number(
            candidate, "orp_divider_bottom_resistor_ohms", 1.0, 1_000_000.0
        )
        self.config = candidate
        self._model_config = _config_from_values(
            5.0, 5100.0, 10000.0,
            self.top_resistor_ohms, self.bottom_resistor_ohms,
        )

    def sensor_voltage_v(self, orp_mv: float, *, is_fluent: bool = True) -> float:
        """ORP board output: 2.5 V - ORP[mV] / 1000."""
        if (
            isinstance(orp_mv, bool)
            or not isinstance(orp_mv, (int, float))
            or not math.isfinite(orp_mv)
            or not -2000.0 <= orp_mv <= 2000.0
        ):
            raise ValueError("environment ORP must be between -2000 and 2000 mV")
        output = _PoolOutput()
        if _MODEL.pool_sensor_model_orp(
            ctypes.byref(self._model_config), orp_mv, is_fluent,
            ctypes.byref(output),
        ):
            raise ValueError("invalid ORP sensor model configuration")
        return output.sensor_voltage_v

    def adc_voltage_mv(
        self, orp_mv: float, *, adc_reference_mv: int = 3300,
        is_fluent: bool = True,
    ) -> int:
        if (
            isinstance(orp_mv, bool)
            or not isinstance(orp_mv, (int, float))
            or not math.isfinite(orp_mv)
            or not -2000.0 <= orp_mv <= 2000.0
        ):
            raise ValueError("environment ORP must be between -2000 and 2000 mV")
        output = _PoolOutput()
        if _MODEL.pool_sensor_model_orp(
            ctypes.byref(self._model_config), orp_mv, is_fluent,
            ctypes.byref(output),
        ):
            raise ValueError("invalid ORP sensor model configuration")
        return min(adc_reference_mv, output.adc_voltage_mv)


class PoolNodeBehavior:
    """Translate physical GPIO outputs into pool equipment actor states."""

    def __init__(self, profile: dict[str, Any] | None = None):
        self.profile = profile or load_profile()
        self.pumps = self.profile["peristaltic_pumps"]
        actor_ids = [pump["actor_id"] for pump in self.pumps]
        if len(set(actor_ids)) != len(actor_ids):
            raise ValueError("peristaltic pump actor IDs must be unique")

    def actors_from_native_levels(self, levels: bytes | list[int] | tuple[int, ...]) -> dict[str, bool]:
        if len(levels) != len(self.pumps) or any(level not in (0, 1) for level in levels):
            raise ValueError("invalid native-sim peristaltic GPIO snapshot")
        return {
            pump["actor_id"]: bool(level)
            for pump, level in zip(self.pumps, levels)
        }

    def actors_from_qemu_gpio(self, port_outputs: dict[str, int]) -> dict[str, bool]:
        states = {}
        for pump in self.pumps:
            match = re.fullmatch(r"P([A-K])(\d{1,2})", pump["gpio"])
            if not match:
                raise ValueError(f"invalid peristaltic GPIO pin: {pump['gpio']}")
            port, bit = match.groups()
            port_name = port.lower()
            if port_name not in port_outputs:
                raise ValueError(f"missing QEMU GPIO output state for GPIO{port_name}")
            states[pump["actor_id"]] = bool(port_outputs[port_name] & (1 << int(bit)))
        return states
