import io
import json
import logging
import os
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from PIL import Image

from pgr_assets.disk import write_bytes

logger = logging.getLogger("spine-extractor")

# Center x, center y, width, height
type Box = tuple[float, float, float, float]


def write_png(path: str, image: Image.Image) -> None:
    # Staging is deduped into hardlinks, writing in place would edit every copy
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    write_bytes(path, buffer.getvalue())


@dataclass
class SpineInfo:
    name: str
    inner_name: str
    position: tuple[float, float] | None = None
    size: tuple[int, int] | None = None
    scale: float = 1
    pivot: tuple[float, float] = (0.5, 0.5)

    sorting_order: int = 0
    # Preorder position among everything that draws
    seq: int = 0
    ids: set[int] = field(default_factory=set)
    clip: Box | None = None
    default_animation: str | None = None
    # Output name -> animations per track, see drama.py
    animations: dict[str, list[str]] | None = None

    textures: list[tuple[str, Image.Image]] = field(default_factory=list)
    atlas: str | None = None
    json: str | None = None

    extra: dict[str, Any] = field(default_factory=dict)

    def valid(self) -> bool:
        return (
            len(self.textures) > 0 and self.json is not None and self.atlas is not None
        )

    def __repr__(self) -> str:
        return f"Spine({self.name} position={self.position} size={self.size} scale={self.scale} anchor={self.pivot} order={self.sorting_order})"

    def to_json(self) -> dict[str, Any]:
        obj = {
            "name": self.name,
            "innerName": self.inner_name,
            "position": self.position,
            "size": self.size,
            "scale": self.scale,
            "pivot": self.pivot,
            "extra": self.extra,
        }
        if self.clip is not None:
            obj["clip"] = self.clip
        if self.animations is not None:
            obj["animations"] = self.animations
        return obj

    def write(self, output_dir: str) -> None:
        os.makedirs(output_dir, exist_ok=True)
        assert self.json is not None and self.atlas is not None
        name = self.name
        if name.endswith(".skel"):
            name = self.name.removesuffix(".skel")
            write_bytes(
                os.path.join(output_dir, name + ".skel"),
                self.json.encode("utf-8", "surrogateescape"),
            )
        else:
            write_bytes(
                os.path.join(output_dir, name + ".json"), self.json.encode("utf-8")
            )
        write_bytes(
            os.path.join(output_dir, name + ".atlas"), self.atlas.encode("utf-8")
        )
        for name, image in self.textures:
            write_png(os.path.join(output_dir, name + ".png"), image)


@dataclass
class BoneFollower:
    bone: str
    skeleton: str
    spines: set[str] = field(default_factory=set)

    def to_json(self) -> dict[str, Any]:
        return {
            "bone": self.bone,
            "skeleton": self.skeleton,
            "spines": sorted(self.spines),
        }


@dataclass(frozen=True)
class Follow:
    """
    A BoneFollowerGraphic pinning what sits below it to a bone, flags as
    spine-unity names them
    """

    skeleton: str
    bone: str
    rotation: bool
    local_scale: bool
    parent_world_scale: bool

    def to_json(self) -> dict[str, Any]:
        return {
            "skeleton": self.skeleton,
            "bone": self.bone,
            "rotation": self.rotation,
            "localScale": self.local_scale,
            "parentWorldScale": self.parent_world_scale,
        }


@dataclass
class ImageInfo:
    """
    A static RawImage or Image. Position is the rect center, in root space or
    relative to the followed bone
    """

    texture: str
    image: Image.Image
    position: tuple[float, float]
    size: tuple[float, float]
    alpha: float
    sorting_order: int = 0
    follow: Follow | None = None
    clip: Box | None = None
    seq: int = 0
    # How many skeletons draw before this one
    layer: int = 0

    def to_json(self) -> dict[str, Any]:
        obj = {
            "texture": self.texture + ".png",
            "position": self.position,
            "size": self.size,
            "alpha": self.alpha,
            "layer": self.layer,
        }
        if self.follow is not None:
            obj["follow"] = self.follow.to_json()
        if self.clip is not None:
            obj["clip"] = self.clip
        return obj


@dataclass
class Spine:
    name: str
    spines: list[SpineInfo] = field(default_factory=list)
    spine_order_list: list[int] | None = None
    found_size: tuple[int, int] | None = None
    bone_followers: list[BoneFollower] = field(default_factory=list)
    images: list[ImageInfo] = field(default_factory=list)
    render_quirk: str | None = None

    def size(self) -> tuple[int, int] | None:
        if (clip := self.shared_clip()) is not None:
            return round(clip[2]), round(clip[3])
        if self.found_size is not None:
            return self.found_size
        sizes = [x.size for x in self.spines if x.size is not None]
        if len(sizes) == 0:
            return None
        return max(x[0] for x in sizes), max(x[1] for x in sizes)

    def shared_clip(self) -> Box | None:
        """
        A mask centered on the root that clips everything is the frame itself
        """
        clips = {x.clip for x in self.spines} | {x.clip for x in self.images}
        if len(clips) != 1:
            return None
        clip = clips.pop()
        if clip is None or abs(clip[0]) > 0.5 or abs(clip[1]) > 0.5:
            return None
        return clip

    def finalize(self) -> None:
        self.bone_followers = [x for x in self.bone_followers if len(x.spines) > 0]

        if self.spine_order_list is not None:
            # Movie skeletons get placed over again, images have no such frame
            if self.images:
                logger.debug(f"Dropping {len(self.images)} movie images in {self.name}")
                self.images = []
            self.fix_actor_spine()
            index = {x: i for i, x in enumerate(self.spine_order_list)}
            self.spines = sorted(
                self.spines,
                key=lambda x: min(index.get(p, float("inf")) for p in x.ids),
                reverse=True,
            )
            return

        names = {x.name for x in self.spines}
        kept = []
        for image in self.images:
            if image.follow is not None and image.follow.skeleton not in names:
                logger.warning(
                    f"Dropping {image.texture} in {self.name}, it follows "
                    f"{image.follow.skeleton} which did not export"
                )
            else:
                kept.append(image)
        self.images = kept

        drawables = sorted(
            [*self.spines, *self.images], key=lambda x: (x.sorting_order, x.seq)
        )
        self.spines = [x for x in drawables if isinstance(x, SpineInfo)]
        layer = 0
        for x in drawables:
            if isinstance(x, SpineInfo):
                layer += 1
            else:
                x.layer = layer

    def fix_actor_spine(self) -> None:
        if self.spine_order_list is None:
            return

        # First round of these was special
        if "uimoviebiankaskin" in self.name:
            self.spine_order_list = self.spine_order_list[::-1]

        for spine in self.spines:
            # First round of these was special
            if "uimoviebiankaskin" not in self.name:
                spine.position = (0, 0)
            spine.scale = 1
            spine.pivot = (0.5, 0)

    def to_json(self) -> dict[str, Any]:
        obj = {
            "name": self.name,
            "spines": [x.to_json() for x in self.spines],
            "size": self.size(),
            "boneFollowers": [x.to_json() for x in self.bone_followers],
        }

        if self.images:
            obj["images"] = [x.to_json() for x in self.images]

        if self.render_quirk is not None:
            obj["renderQuirk"] = self.render_quirk

        if self.spine_order_list is not None:
            obj["cropToContent"] = True

        animation_counts = Counter(
            x.default_animation for x in self.spines if x.default_animation is not None
        )
        if len(animation_counts) > 0:
            obj["defaultAnimation"] = animation_counts.most_common(1)[0][0]

        return obj

    def write(self, output_dir: str) -> None:
        subdir = os.path.join(output_dir, self.name)
        os.makedirs(subdir, exist_ok=True)
        write_bytes(
            os.path.join(subdir, "index.json"),
            json.dumps(self.to_json(), indent=4).encode("utf-8"),
        )
        for spine in self.spines:
            spine.write(subdir)
        for texture, image in {x.texture: x.image for x in self.images}.items():
            write_png(os.path.join(subdir, texture + ".png"), image)
