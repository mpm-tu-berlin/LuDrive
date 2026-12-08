"""Bluetooth address notations used around the HyDrive car.

The original HyDrive Control Suite shows the car's address as the 6 raw
BGAPI bytes in wire order (least-significant byte first), hex, no
separators. That is the MAC address with its bytes reversed:

    old UI "73037F800700"  ==  MAC 00:07:80:7F:03:73

00:07:80 is the IEEE OUI of Bluegiga Technologies (the BLE module inside the
car), so every car's old-UI ID ends in "800700".

macOS never exposes MAC addresses to apps; bleak reports a per-Mac random
UUID there instead, which cannot be converted to or from either notation.
"""

from __future__ import annotations

import re

BLUEGIGA_OUI = "00:07:80"

_MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5}$")
_LEGACY_RE = re.compile(r"^[0-9A-Fa-f]{12}$")
_UUID_RE = re.compile(r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$")


def is_mac(s: str) -> bool:
    return bool(_MAC_RE.match(s.strip()))


def is_legacy_id(s: str) -> bool:
    return bool(_LEGACY_RE.match(s.strip()))


def is_os_uuid(s: str) -> bool:
    return bool(_UUID_RE.match(s.strip()))


def mac_from_legacy(legacy: str) -> str:
    """'73037F800700' -> '00:07:80:7F:03:73'"""
    s = legacy.strip()
    if not is_legacy_id(s):
        raise ValueError(
            f"{legacy!r} is not an old-UI address: expected 12 hex digits (6 bytes), "
            f"got {len(s)} characters")
    pairs = [s[i:i + 2] for i in range(0, 12, 2)]
    return ":".join(reversed(pairs)).upper()


def legacy_from_mac(mac: str) -> str:
    """'00:07:80:7F:03:73' -> '73037F800700'"""
    if not is_mac(mac):
        raise ValueError(f"{mac!r} is not a MAC address")
    return "".join(reversed(re.split(r"[:-]", mac.strip()))).upper()


def is_bluegiga(mac: str | None) -> bool:
    return bool(mac) and is_mac(mac) and mac.upper().replace("-", ":").startswith(BLUEGIGA_OUI)


def normalize_user_address(addr: str) -> str:
    """Accept MAC, old-UI ID or macOS UUID; return what bleak expects."""
    a = addr.strip()
    if is_legacy_id(a):
        return mac_from_legacy(a)
    if is_mac(a):
        return a.upper().replace("-", ":")
    if is_os_uuid(a):
        return a.upper()
    raise ValueError(
        f"Unrecognised address {addr!r}. Use a MAC (00:07:80:7F:03:73), the old HyDrive UI "
        f"notation (73037F800700, 12 hex digits) or, on macOS, the UUID shown by `discover`.")
