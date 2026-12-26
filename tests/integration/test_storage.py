"""Files on a real S3 server (MU-05, MU-06)."""

import httpx

from app.core.config import Settings
from app.core.storage import Storage


async def test_a_stored_file_can_be_read_by_its_address_only(storage: Storage) -> None:
    await storage.put("media/abc.png", b"picture", "image/png")
    async with httpx.AsyncClient() as anyone:
        found = await anyone.get(storage.url("media/abc.png"))
        assert (found.status_code, found.content) == (200, b"picture")
        assert found.headers["content-type"] == "image/png"
        assert "immutable" in found.headers["cache-control"]
        assert found.headers["x-content-type-options"] == "nosniff"
        base = storage.url("")
        assert (await anyone.get(base)).status_code == 403  # no listing
        assert (await anyone.put(base + "media/x", content=b"x")).status_code == 403
        assert (await anyone.delete(storage.url("media/abc.png"))).status_code == 403


async def test_only_the_media_folder_is_public(storage: Storage) -> None:
    await storage.put("private/a.txt", b"x", "text/plain")
    async with httpx.AsyncClient() as anyone:
        assert (await anyone.get(storage.url("private/a.txt"))).status_code == 403


async def test_deleting_twice_is_fine(storage: Storage) -> None:
    await storage.put("media/gone.png", b"x", "image/png")
    await storage.delete("media/gone.png")
    await storage.delete("media/gone.png")
    async with httpx.AsyncClient() as anyone:
        assert (await anyone.get(storage.url("media/gone.png"))).status_code in {403, 404}


async def test_setting_up_the_bucket_again_keeps_its_files(
    storage: Storage, storage_settings: Settings
) -> None:
    await storage.put("media/kept.png", b"x", "image/png")
    again = Storage(storage_settings)
    await again.ensure_bucket()
    await again.close()
    async with httpx.AsyncClient() as anyone:
        assert (await anyone.get(storage.url("media/kept.png"))).status_code == 200
