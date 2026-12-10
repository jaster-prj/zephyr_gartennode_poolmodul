"""QMP adapter for the shared Poolmodule GPIO node behavior."""

from __future__ import annotations

import json
from typing import Any


class PoolAnalogEnvironment:
    """Forward unchanged environment/config values to the QEMU behavior device."""

    def __init__(
        self,
        qmp: Any,
        node_configuration: dict[str, Any] | None = None,
    ):
        self.qmp = qmp
        self.path = "/objects/poolmodule"
        self.configure(node_configuration or {})

    def configure(self, node_configuration: dict[str, Any]) -> None:
        self.qmp.set_property(
            self.path, "node-configuration", json.dumps(node_configuration)
        )

    def set_ph(self, ph: float) -> tuple[float, int]:
        self.qmp.set_property(self.path, "environment-ph", ph)
        return (
            float(self.qmp.get_property(self.path, "sensor-voltage-ph")),
            int(self.qmp.get_property(self.path, "ph-adc-mv")),
        )

    def set_orp(self, orp_mv: float) -> tuple[float, int]:
        self.qmp.set_property(self.path, "environment-orp-mv", orp_mv)
        return (
            float(self.qmp.get_property(self.path, "sensor-voltage-orp")),
            int(self.qmp.get_property(self.path, "orp-adc-mv")),
        )


class PoolGpioEnvironment:
    def __init__(self, qmp: Any):
        self.qmp = qmp

    def actor_states(self) -> dict[str, bool]:
        return {
            "peristaltic1": bool(self.qmp.get_property(
                "/objects/poolmodule", "actor-peristaltic1-running"
            )),
            "peristaltic2": bool(self.qmp.get_property(
                "/objects/poolmodule", "actor-peristaltic2-running"
            )),
        }
