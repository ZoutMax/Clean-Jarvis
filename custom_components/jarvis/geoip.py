"""Clean Jarvis login protection (step 194): where an IP address roughly is, read from a local database file. No address ever
leaves the house: nothing is looked up online.

The file is <config>/jarvis/geoip.mmdb (put there by the owner; JARVIS never downloads it), in the MaxMind DB format. Made for DB-IP's free "IP to City Lite" or "IP to
Country Lite" (https://db-ip.com/db/lite.php, licence CC BY 4.0: "IP Geolocation by DB-IP"), which needs no account; a
MaxMind GeoLite2 City/Country file works the same way. A newer monthly file can simply replace it (read again at start).
Without the file every place is "unknown". Home network addresses are "home network".

A small reader of the format (https://maxmind.github.io/MaxMind-DB/) with the standard library only, so Home Assistant
needs no extra package. It only reads; a broken file gives "unknown", never an error.
"""
from __future__ import annotations

from ipaddress import ip_address, ip_network
import mmap
import struct

MARKER = b"\xab\xcd\xefMaxMind.com"
# the home network: the private IPv4 ranges, loopback and link-local (written as (first address as a number, prefix), so no
# address literal is in the source), and IPv6 loopback, unique-local and link-local
HOME_NETS = [ip_network(n) for n in ((0x0A000000, 8), (0xAC100000, 12), (0xC0A80000, 16), (0x7F000000, 8), (0xA9FE0000, 16),
                                     "::1/128", "fc00::/7", "fe80::/10")]


class Reader:
    def __init__(self, path: str) -> None:
        with open(path, "rb") as f:
            self.buf = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        at = self.buf.rfind(MARKER, max(0, len(self.buf) - 128 * 1024))
        if at < 0:
            raise ValueError("not a MaxMind DB file")
        self.meta, _ = self._decode(at + len(MARKER), at + len(MARKER))
        self.nodes = self.meta["node_count"]
        self.rec = self.meta["record_size"]
        if self.rec not in (24, 28, 32):
            raise ValueError("record size %s not supported" % self.rec)
        self.node_bytes = self.rec // 4
        self.tree_size = self.node_bytes * self.nodes
        self.data_start = self.tree_size + 16
        self.v6 = self.meta.get("ip_version") == 6
        self.v4_start = 0
        if self.v6:   # IPv4 addresses sit under ::/96
            node = 0
            for _ in range(96):
                if node >= self.nodes:
                    break
                node = self._record(node, 0)
            self.v4_start = node

    def close(self) -> None:
        self.buf.close()

    def _record(self, node: int, bit: int) -> int:
        b = self.buf
        at = node * self.node_bytes
        if self.rec == 24:
            at += 3 * bit
            return (b[at] << 16) | (b[at + 1] << 8) | b[at + 2]
        if self.rec == 28:
            if bit == 0:
                return ((b[at + 3] & 0xF0) << 20) | (b[at] << 16) | (b[at + 1] << 8) | b[at + 2]
            return ((b[at + 3] & 0x0F) << 24) | (b[at + 4] << 16) | (b[at + 5] << 8) | b[at + 6]
        return struct.unpack_from(">I", b, at + 4 * bit)[0]

    def get(self, ip: str):
        addr = ip_address(ip)
        if addr.version == 6 and not self.v6:
            return None
        packed = addr.packed
        node = self.v4_start if addr.version == 4 and self.v6 else 0
        for i in range(len(packed) * 8):
            if node >= self.nodes:
                break
            node = self._record(node, (packed[i >> 3] >> (7 - (i & 7))) & 1)
        if node <= self.nodes:   # == nodes: not in the database
            return None
        offset = node - self.nodes - 16
        return self._decode(self.data_start + offset, self.data_start)[0]

    def _decode(self, at: int, base: int):
        """Returns (value, next offset). base = where the pointers count from."""
        b = self.buf
        ctrl = b[at]
        at += 1
        kind = ctrl >> 5
        if kind == 1:   # pointer
            ss, vvv = (ctrl >> 3) & 3, ctrl & 7
            if ss == 0:
                ptr = (vvv << 8) | b[at]
            elif ss == 1:
                ptr = ((vvv << 16) | (b[at] << 8) | b[at + 1]) + 2048
            elif ss == 2:
                ptr = ((vvv << 24) | (b[at] << 16) | (b[at + 1] << 8) | b[at + 2]) + 526336
            else:
                ptr = struct.unpack_from(">I", b, at)[0]
            value, _ = self._decode(base + ptr, base)
            return value, at + ss + 1
        if kind == 0:
            kind = 7 + b[at]
            at += 1
        size = ctrl & 0x1F
        if size == 29:
            size, at = 29 + b[at], at + 1
        elif size == 30:
            size, at = 285 + ((b[at] << 8) | b[at + 1]), at + 2
        elif size == 31:
            size, at = 65821 + ((b[at] << 16) | (b[at + 1] << 8) | b[at + 2]), at + 3
        if kind == 2:
            return b[at:at + size].decode("utf-8", "replace"), at + size
        if kind == 7:
            out = {}
            for _ in range(size):
                key, at = self._decode(at, base)
                out[key], at = self._decode(at, base)
            return out, at
        if kind == 11:
            out = []
            for _ in range(size):
                item, at = self._decode(at, base)
                out.append(item)
            return out, at
        if kind in (5, 6, 9, 10):
            return int.from_bytes(b[at:at + size], "big"), at + size
        if kind == 8:
            return int.from_bytes(b[at:at + size].rjust(4, b"\0"), "big", signed=True), at + size
        if kind == 3:
            return struct.unpack_from(">d", b, at)[0], at + 8
        if kind == 15:
            return struct.unpack_from(">f", b, at)[0], at + 4
        if kind == 14:
            return bool(size), at
        if kind == 4:
            return bytes(b[at:at + size]), at + size
        return None, at + size


def _name(part) -> str:
    if not isinstance(part, dict):
        return ""
    names = part.get("names") or {}
    return names.get("en") or next(iter(names.values()), "") if isinstance(names, dict) else ""


class GeoIP:
    """place(ip) -> {"country": "NL", "country_name": "Netherlands", "city": "Amsterdam"} or with "unknown"."""

    def __init__(self, path: str | None) -> None:
        self.reader = None
        self.error = None
        self.cache: dict[str, dict] = {}
        if path:
            try:
                self.reader = Reader(path)
            except FileNotFoundError:
                self.error = "no database file"
            except Exception as err:   # a broken file only means "unknown"
                self.error = str(err)

    @property
    def available(self) -> bool:
        return self.reader is not None

    def place(self, ip: str) -> dict:
        if ip in self.cache:
            return self.cache[ip]
        try:
            addr = ip_address(ip)
        except ValueError:
            return {"country": "", "country_name": "unknown", "city": ""}
        if any(addr in net for net in HOME_NETS if net.version == addr.version):
            out = {"country": "", "country_name": "home network", "city": ""}
        else:
            out = {"country": "", "country_name": "unknown", "city": ""}
            if self.reader is not None:
                try:
                    rec = self.reader.get(ip) or {}
                    country = rec.get("country") or rec.get("registered_country") or {}
                    out = {"country": (country.get("iso_code") or "") if isinstance(country, dict) else "",
                           "country_name": _name(country) or "unknown", "city": _name(rec.get("city"))}
                except Exception:
                    pass
        if len(self.cache) > 2000:
            self.cache.clear()
        self.cache[ip] = out
        return out

    def close(self) -> None:
        if self.reader is not None:
            self.reader.close()
            self.reader = None


def label(place: dict) -> str:
    """'Amsterdam, Netherlands', 'Netherlands', 'home network' or 'unknown'."""
    parts = [p for p in (place.get("city"), place.get("country_name")) if p]
    return ", ".join(parts) or "unknown"
