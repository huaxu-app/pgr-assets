import re
import struct
from dataclasses import dataclass
from io import BytesIO

import UnityPy

from .errors import SourceIndexError

MAX_STRING_LENGTH = 4096

_KEY_RE = re.compile(r"^[A-Za-z0-9]{16}$")


class XBuildConfigError(SourceIndexError):
    pass


@dataclass
class XBuildConfig:
    bundle_id: str
    display_version: str
    internal_version: str
    build_number: str
    key: str
    build_model: str = ""


def _read_int(buf: BytesIO) -> int:
    data = buf.read(4)
    if len(data) != 4:
        raise XBuildConfigError("unexpected end of data reading int")
    return struct.unpack("<i", data)[0]


def _read_aligned_string(buf: BytesIO) -> str:
    raw_len = buf.read(4)
    if len(raw_len) != 4:
        raise XBuildConfigError("unexpected end of data reading string length")
    (length,) = struct.unpack("<i", raw_len)
    if length < 0 or length > 4096:
        raise XBuildConfigError(f"implausible string length {length}")
    data = buf.read(length)
    if len(data) != length:
        raise XBuildConfigError("unexpected end of data reading string body")
    buf.read((-length) & 3)  # 4-byte alignment padding
    return data.decode("utf-8")


def _read_field(buf: BytesIO) -> int | str:
    """
    Tries to read a field from the config. Returning either the string or an int if that fails.
    """
    value = _read_int(buf)
    after_int = buf.tell()
    if 0 < value <= MAX_STRING_LENGTH:
        body = buf.read(value)
        if len(body) == value and body.isascii() and body.decode().isprintable():
            buf.read((-value) & 3)  # 4-byte alignment padding
            return body.decode()

    buf.seek(after_int)
    return value


def _read_model_and_key(buf: BytesIO) -> tuple[str, str]:
    """
    Walk the buffer to find the key field so we cannot be fucked over by them moving it again.
    """
    strings: list[str] = []
    while True:
        field = _read_field(buf)
        if isinstance(field, str):
            if _KEY_RE.match(field):
                return (strings[0] if strings else ""), field

            strings.append(field)


def parse_xbuildconfig(raw: bytes) -> XBuildConfig:
    """Extract the per-build patch-CDN key from the XBuildConfig MonoBehaviour.

    XBuildConfig is a MonoBehaviour whose script isn't in the typetree, so UnityPy
    can't auto-deserialize it. The body is Unity's standard layout (MonoBehaviour
    header + length-prefixed, 4-aligned strings), which we walk by hand.
    """
    buf = BytesIO(raw)
    buf.read(12)  # m_GameObject
    buf.read(4)  # m_Enabled
    buf.read(12)  # m_Script

    m_name = _read_aligned_string(buf)
    if m_name != "XBuildConfig":
        raise XBuildConfigError(f"expected m_name 'XBuildConfig', got {m_name!r}")

    bundle_id = _read_aligned_string(buf)
    display_version = _read_aligned_string(buf)
    _read_int(buf)  # unknown int (0)
    internal_version = _read_aligned_string(buf)
    build_number = _read_aligned_string(buf)
    build_model, key = _read_model_and_key(buf)

    return XBuildConfig(
        bundle_id=bundle_id,
        display_version=display_version,
        internal_version=internal_version,
        build_number=build_number,
        key=key,
        build_model=build_model,
    )


def extract_build_config(resources_assets: bytes) -> XBuildConfig:
    """
    Load resources.assets and return the parsed XBuildConfig.
    """
    env = UnityPy.load(resources_assets)
    try:
        obj = next(o for o in env.objects if o.peek_name() == "XBuildConfig")
    except StopIteration:
        raise XBuildConfigError("XBuildConfig object not found in resources.assets")
    return parse_xbuildconfig(obj.get_raw_data())
