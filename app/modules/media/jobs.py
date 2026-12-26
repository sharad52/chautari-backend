"""Outbox work: a deleted image's file goes after its record is gone for good."""

from app.core.outbox import OutboxContext, register_handler

DELETE_FILE = "media.delete_file"


async def delete_file(ctx: OutboxContext, payload: dict[str, str]) -> None:
    await ctx.storage.delete(payload["key"])


register_handler(DELETE_FILE, delete_file)
