"""Load the gallery from disk and serve its catalog and images."""

import json
import logging
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app.db_common import get_user_id_from_token
from app.dishes.models import CuisineType, DishDto, DishType

from .models import GalleryItem, GalleryResponse


logger = logging.getLogger(__name__)
_GALLERY_DIRECTORY = Path(__file__).resolve().parent
GALLERY_PREFIX = "/api/gallery"


class _ManifestEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    catalog_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
    image_url: str
    description_url: str


class _Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[_ManifestEntry]


@dataclass(frozen=True)
class _Image:
    path: Path
    md5: str


@dataclass(frozen=True)
class _Catalog:
    body: bytes
    images: dict[str, _Image]


_catalog: _Catalog | None = None


def _resolve_asset(relative_path: str, directory: str, filename: str) -> Path:
    if relative_path != f"{directory}/{filename}":
        raise ValueError(f"Expected {directory}/{filename}, got {relative_path!r}")

    path = (_GALLERY_DIRECTORY / relative_path).resolve(strict=True)
    if path.parent != _GALLERY_DIRECTORY / directory or not path.is_file():
        raise ValueError(f"Invalid gallery asset: {relative_path!r}")
    return path


def _read_dish(path: Path, catalog_id: str) -> DishDto:
    try:
        data = json.loads(path.read_bytes())
        gallery_defaults = {
            "dish_id": catalog_id,
            "favorite_level": 0,
            "updated_at": "",
            "created_at": "",
        }
        content_fields = DishDto.model_fields.keys() - gallery_defaults.keys() - {"is_deleted"}
        if not isinstance(data, dict) or data.keys() != content_fields:
            raise ValueError("expected only dish content fields")
        dish = DishDto.model_validate(data | gallery_defaults)
        if not dish.name.strip():
            raise ValueError("empty dish name")
        if dish.dish_type not in DishType.__members__:
            raise ValueError(f"invalid dish_type: {dish.dish_type!r}")
        if dish.cuisine not in CuisineType.__members__:
            raise ValueError(f"invalid cuisine: {dish.cuisine!r}")
    except ValueError as exc:
        raise ValueError(f"{path.name}: {exc}") from exc
    return dish


def _build_catalog() -> _Catalog:
    manifest = _Manifest.model_validate_json(
        (_GALLERY_DIRECTORY / "manifest.json").read_bytes()
    )
    items = []
    images = {}
    for entry in manifest.items:
        image_name = f"{entry.catalog_id}.jpg"
        if image_name in images:
            raise ValueError(f"Duplicate catalog_id: {entry.catalog_id}")

        image_path = _resolve_asset(entry.image_url, "pictures", image_name)
        description_path = _resolve_asset(
            entry.description_url, "descriptions", f"{entry.catalog_id}.json"
        )
        dish = _read_dish(description_path, entry.catalog_id)

        md5_name = f"{entry.catalog_id}.md5"
        md5_path = _resolve_asset(f"pictures/{md5_name}", "pictures", md5_name)
        image = _Image(path=image_path, md5=md5_path.read_text(encoding="ascii").strip().lower())

        images[image_name] = image
        items.append(
            GalleryItem(
                catalog_id=entry.catalog_id,
                image_url=f"{GALLERY_PREFIX}/images/{image_name}",
                image_md5=image.md5,
                dish=dish,
            )
        )

    body = GalleryResponse(items=items).model_dump_json().encode("utf-8")
    return _Catalog(body=body, images=images)


def _load_catalog() -> None:
    global _catalog

    try:
        _catalog = _build_catalog()
    except (OSError, ValueError) as exc:
        _catalog = None
        logger.error("Could not load the dish gallery: %s", exc)


def _get_catalog() -> _Catalog:
    if _catalog is None:
        raise HTTPException(status_code=503, detail="菜品图册暂不可用")
    return _catalog


router = APIRouter(
    on_startup=[_load_catalog],
)


@router.get("", response_model=GalleryResponse)
async def get_gallery(token: str | None = None) -> Response:
    await get_user_id_from_token(token)
    catalog = _get_catalog()
    return Response(
        catalog.body,
        media_type="application/json",
        headers={"Cache-Control": "private, no-cache"},
    )


def _stream_image(path: Path) -> Iterator[bytes]:
    with path.open("rb") as image_file:
        for chunk in iter(lambda: image_file.read(65536), b""):
            yield chunk


@router.get(
    "/images/{filename}",
    response_class=StreamingResponse,
    responses={
        200: {"content": {"image/jpeg": {"schema": {"type": "string", "format": "binary"}}}},
    },
)
async def get_gallery_image(filename: str, token: str | None = None) -> StreamingResponse:
    await get_user_id_from_token(token)
    image = _get_catalog().images.get(filename)
    if image is None:
        raise HTTPException(status_code=404, detail="菜品图片不存在")

    try:
        image_stat = image.path.stat()
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="菜品图片不存在") from None

    return StreamingResponse(
        _stream_image(image.path),
        media_type="image/jpeg",
        headers={
            "Cache-Control": "private, no-cache",
            "Content-Length": str(image_stat.st_size),
        },
    )
