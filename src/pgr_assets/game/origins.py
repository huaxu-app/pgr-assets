import dataclasses
import hashlib
import json
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import NamedTuple
from zipfile import BadZipFile, ZipFile

from pgr_assets.disk import write_bytes

from .errors import BlobDownloadError, SourceIndexError
from .matrix import Index, hash_name, read_index
from .net import Mirrors, fetch_url
from .xbuildconfig import XBuildConfig, extract_build_config

logger = logging.getLogger("pgr-assets.game")

# The unified KURO GAMES launcher, also the only index that announces a predownload
_LAUNCHER = "https://prod-alicdn-gamestarter.kurogame.com/launcher/game/50004_P7xcUZnEr1AXIGON25E6KjpOgTlVrg6e"
_LAUNCHER_CN = "https://prod-cn-alicdn-gamestarter.kurogame.com/launcher/game/10011_q7Lm2Xv9Pz4RaK8tNy5BcH3WsF6EjD0G"


class Channel(StrEnum):
    DEFAULT = "default"
    PREDOWNLOAD = "predownload"


class PatchCdn(NamedTuple):
    hosts: tuple[str, ...]
    app_id: str
    platform: str


class Region(NamedTuple):
    launcher: str
    patch: str


def _build_hosts(code: str) -> tuple[str, ...]:
    return (
        f"http://prod-{code}cdn-volcdn.kurogame.net/prod",
        f"http://prod-{code}cdn-ak.pgr-game.com/prod",
        f"http://prod-{code}cdn-aliyun.kurogame.net/prod",
    )


_CN_HOSTS = (
    "http://prod-zspns-volccdn.kurogame.com/prod",
    "http://prod-zspns-txcdn.kurogame.com/prod",
    "http://prod-zspnsalicdn.kurogame.com/prod",
)

PATCHES = {
    "EN_PC": PatchCdn(
        _build_hosts("en"), "com.kurogame.punishing.grayraven.en", "standalone"
    ),
    "EN": PatchCdn(
        _build_hosts("en"), "com.kurogame.punishing.grayraven.en", "android"
    ),
    "KR_PC": PatchCdn(
        _build_hosts("kr"), "com.kurogame.punishing.grayraven.kr", "standalone"
    ),
    "KR": PatchCdn(
        _build_hosts("kr"), "com.kurogame.punishing.grayraven.kr", "android"
    ),
    "JP_PC": PatchCdn(
        _build_hosts("jp"), "com.kurogame.punishing.grayraven.jp", "standalone"
    ),
    "JP": PatchCdn(
        _build_hosts("jp"), "com.kurogame.punishing.grayraven.jp", "android"
    ),
    "TW_PC": PatchCdn(
        _build_hosts("tw"), "com.kurogame.punishing.grayraven.tw", "standalone"
    ),
    "TW": PatchCdn(
        _build_hosts("tw"), "com.kurogame.punishing.grayraven.tw", "android"
    ),
    "CN_PC": PatchCdn(_CN_HOSTS, "com.kurogame.haru.kuro", "standalone"),
    "CN": PatchCdn(_CN_HOSTS, "com.kurogame.haru.kuro", "android"),
}

REGIONS = {
    "global": Region(f"{_LAUNCHER}/G143/en/index.json", "EN_PC"),
    "korea": Region(f"{_LAUNCHER}/G286/kr/index.json", "KR_PC"),
    "japan": Region(f"{_LAUNCHER}/G282/jp/index.json", "JP_PC"),
    "taiwan": Region(f"{_LAUNCHER}/G279/tw/index.json", "TW_PC"),
    "china": Region(f"{_LAUNCHER_CN}/G148/bilibili/index.json", "CN_PC"),
}

_OBB_MATRIX = "assets/resource/matrix/"


@dataclass(frozen=True)
class Origin:
    """
    An index and where each of its files lives
    """

    label: str
    index: Index
    locations: dict[str, str]
    read: Callable[[str], bytes]
    read_range: Callable[[str, int, int], bytes | None]

    def fetch(self, file: str) -> bytes:
        return self.read(self.locations[file])

    def fetch_range(self, file: str, start: int, end: int) -> bytes | None:
        """
        None when the origin can only send the whole file
        """
        return self.read_range(self.locations[file], start, end)


def resolve_roots(
    versions: dict[str, dict[str, str]],
    clients: dict[str, dict[str, str]],
    platform: str,
    build_model: str,
) -> dict[int, str]:
    """
    Resolve the storage root. SEe XModuleUpdateInfo:GetUrlByVersion
    """
    keys = {i["version"]: i["key"] for i in versions.values() if i.get("key")}

    roots = {}
    for revision, info in versions.items():
        client = clients.get(revision)
        key = info.get("key") or keys.get(info["version"])
        if client is None or not key:
            continue

        app_id = client["KuroGameIdentifier"]
        roots[int(revision)] = (
            f"client/patch/{key}/{app_id}/{info['version']}/{platform}/{build_model}"
        )

    return roots


def locate_install(
    index: Index, package: Index, resource: set[str], document: set[str]
) -> dict[str, str]:
    located = {}
    for file, info in index.files.items():
        inner = package.files.get(file)
        shipped = inner is not None and inner.sha1 == info.sha1 and inner.in_pkg != 1
        if shipped and file in resource:
            located[file] = f"resource/matrix/{file}"
        elif file in document:
            located[file] = f"document/matrix/{file}"

    return located


def read_launcher(region: str, channel: Channel, home: str) -> tuple[str, XBuildConfig]:
    launcher = json.loads(fetch_url(REGIONS[region].launcher))
    section = launcher if channel is Channel.DEFAULT else launcher.get("predownload")
    if not section:
        raise SourceIndexError(f"The {region} launcher has no {channel} channel")

    pack = section["resourcePacks"]["default"]
    version, base = pack["version"], pack["baseUrl"]
    hosts = tuple(host["url"].rstrip("/") for host in launcher["cdnList"])
    path = f"{base.strip('/')}/PGR_Data/resources.assets"

    # The path carries a per-build token, which we can reuse as a cache key
    cache = os.path.join(home, f"buildconfig-{hash_name(path)}.json")
    config = _read_config(cache)
    if config is None:
        config = extract_build_config(Mirrors(hosts).get(path))
        _write_config(cache, config)

    return version, config


def open_patch(
    name: str, config: XBuildConfig, version: tuple[int, int, int]
) -> Origin:
    cdn = PATCHES[name]
    mirrors = Mirrors(cdn.hosts)
    app = f"{version[0]}.{version[1]}.0"

    tab = _parse_tab(
        mirrors.get(
            f"client/config/{config.key}/{cdn.app_id}/{app}/{cdn.platform}/config.tab"
        )
    )
    document = f"client/patch/{config.key}/{cdn.app_id}/{app}/{cdn.platform}/{config.build_model}"
    versions = json.loads(mirrors.get(f"{document}/LastBuildVersion.json"))
    clients = json.loads(mirrors.get(f"{document}/Client2Cdn.json"))
    roots = resolve_roots(
        versions["VersionPath"], clients, cdn.platform, config.build_model
    )

    latest = int(tab.get("LeastVersionFile") or versions["LeastVersionFile"])
    data = mirrors.get(f"{roots.get(latest, document)}/{latest}/matrix/index")
    expected = tab.get("IndexSha1")
    if expected and hashlib.sha1(data).hexdigest() != expected:
        raise SourceIndexError(f"The {name} index does not match its IndexSha1")

    index = read_index(data)
    locations = {
        file: f"{roots.get(info.revision, document)}/{info.revision}/matrix/{file}"
        for file, info in index.files.items()
    }

    return Origin(f"patch-{name}", index, locations, mirrors.get, mirrors.get_range)


def open_install(path: str) -> tuple[Origin, XBuildConfig]:
    streaming, resources = _find_install(Path(path))
    resource_dir = streaming / "resource" / "matrix"
    document_dir = streaming / "document" / "matrix"

    package = read_index((resource_dir / "InPkgIndex").read_bytes())
    index = package
    if (document_dir / "index").is_file():
        index = read_index((document_dir / "index").read_bytes())

    located = locate_install(
        index, package, _list_files(resource_dir), _list_files(document_dir)
    )
    origin = Origin(
        f"install-{hash_name(str(streaming))}",
        _keep_located(index, located),
        {file: str(streaming / rel) for file, rel in located.items()},
        _read_path,
        _read_path_range,
    )
    return origin, extract_build_config(resources.read_bytes())


def open_obb(path: str) -> Origin:
    # stays open for the range reads, reopening parses the whole member list every time
    obb = ZipFile(path)
    members = {
        name.removeprefix(_OBB_MATRIX): name
        for name in obb.namelist()
        if name.startswith(_OBB_MATRIX)
    }
    if "InPkgIndex" not in members:
        raise SourceIndexError(f"{path} has no {_OBB_MATRIX}InPkgIndex")

    index = read_index(obb.read(members["InPkgIndex"]))
    located = {file: members[file] for file in index.files if file in members}
    return Origin(
        f"obb-{hash_name(os.path.abspath(path))}",
        _keep_located(index, located),
        located,
        partial(_read_member, path),
        partial(_read_member_range, obb),
    )


def _find_install(root: Path) -> tuple[Path, Path]:
    streaming = (root / "PGR_Data" / "StreamingAssets").resolve()
    resources = (root / "PGR_Data" / "resources.assets").resolve()
    if not (streaming / "resource" / "matrix" / "InPkgIndex").is_file():
        raise SourceIndexError(
            f"{root} is not a valid game installation, pass the folder holding PGR_Data"
        )
    if not resources.is_file():
        raise SourceIndexError(f"{root} has no resources.assets")

    return streaming, resources


def _keep_located(index: Index, located: dict[str, str]) -> Index:
    return Index(
        index.sha1, {f: info for f, info in index.files.items() if f in located}
    )


def _list_files(directory: Path) -> set[str]:
    if not directory.is_dir():
        return set()

    return {entry.name for entry in os.scandir(directory) if entry.is_file()}


def _read_path(path: str) -> bytes:
    try:
        return Path(path).read_bytes()
    except OSError as error:
        raise BlobDownloadError(f"{path}: {error!r}") from error


def _read_path_range(path: str, start: int, end: int) -> bytes:
    try:
        with open(path, "rb") as handle:
            handle.seek(start)
            return handle.read(end - start)
    except OSError as error:
        raise BlobDownloadError(f"{path}: {error!r}") from error


def _read_member_range(obb: ZipFile, member: str, start: int, end: int) -> bytes:
    try:
        with obb.open(member) as handle:
            handle.seek(start)
            return handle.read(end - start)
    except (OSError, BadZipFile, KeyError) as error:
        raise BlobDownloadError(f"{obb.filename} {member}: {error!r}") from error


def _read_member(zip_path: str, member: str) -> bytes:
    try:
        with ZipFile(zip_path) as obb:
            return obb.read(member)
    except (OSError, BadZipFile, KeyError) as error:
        raise BlobDownloadError(f"{zip_path} {member}: {error!r}") from error


def _parse_tab(data: bytes) -> dict[str, str]:
    tab = {}
    for line in data.decode().splitlines():
        if not line.strip():
            continue

        key, _, value = line.split("\t")
        tab[key] = value

    return tab


def _read_config(path: str) -> XBuildConfig | None:
    try:
        return XBuildConfig(**json.loads(Path(path).read_text()))
    except (OSError, ValueError, TypeError):
        return None


def _write_config(path: str, config: XBuildConfig) -> None:
    try:
        write_bytes(path, json.dumps(dataclasses.asdict(config)).encode())
    except OSError as error:
        logger.warning(f"Could not cache the build config: {error!r}")
