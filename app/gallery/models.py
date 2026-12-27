"""JSON response models for the gallery catalog endpoint."""

from pydantic import BaseModel, Field

from app.dishes.models import DishDto


class GalleryItem(BaseModel):
    catalog_id: str
    image_url: str
    image_md5: str = Field(pattern=r"^[0-9a-f]{32}$")
    dish: DishDto


class GalleryResponse(BaseModel):
    items: list[GalleryItem]
