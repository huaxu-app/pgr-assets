import json
import logging
import math
import os
from dataclasses import dataclass
from typing import Any, Protocol, cast

from PIL import Image
from UnityPy import classes

from pgr_assets.converters.unity_to_json import jsonify

from .drama import DramaStates
from .models import BoneFollower, Box, Follow, ImageInfo, Spine, SpineInfo
from .quirks import apply_quirk

logger = logging.getLogger("spine-extractor")


# PGR-specific MonoBehaviour scripts. UnityPy resolves these fields from the
# Unity type tree at runtime, so they aren't on its typed classes. These
# Protocols describe the shapes, `_script` reinterprets an object as one once
# its script class has been confirmed at runtime
class _AtlasAsset(Protocol):
    atlasFile: classes.PPtr[classes.TextAsset]
    materials: list[classes.PPtr[classes.Material]]


class _SkeletonDataAsset(Protocol):
    scale: float
    skeletonJSON: classes.PPtr[classes.TextAsset]
    atlasAssets: list[classes.PPtr[_AtlasAsset]]


class _SkeletonGraphic(Protocol):
    m_Material: classes.PPtr[classes.Material]
    skeletonDataAsset: classes.PPtr[_SkeletonDataAsset]


class _BoneFollowerGraphic(Protocol):
    boneName: str
    skeletonGraphic: classes.PPtr[_SkeletonGraphic]
    followXYPosition: int
    followBoneRotation: int
    followLocalScale: int
    followParentWorldScale: int


class _Graphic(Protocol):
    m_Color: classes.ColorRGBA


class _RawImage(_Graphic, Protocol):
    m_Texture: classes.PPtr[classes.Texture]


class _Image(_Graphic, Protocol):
    m_Sprite: classes.PPtr[classes.Sprite]
    m_Type: int
    m_PreserveAspect: int


class _UiObject(Protocol):
    ObjList: list[Any]


class _XEffectScaler(Protocol):
    DesignWidth: float
    DesignHeight: float


def _script[T](obj: object, _proto: type[T]) -> T:
    """
    Reinterpret a UnityPy object as the given MonoBehaviour Protocol, unchecked,
    so the caller confirms ``m_Script.read().m_ClassName`` first
    """
    return cast(Any, obj)


def _path_id(obj: classes.Object) -> int:
    assert obj.object_reader is not None
    return obj.object_reader.path_id


def _component_ptr(
    entry: classes.ComponentPair | tuple[int, classes.PPtr[classes.Component]],
) -> classes.PPtr[classes.Component]:
    return entry.component if isinstance(entry, classes.ComponentPair) else entry[1]


# SkeletonGraphic draws in canvas pixels, 100 per unit
GRAPHIC_PIXELS_PER_UNIT = 100

SKELETON_CLASSES = frozenset({"SkeletonGraphic", "SkeletonRenderer"})
IMAGE_CLASSES = frozenset({"RawImage", "Image"})
MASK_CLASSES = frozenset({"RectMask2D", "Mask"})

# A prefab root lays out against the screen at PGR's reference resolution
LAYOUT_CANVAS = (-960.0, -540.0, 1920.0, 1080.0)

type Rect = tuple[float, float, float, float]


def _layout(transform: classes.Transform, parent: Rect) -> tuple[float, float, Rect]:
    """
    Pivot position in the parent's space and the rect around it, as min x, min
    y, width, height. PGR builds leave a RectTransform's m_LocalPosition at
    zero, the anchors are what place it
    """
    if not isinstance(transform, classes.RectTransform):
        pos = transform.m_LocalPosition
        assert pos is not None
        return pos.x, pos.y, parent

    lo, hi, pivot = transform.m_AnchorMin, transform.m_AnchorMax, transform.m_Pivot
    delta, offset = transform.m_SizeDelta, transform.m_AnchoredPosition
    assert lo is not None and hi is not None and pivot is not None
    assert delta is not None and offset is not None
    px, py, pw, ph = parent
    w = pw * (hi.x - lo.x) + delta.x
    h = ph * (hi.y - lo.y) + delta.y
    x = px + pw * (lo.x + (hi.x - lo.x) * pivot.x) + offset.x
    y = py + ph * (lo.y + (hi.y - lo.y) * pivot.y) + offset.y
    return x, y, (-pivot.x * w, -pivot.y * h, w, h)


def _quarter_turns(rotation: float) -> int | None:
    turns = round(rotation / 90)
    return turns % 4 if abs(rotation - 90 * turns) < 0.5 else None


@dataclass(frozen=True)
class Frame:
    """
    Uniform scale and z rotation, counterclockwise in degrees, then a move
    """

    x: float = 0.0
    y: float = 0.0
    scale: float = 1.0
    rotation: float = 0.0

    def point(self, x: float, y: float) -> tuple[float, float]:
        cos = math.cos(math.radians(self.rotation))
        sin = math.sin(math.radians(self.rotation))
        return (
            self.x + (cos * x - sin * y) * self.scale,
            self.y + (sin * x + cos * y) * self.scale,
        )

    def then(self, x: float, y: float, scale: float, rotation: float) -> "Frame":
        return Frame(*self.point(x, y), self.scale * scale, self.rotation + rotation)

    def box(self, rect: Rect) -> Box:
        """
        A rect in this frame as center and size outside it, right angles only
        """
        x, y, w, h = rect
        cx, cy = self.point(x + w / 2, y + h / 2)
        w, h = abs(w * self.scale), abs(h * self.scale)
        if (_quarter_turns(self.rotation) or 0) % 2:
            w, h = h, w
        return cx, cy, w, h


def _z_rotation(transform: classes.Transform) -> float:
    # Tilts out of the canvas plane only show up as sub-degree noise
    q = transform.m_LocalRotation
    assert q is not None
    return math.degrees(2 * math.atan2(q.z, q.w))


@dataclass(frozen=True)
class Placement:
    """
    Where a GameObject sits in prefab root space and whether it draws at all

    Below a BoneFollowerGraphic the frame restarts at the bone, which the
    follower snaps to at runtime whatever its own transform says
    """

    active: bool = True
    root: Frame = Frame()
    frame: Frame = Frame()
    rect: Rect = LAYOUT_CANVAS
    alpha: float = 1.0
    clip: Box | None = None
    follow: Follow | None = None
    sorting_order: int = 0

    # x scale stands in for both axes, no 4.7.0 rig scales them apart
    def child(
        self,
        transform: classes.Transform,
        active: bool,
        alpha: float = 1.0,
        follow: Follow | None = None,
        mask: bool = False,
        canvas: int | None = None,
        root: bool = False,
    ) -> "Placement":
        x, y, rect = _layout(transform, self.rect)
        # Where the root lands is up to whatever the game parents it under
        if root:
            x = y = 0.0
        local_scale = transform.m_LocalScale
        assert local_scale is not None
        rotation = _z_rotation(transform)
        here = self.root.then(x, y, local_scale.x, rotation)

        if follow is not None:
            frame = Frame(scale=self.frame.scale)
        else:
            follow = self.follow
            frame = self.frame.then(x, y, local_scale.x, rotation)

        clip, sorting_order = self.clip, self.sorting_order
        # An override sorting Canvas batches on its own, masks above it stop there
        if canvas is not None:
            clip, sorting_order = None, canvas
        if mask:
            clip = _intersect(clip, here.box(rect))

        return Placement(
            active=self.active and active,
            root=here,
            frame=frame,
            rect=rect,
            alpha=self.alpha * alpha,
            clip=clip,
            follow=follow,
            sorting_order=sorting_order,
        )


def _intersect(a: Box | None, b: Box) -> Box:
    if a is None:
        return b
    x0 = max(a[0] - a[2] / 2, b[0] - b[2] / 2)
    y0 = max(a[1] - a[3] / 2, b[1] - b[3] / 2)
    x1 = min(a[0] + a[2] / 2, b[0] + b[2] / 2)
    y1 = min(a[1] + a[3] / 2, b[1] + b[3] / 2)
    w, h = max(x1 - x0, 0.0), max(y1 - y0, 0.0)
    return x0 + w / 2, y0 + h / 2, w, h


def _round[T: tuple[float, ...]](values: T) -> T:
    # float32 soup, 0.01 * 100 lands on 0.99999998 otherwise
    return cast(T, tuple(round(v, 4) for v in values))


def texture_from_material(mat: classes.Material) -> tuple[str, Image.Image] | None:
    for name, tex_env in mat.m_SavedProperties.m_TexEnvs:
        if name == "_MainTex":
            if tex_env.m_Texture.path_id == 0:
                return None
            t = cast(classes.Texture2D, tex_env.m_Texture.read())
            return t.m_Name, t.image
    return None


def crawl(
    go: classes.GameObject,
    spine: Spine,
    parent: Placement | None = None,
    followers: tuple[BoneFollower, ...] = (),
) -> None:
    """
    Walk the prefab hierarchy depth first, parents before children, which is
    also the order uGUI draws in. Every skeleton below a BoneFollowerGraphic
    rides its bone
    """
    components = [_component_ptr(x).read() for x in go.m_Component]
    transform = next(
        c
        for c in components
        if isinstance(c, (classes.RectTransform, classes.Transform))
    )
    scripts = [
        (c, c.m_Script.read().m_ClassName)
        for c in components
        if isinstance(c, classes.MonoBehaviour)
    ]
    outer = parent or Placement()

    follow = None
    # A follower also carries a skeleton on its own GameObject
    for obj, class_name in scripts:
        if class_name != "BoneFollowerGraphic" or not obj.m_Enabled:
            continue
        if not (outer.active and go.m_IsActive):
            continue
        follower, follow = handle_bone_follower(obj)
        spine.bone_followers.append(follower)
        followers = (*followers, follower)

    here = outer.child(
        transform,
        bool(go.m_IsActive),
        _group_alpha(components),
        follow,
        any(
            class_name in MASK_CLASSES and obj.m_Enabled for obj, class_name in scripts
        ),
        _override_sorting(components),
        root=parent is None,
    )

    for obj, class_name in scripts:
        if class_name in SKELETON_CLASSES and here.active:
            skeleton = handle_skeleton(go, transform, components, scripts, here)
            if skeleton is not None:
                skeleton.seq = len(spine.spines) + len(spine.images)
                spine.spines.append(skeleton)
                for follower in followers:
                    follower.spines.add(skeleton.name)
        elif class_name in IMAGE_CLASSES and here.active:
            image = handle_image(obj, class_name, here)
            if image is not None:
                image.seq = len(spine.spines) + len(spine.images)
                spine.images.append(image)
        elif class_name == "UiObject":
            logger.debug("Got UiObject -> likely Movie Spine")
            ui = _script(obj, _UiObject)
            spine.spine_order_list = [x.path_id for x in ui.ObjList]
            spine.found_size = (round(LAYOUT_CANVAS[2]), round(LAYOUT_CANVAS[3]))
        elif class_name == "XEffectScaler":
            scaler = _script(obj, _XEffectScaler)
            spine.found_size = (round(scaler.DesignWidth), round(scaler.DesignHeight))

    for child in transform.m_Children or []:
        crawl(
            cast(classes.GameObject, child.read().m_GameObject.read()),
            spine,
            here,
            followers,
        )


def _group_alpha(components: list[Any]) -> float:
    alpha = 1.0
    for c in components:
        if isinstance(c, classes.CanvasGroup) and c.m_Enabled:
            alpha *= c.m_Alpha
    return alpha


def _override_sorting(components: list[Any]) -> int | None:
    for c in components:
        if isinstance(c, classes.Canvas) and c.m_Enabled and c.m_OverrideSorting:
            return c.m_SortingOrder
    return None


def handle_image(
    obj: classes.MonoBehaviour,
    class_name: str,
    here: Placement,
) -> ImageInfo | None:
    graphic = _script(obj, _Graphic)
    alpha = graphic.m_Color.a * here.alpha
    if not obj.m_Enabled or alpha <= 0:
        return None
    turns = _quarter_turns(here.frame.rotation)
    if turns is None:
        logger.debug(f"Skipping image rotated {here.frame.rotation}")
        return None

    if class_name == "RawImage":
        raw = _script(obj, _RawImage)
        if raw.m_Texture.path_id == 0:
            return None
        texture = raw.m_Texture.read()
        if not isinstance(texture, classes.Texture2D):
            logger.debug(f"Skipping RawImage on {type(texture).__name__}")
            return None
        name, picture = texture.m_Name, texture.image
    else:
        sprite_image = _script(obj, _Image)
        # Sliced, tiled and filled sprites only show up as raycast frames
        if sprite_image.m_Sprite.path_id == 0 or sprite_image.m_Type != 0:
            return None
        if sprite_image.m_PreserveAspect:
            logger.debug("Skipping Image with preserveAspect")
            return None
        sprite = sprite_image.m_Sprite.read()
        name, picture = sprite.m_Name, sprite.image

    # Turned once here so the image still draws axis aligned
    if turns:
        name, picture = f"{name}_{90 * turns}", picture.rotate(90 * turns, expand=True)

    x, y, w, h = here.frame.box(here.rect)
    return ImageInfo(
        texture=name,
        image=picture,
        position=_round((x, y)),
        size=_round((w, h)),
        alpha=round(alpha, 4),
        sorting_order=here.sorting_order,
        follow=here.follow,
        clip=_round(here.clip) if here.clip is not None else None,
    )


def handle_skeleton(
    skeleton_object: classes.GameObject,
    transform: classes.Transform,
    components: list[Any],
    scripts: list[tuple[classes.MonoBehaviour, str]],
    here: Placement,
) -> SpineInfo | None:
    spine = SpineInfo("<unknown>", skeleton_object.m_Name)
    spine.ids.add(_path_id(skeleton_object))
    spine.ids.update(_path_id(c) for c in components)
    spine.position = _round((here.root.x, here.root.y))
    if here.clip is not None:
        spine.clip = _round(here.clip)
    spine.sorting_order = here.sorting_order
    for c in components:
        if isinstance(c, classes.MeshRenderer) and c.m_SortingOrder is not None:
            spine.sorting_order = c.m_SortingOrder
    if isinstance(transform, classes.RectTransform):
        pivot = transform.m_Pivot
        assert pivot is not None
        spine.pivot = (pivot.x, pivot.y)

    for obj, script_type in scripts:
        anim = getattr(obj, "_animationName", None) or getattr(
            obj, "animationName", None
        )
        if anim:
            spine.default_animation = anim

        if script_type in SKELETON_CLASSES:
            sk = _script(obj, _SkeletonGraphic)
            # Material texture first, atlas materials otherwise
            if script_type == "SkeletonGraphic" and sk.m_Material.path_id != 0:
                tex = texture_from_material(sk.m_Material.read())
                if tex is not None:
                    spine.textures.append(tex)

            skeleton_data_asset = sk.skeletonDataAsset.read()
            scale = here.root.scale * skeleton_data_asset.scale
            if script_type == "SkeletonGraphic":
                scale *= GRAPHIC_PIXELS_PER_UNIT
            spine.scale = round(scale, 4)

            skeleton_json = skeleton_data_asset.skeletonJSON.read()
            spine.name = skeleton_json.m_Name
            spine.json = skeleton_json.m_Script

            atlas_asset = skeleton_data_asset.atlasAssets[0].read()
            spine.atlas = atlas_asset.atlasFile.read().m_Script
            for mat in atlas_asset.materials:
                tex = texture_from_material(mat.read())
                if tex is not None:
                    spine.textures.append(tex)
        elif script_type == "XEffectScaler":
            scaler = _script(obj, _XEffectScaler)
            spine.size = (round(scaler.DesignWidth), round(scaler.DesignHeight))

    if spine.valid():
        logger.debug(f"Found spine: {spine}")
        return spine
    else:
        logger.warning(f"Invalid spine: {spine}")
        return None


def handle_bone_follower(
    obj: classes.MonoBehaviour,
) -> tuple[BoneFollower, Follow | None]:
    """
    The follower and, when it moves with the bone, the frame it gives images
    """
    script = _script(obj, _BoneFollowerGraphic)
    follower = BoneFollower(
        script.boneName,
        script.skeletonGraphic.read()
        .skeletonDataAsset.read()
        .skeletonJSON.read()
        .m_Name,
    )
    if not script.followXYPosition:
        return follower, None
    return follower, Follow(
        follower.skeleton,
        follower.bone,
        bool(script.followBoneRotation),
        bool(script.followLocalScale),
        bool(script.followParentWorldScale),
    )


def extract_spine(
    name: str,
    obj: list[classes.GameObject],
    output_dir: str,
    write_json: bool = False,
    drama: DramaStates | None = None,
) -> None:
    spine = Spine(name)

    for o in obj:
        crawl(o, spine)

    spine.finalize()
    apply_quirk(spine)

    if drama is not None and len(spine.spines) == 1:
        spine.spines[0].animations = drama.animations
        spine.spines[0].default_animation = drama.idle

    if len(spine.spines) > 0:
        spine.write(output_dir)
    else:
        logger.debug(f"Processed {name} but no spines found")

    # jsonify follows every PPtr and faults in whatever the prefab reaches,
    # fine for an opt-in debugging dump
    if write_json and obj:
        json_dir = os.path.join(output_dir, name)
        os.makedirs(json_dir, exist_ok=True)
        with open(os.path.join(json_dir, "jsonified.json"), "w") as f:
            json.dump(
                jsonify(obj[-1]),
                f,
                indent=4,
                default=lambda x: f"<unserializable {type(x).__name__}>",
            )
