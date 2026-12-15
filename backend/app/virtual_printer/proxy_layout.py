"""Stable network layout of the OrcaSlicer proxy printers.

Each internal row owns a ``proxy_slot``; everything derives from it, so the proxy service,
the provision file and the launcher's forwarders agree without talking to each other:

* a block of 200 ports at ``BASE_PORT + 200 * slot``: primary MQTT +1, FTPS +2, camera +3, passive
  +10..+19; secondary the same +100;
* two loopback addresses the plugin dials inside the OrcaSlicer container,
  ``127.0.1.(2*slot+1)`` (primary) and ``127.0.1.(2*slot+2)`` (secondary).
"""

from __future__ import annotations

from dataclasses import dataclass

BASE_PORT = 21000
BLOCK = 200
MAX_SLOTS = 50  # 21000 + 200 * 50 stays below the ephemeral port range
PRIMARY, SECONDARY = "primary", "secondary"


@dataclass(frozen=True)
class Layout:
    role: str
    ip: str
    mqtt: int
    ftps: int
    pasv_min: int
    pasv_max: int
    camera: int = 0

    def as_dict(self, serial: str) -> dict:
        return {
            "serial": serial,
            "ip": self.ip,
            "mqtt": self.mqtt,
            "ftps": self.ftps,
            "camera": self.camera,
            "pasv": [self.pasv_min, self.pasv_max],
        }


def layout(slot: int, role: str) -> Layout:
    if not 0 <= slot < MAX_SLOTS:
        raise ValueError(f"proxy slot {slot} out of range")
    off = 100 if role == SECONDARY else 0
    base = BASE_PORT + BLOCK * slot + off
    return Layout(
        role=role,
        ip=f"127.0.1.{2 * slot + (2 if role == SECONDARY else 1)}",
        mqtt=base + 1,
        ftps=base + 2,
        pasv_min=base + 10,
        pasv_max=base + 19,
        camera=base + 3,
    )
