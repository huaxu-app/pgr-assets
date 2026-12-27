import io
import struct
from bisect import bisect_right
from collections.abc import Callable
from contextlib import suppress
from typing import NamedTuple

import lz4.block
from UnityPy.enums import ClassIDType
from UnityPy.enums.BundleFile import ArchiveFlags, CompressionFlags
from UnityPy.helpers.ArchiveStorageManager import ArchiveStorageDecryptor
from UnityPy.streams import EndianBinaryReader

_FIRST_READ = 16 * 1024
_MAX_READS = 8

_SIGNATURE = b"UnityFS\0"
_BLOCK_ENCRYPTED = 0x100

_SERIALIZED_NODE = 0x4
_SERIALIZED_VERSION = 22
_TYPETREE_NODE_SIZE = 32
_MAX_NAME = 4096


class Unreadable(Exception):
    pass


def read_name(read_range: Callable[[int, int], bytes | None], size: int) -> str:
    """
    The bundle's name, its AssetBundle object's m_Name, from as few ranges as it takes. Unreadable
    when the bundle can only be read whole
    """
    file = _RangedFile(read_range, size)
    try:
        blocks, node = _open_blocks(file)
        reader = _find_bundle_object(blocks, node)
        length = reader.read_int()
        if not 0 < length <= _MAX_NAME:
            raise Unreadable("the name has an unlikely length")

        return reader.read_bytes(length).decode()
    except (struct.error, ValueError, LookupError, lz4.block.LZ4BlockError) as error:
        raise Unreadable(repr(error)) from error


class _RangedFile:
    """
    A remote file, fetching only the ranges it is asked for
    """

    def __init__(
        self, read_range: Callable[[int, int], bytes | None], size: int
    ) -> None:
        self.size = size
        self._read_range = read_range
        self._reads = 0
        self._chunks: list[tuple[int, bytes]] = []
        self._fetch(0, _FIRST_READ)

    def peek(self, start: int, size: int) -> bytes:
        """
        As much of the range as is fetched, from its start
        """
        for chunk_start, data in self._chunks:
            offset = start - chunk_start
            if 0 <= offset < len(data):
                return data[offset : offset + size]

        return b""

    def read(self, start: int, size: int) -> bytes:
        while len(data := self.peek(start, size)) < size:
            self._fetch(start + len(data), start + size)

        return data

    def _fetch(self, start: int, end: int) -> None:
        if start >= self.size:
            raise Unreadable("a read past the end")
        if self._reads == _MAX_READS:
            raise Unreadable(f"more than {_MAX_READS} ranges")

        self._reads += 1
        data = self._read_range(start, min(end, self.size))
        if data is None:
            raise Unreadable("ranges are not supported")

        for index, (chunk_start, chunk) in enumerate(self._chunks):
            if chunk_start + len(chunk) == start:
                self._chunks[index] = (chunk_start, chunk + data)
                return

        self._chunks.append((start, data))


class _Block(NamedTuple):
    start: int
    size: int
    packed_start: int
    packed_size: int
    flags: int


class _Blocks:
    """
    The uncompressed stream of a bundle, decoding only the blocks it is asked for
    """

    def __init__(
        self,
        file: _RangedFile,
        blocks: list[_Block],
        decryptor: ArchiveStorageDecryptor | None,
    ) -> None:
        self.size = sum(block.size for block in blocks)
        self._file = file
        self._blocks = blocks
        self._decryptor = decryptor
        self._decoded: dict[int, bytes] = {}

    def read(self, start: int, size: int) -> bytes:
        out = b""
        index = bisect_right(self._blocks, start, key=lambda block: block.start) - 1
        while len(out) < size:
            if not 0 <= index < len(self._blocks):
                raise Unreadable("a read outside the blocks")

            block = self._blocks[index]
            offset = start + len(out) - block.start
            end = min(start + size - block.start, block.size)
            out += self._decode(index, end)[offset:end]
            index += 1

        return out

    def _decode(self, index: int, size: int) -> bytes:
        """
        At least the first `size` bytes of a block, from what is already fetched if that suffices
        """
        decoded = self._decoded.get(index, b"")
        if len(decoded) >= size:
            return decoded

        block = self._blocks[index]
        compressed = block.flags & ArchiveFlags.CompressionTypeMask
        encrypted = compressed and block.flags & _BLOCK_ENCRYPTED
        decryptor = self._decryptor if encrypted else None

        # the decryptor overruns a truncated block, corrupting the heap
        if decryptor is None:
            packed = self._file.peek(block.packed_start, block.packed_size)
            if len(packed) < block.packed_size:
                decoded = _decode_prefix(packed, block.size) if compressed else packed

        if len(decoded) < size:
            packed = self._file.read(block.packed_start, block.packed_size)
            if decryptor is not None:
                packed = bytes(decryptor.decrypt_block(packed, index))

            decoded = _decompress(packed, block.size, block.flags)
            if len(decoded) != block.size:
                raise Unreadable("a block of the wrong size")

        self._decoded[index] = decoded
        return decoded


class _Stream(io.RawIOBase):
    """
    What UnityPy's reader needs of a file
    """

    def __init__(self, source: _RangedFile | _Blocks) -> None:
        self._source = source
        self._pos = 0

    def seekable(self) -> bool:
        return True

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        self._pos = offset + (0, self._pos, self._source.size)[whence]
        return self._pos

    def tell(self) -> int:
        return self._pos

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            size = self._source.size - self._pos

        data = self._source.read(self._pos, size)
        self._pos += len(data)
        return data


def _open_blocks(file: _RangedFile) -> tuple[_Blocks, int]:
    """
    The blocks, and where the serialized file starts in them. Follows UnityPy's BundleFile.read_fs
    """
    # skips a vendor header, like PGR's HARUINKUROGAME
    start = file.peek(0, _FIRST_READ).find(_SIGNATURE)
    if start < 0:
        raise Unreadable("not UnityFS")

    reader = EndianBinaryReader(_Stream(file), offset=start)
    reader.read_bytes(len(_SIGNATURE))
    version = reader.read_u_int()
    reader.read_string_to_null()  # player version
    reader.read_string_to_null()  # engine version
    reader.read_long()  # file size
    info_packed_size, info_size, flags = reader.read_u_int_array(3)
    if flags & ArchiveFlags.BlocksInfoAtTheEnd:
        raise Unreadable("blocks info at the end")

    decryptor = None
    if flags & ArchiveFlags.UsesAssetBundleEncryption:
        decryptor = ArchiveStorageDecryptor(reader)

    if version >= 7:
        reader.align_stream(16)

    info = _decompress(reader.read_bytes(info_packed_size), info_size, flags)
    if flags & ArchiveFlags.BlockInfoNeedPaddingAtStart:
        reader.align_stream(16)

    table = EndianBinaryReader(info)
    table.read_bytes(16)  # hash
    blocks = []
    block_start, packed_start = 0, start + reader.Position
    for _ in range(table.read_int()):
        size, packed_size = table.read_u_int(), table.read_u_int()
        blocks.append(
            _Block(block_start, size, packed_start, packed_size, table.read_u_short())
        )
        block_start += size
        packed_start += packed_size

    for _ in range(table.read_int()):
        node = table.read_long()
        table.read_long()  # size
        node_flags = table.read_u_int()
        path = table.read_string_to_null()
        if node_flags & _SERIALIZED_NODE and not path.endswith((".resS", ".resource")):
            return _Blocks(file, blocks, decryptor), node

    raise Unreadable("no serialized file")


def _find_bundle_object(blocks: _Blocks, node: int) -> EndianBinaryReader:
    """
    A reader at the AssetBundle object, found by walking the serialized file's metadata
    """
    reader = EndianBinaryReader(_Stream(blocks), offset=node)
    _, _, version, _ = reader.read_u_int_array(4)
    if version != _SERIALIZED_VERSION:
        raise Unreadable(f"serialized file v{version}")

    big_endian = reader.read_boolean()
    reader.read_bytes(3)
    reader.read_u_int()  # metadata size
    reader.read_long()  # file size
    data_offset = reader.read_long()
    reader.read_long()
    reader.endian = ">" if big_endian else "<"

    reader.read_string_to_null()  # engine version
    reader.read_int()  # platform
    has_typetree = reader.read_boolean()
    classes = []
    for _ in range(reader.read_int()):
        class_id = reader.read_int()
        classes.append(class_id)
        reader.read_bytes(3)  # stripped flag, script index
        if class_id == ClassIDType.MonoBehaviour:
            reader.read_bytes(16)  # script id
        reader.read_bytes(16)  # type hash
        if has_typetree:
            nodes, strings = reader.read_int(), reader.read_int()
            reader.Position += nodes * _TYPETREE_NODE_SIZE + strings
            dependencies = reader.read_int()
            reader.Position += dependencies * 4

    for _ in range(reader.read_int()):
        reader.align_stream(4)
        reader.read_long()  # path id
        start = reader.read_long()
        reader.read_u_int()  # size
        if classes[reader.read_int()] == ClassIDType.AssetBundle:
            reader.Position = data_offset + start
            return reader

    raise Unreadable("no AssetBundle object")


def _decompress(data: bytes, size: int, flags: int) -> bytes:
    compression = flags & ArchiveFlags.CompressionTypeMask
    if not compression:
        return data
    if compression not in (CompressionFlags.LZ4, CompressionFlags.LZ4HC):
        raise Unreadable(f"compression {compression}")

    return lz4.block.decompress(data, size)


def _decode_prefix(src: bytes, limit: int) -> bytes:
    """
    Raw LZ4 decoding of a truncated block, up to `limit` or as far as its bytes go. lz4.block rejects
    truncated input, and liblz4's partial decoder is not exported on Windows
    """
    out = bytearray()
    pos = 0
    # running out of input ends the prefix
    with suppress(IndexError):
        while len(out) < limit:
            token = src[pos]
            literals, pos = _read_length(src, pos + 1, token >> 4)
            out += src[pos : pos + literals]
            pos += literals

            distance = src[pos] | src[pos + 1] << 8
            length, pos = _read_length(src, pos + 2, token & 15)
            length += 4
            start = len(out) - distance
            match = out[start : start + length]
            if distance < length:
                # an overlapping match repeats its own output
                match = (match * (length // distance + 1))[:length]

            out += match

    return bytes(out)


def _read_length(src: bytes, pos: int, length: int) -> tuple[int, int]:
    if length != 15:
        return length, pos

    while src[pos] == 255:
        length += 255
        pos += 1

    return length + src[pos], pos + 1
