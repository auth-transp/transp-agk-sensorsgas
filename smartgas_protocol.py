"""
smartGAS ANAREX serial telegram protocol (ANAREX User Manual V2.0, section 11.6).

Pure Python - no Qt, no pyserial - so it can be unit tested without hardware.

Telegram structure (ASCII, one per cycle, default 1 s)::

    SIG1: [<time>|<product>|<version>|<gas>|<value>|<unit>| ... up to 5 channels ]\\r\\n
    SIG2: [<time>|<product>|<version>|<gas>|<value>|<unit>| ... |S|0000000000|C]\\r\\n

    <time>   "YYYY-MM-DD HH:MM:SS.mmm" (analyzer clock)
    <value>  "ABBBBB.CCCC"  A = sign flag ('0' or '-'), 5 integer digits, 4 decimals
    S        device status: 0 normal, 1 warm-up, 2 error          (SIG2 only)
    C        one raw checksum byte: XOR of everything before it;  (SIG2 only)
             0x5B is sent as 0x04 and 0x5D as 0x06

SIG1 is the analyzer default and carries NO device status; SIG2 has to be selected in the
analyzer's system settings to receive warm-up / error flags.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional, Tuple

STATUS_NORMAL = 0
STATUS_WARMUP = 1
STATUS_ERROR = 2

MAX_CHANNELS = 5

_SUBSCRIPTS = str.maketrans("\u2080\u2081\u2082\u2083\u2084\u2085\u2086\u2087\u2088\u2089",
                            "0123456789")

# Unit -> multiplier that converts the value to ppm.  Units that cannot be converted without
# extra information (mg/m3, ...) are intentionally absent.
_UNIT_TO_PPM = {
    "ppm": 1.0,
    "ppb": 1e-3,
    "ppt": 1e-6,
    "vol.%": 1e4,
    "vol%": 1e4,
    "%vol": 1e4,
    "vol-%": 1e4,
    "%": 1e4,
    "percent": 1e4,
}


class TelegramError(ValueError):
    """Raised when a frame is not a valid ANAREX telegram."""


@dataclass(frozen=True)
class ChannelReading:
    index: int            # 1-based analyzer channel
    gas: str              # normalised species name, e.g. "CO2"
    raw_value: float      # value as sent (NaN if the field was not numeric, e.g. during warm-up)
    unit: str             # unit as sent, stripped, e.g. "ppm" or "Vol.%"
    ppm: float            # value converted to ppm (NaN if invalid or the unit is not convertible)

    @property
    def valid(self) -> bool:
        return not math.isnan(self.raw_value)


@dataclass(frozen=True)
class Telegram:
    protocol: str                         # "SIG1" or "SIG2"
    analyzer_time: Optional[datetime]
    product: str
    version: str
    channels: Tuple[ChannelReading, ...]
    status_code: Optional[int]            # None for SIG1 (no device status available)
    checksum_variant: Optional[str]       # "A"/"B" if the SIG2 checksum verified, else None


def normalize_gas(name: str, index: int) -> str:
    gas = (name or "").translate(_SUBSCRIPTS).strip().upper().replace(" ", "")
    return gas or f"CH{index}"


def unit_to_ppm_factor(unit: str) -> Optional[float]:
    key = (unit or "").strip().lower().replace(" ", "")
    return _UNIT_TO_PPM.get(key)


def _to_float(text: str) -> float:
    try:
        value = float(text.strip())
    except ValueError:
        return math.nan
    return value if math.isfinite(value) else math.nan


def _parse_time(text: str) -> Optional[datetime]:
    text = text.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            pass
    return None


def compute_checksum(data: bytes) -> int:
    value = 0
    for byte in data:
        value ^= byte
    if value == 0x5B:
        return 0x04
    if value == 0x5D:
        return 0x06
    return value


# Body of a SIG2 telegram ends with  |<status digit>|<10 digits>|<one raw checksum byte>
_SIG2_TAIL = re.compile(rb"\A(.*)\|([0-9])\|([0-9]{10})\|(.)\Z", re.DOTALL)


def build_sig2_frame(head_fields: str, status: int, variant: str = "A") -> bytes:
    """Build a valid SIG2 telegram (used by the tests and the simulator).

    ``head_fields`` is everything between '[' and the status field, without a trailing '|'.
    ``variant`` "A" includes '[' in the XOR, "B" excludes it.
    """
    pre = ("[" + head_fields + f"|{status}|0000000000|").encode("latin-1")
    chk = compute_checksum(pre if variant == "A" else pre[1:])
    return pre + bytes([chk]) + b"]\r\n"


def parse_telegram(frame: bytes) -> Telegram:
    """
    Parse one telegram. ``frame`` runs from '[' to ']' (a trailing CR/LF is tolerated).
    Raises TelegramError if it is not structurally valid.
    """
    frame = frame.rstrip(b"\r\n")
    if len(frame) < 10 or not frame.startswith(b"[") or not frame.endswith(b"]"):
        raise TelegramError("missing frame delimiters")
    body = frame[1:-1]

    protocol = "SIG1"
    status_code: Optional[int] = None
    checksum_variant: Optional[str] = None

    tail = _SIG2_TAIL.match(body)
    if tail:
        protocol = "SIG2"
        head_bytes, status_digit, _unused, chk_byte = tail.groups()
        status_code = int(status_digit)
        before_chk = frame[: len(frame) - 2]          # everything before the checksum byte
        expected = chk_byte[0]
        if compute_checksum(before_chk) == expected:
            checksum_variant = "A"                    # '[' included in the XOR
        elif compute_checksum(before_chk[1:]) == expected:
            checksum_variant = "B"                    # '[' excluded from the XOR
        head = head_bytes.decode("latin-1")
    else:
        head = body.decode("latin-1")

    fields = head.split("|")
    if len(fields) < 6 or (len(fields) - 3) % 3 != 0:
        raise TelegramError(f"unexpected field count {len(fields)}")
    n_channels = (len(fields) - 3) // 3
    if n_channels > MAX_CHANNELS:
        raise TelegramError(f"too many channels ({n_channels})")

    channels: List[ChannelReading] = []
    for n in range(n_channels):
        gas_raw, value_raw, unit_raw = fields[3 + 3 * n: 6 + 3 * n]
        value = _to_float(value_raw)
        if math.isnan(value) and not re.fullmatch(r"\s*[-+ .*?_xX]*\s*", value_raw):
            raise TelegramError(f"channel {n + 1}: bad value {value_raw!r}")
        unit = unit_raw.strip()
        factor = unit_to_ppm_factor(unit)
        ppm = value * factor if (factor is not None and not math.isnan(value)) else math.nan
        channels.append(ChannelReading(n + 1, normalize_gas(gas_raw, n + 1), value, unit, ppm))

    return Telegram(
        protocol=protocol,
        analyzer_time=_parse_time(fields[0]),
        product=fields[1].strip(),
        version=fields[2].strip(),
        channels=tuple(channels),
        status_code=status_code,
        checksum_variant=checksum_variant,
    )


class TelegramExtractor:
    """
    Reassembles telegrams from an arbitrary byte stream: partial reads, several telegrams in one
    read, line noise and a stream joined mid-telegram are all handled (it resynchronises on '[').
    """
    _END = re.compile(rb"\]\r?\n")

    def __init__(self, max_frame: int = 512):
        self._buf = bytearray()
        self._max_frame = max_frame
        self.discarded_bytes = 0

    def feed(self, data: bytes) -> List[bytes]:
        self._buf.extend(data)
        frames: List[bytes] = []
        while True:
            start = self._buf.find(b"[")
            if start < 0:
                self.discarded_bytes += len(self._buf)
                self._buf.clear()
                break
            if start > 0:
                self.discarded_bytes += start
                del self._buf[:start]
            match = self._END.search(self._buf)
            if not match:
                if len(self._buf) > self._max_frame:      # never terminated: drop the '[' and rescan
                    self.discarded_bytes += 1
                    del self._buf[:1]
                    continue
                break
            frame = bytes(self._buf[: match.start() + 1])
            del self._buf[: match.end()]
            inner = frame.rfind(b"[")
            if inner > 0:                                 # a '[' inside: the front part was corrupt
                self.discarded_bytes += inner
                frame = frame[inner:]
            frames.append(frame)
        return frames


class ChecksumGate:
    """
    Decides whether a parsed SIG2 telegram is trustworthy.

    The manual does not state whether '[' is part of the XOR, so both readings are accepted. Once
    one has verified, only that reading is accepted from then on and anything else is treated as
    a corrupt frame. Until a first telegram has verified, structurally valid frames are accepted
    (``verified`` stays False so the UI can say that the checksum scheme is unconfirmed).
    """

    def __init__(self):
        self.variant: Optional[str] = None
        self.rejected = 0

    @property
    def verified(self) -> bool:
        return self.variant is not None

    def accept(self, telegram: Telegram) -> bool:
        if telegram.protocol != "SIG2":
            return True
        if telegram.checksum_variant is not None:
            if self.variant is None:
                self.variant = telegram.checksum_variant
            if telegram.checksum_variant == self.variant:
                return True
            self.rejected += 1
            return False
        if self.variant is None:
            return True
        self.rejected += 1
        return False
