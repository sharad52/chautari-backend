"""The starting content: `seed/content.json` and its photos, as the frontend exports them,
our own sample bookings in `seed/bookings.json`, and sample drafts in `seed/drafts.json`.

`chautari seed` loads all of it, for development. `chautari site:init` loads only the
settings, regions and homepage, which the admin panel can change but not create.
"""

import asyncio
import json
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dates import nepal_date
from app.core.errors import ConflictError
from app.core.schemas import RequestModel
from app.core.services import Services
from app.modules.audit.service import SYSTEM, AuditService, Change
from app.modules.bookings.samples import Samples, SampleService
from app.modules.catalog.departures import DepartureService, Seats
from app.modules.catalog.schemas import DestinationIn, GuideIn, PackageIn, RouteIn
from app.modules.catalog.service import (
    DestinationService,
    GuideService,
    PackageService,
    RouteService,
)
from app.modules.editorial.schemas import FaqIn, PageIn, TestimonialIn
from app.modules.editorial.service import FaqService, PageService, TestimonialService
from app.modules.media.service import MediaUses
from app.modules.site.schemas import HomepageStart, SiteSettingsFields
from app.modules.site.service import SiteService


def _body[Body: RequestModel](schema: type[Body], record: dict[str, Any]) -> Body:
    """The part of an exported record that a form would send, checked as a form is."""
    names = {field.alias or name for name, field in schema.model_fields.items()}
    return schema.model_validate({key: record[key] for key in names & record.keys()})


class SeedService:
    """Each public method is one transaction: all of it is loaded, or nothing."""

    def __init__(self, session: AsyncSession, services: Services, folder: Path) -> None:
        self.session = session
        self.folder = folder
        self.clock = services.clock
        self.audit = AuditService(session, services.clock)
        self.media = MediaUses(session, services.storage)
        self.site = SiteService(session, services)
        self.destinations = DestinationService(session, services)
        self.routes = RouteService(session, services)
        self.guides = GuideService(session, services)
        self.packages = PackageService(session, services)
        self.departures = DepartureService(session, services)
        self.faqs = FaqService(session, services)
        self.pages = PageService(session, services)
        self.testimonials = TestimonialService(session, services)
        self.samples = SampleService(session, services.clock, services.hasher)

    async def load(self) -> dict[str, int]:
        """How many of each were loaded; empty when it was all there. What was loaded
        before is never touched again: by now it may be the owner's."""
        async with self._photos_only_if_saved():
            counts = await self._load()
        await self.session.commit()
        return counts

    @asynccontextmanager
    async def _photos_only_if_saved(self) -> AsyncIterator[None]:
        # The commit is outside: if that fails the records may be saved all the same, and
        # one file too many harms less than a broken picture.
        try:
            yield
        except BaseException:
            await self.media.discard_loaded()
            raise

    async def _load(self) -> dict[str, int]:
        content = await self._content()
        site = not await self.site.is_set_up()
        catalogue = not await self.destinations.exists_any(
            {UUID(item["id"]) for item in content["destinations"]}
        )
        counts: dict[str, int] = {}
        if site or catalogue:
            content, counts["media"] = await self._with_photos(content, content["media"])
        if site:
            await self._load_site(content)
        if catalogue:
            counts |= await self._load_catalogue(content)
        counts |= await self._load_samples()
        counts |= await self._load_drafts()
        if not counts:
            return {}
        changes = [Change(name, None, count) for name, count in counts.items()]
        await self.audit.record(SYSTEM, "content.seed", "success", meta=None, changes=changes)
        return counts

    async def _load_samples(self) -> dict[str, int]:
        file = self.folder / "bookings.json"
        try:
            text = await asyncio.to_thread(file.read_text, "utf-8")
        except FileNotFoundError:  # an export of the frontend alone has none
            return {}
        return await self.samples.load(Samples.model_validate_json(text))

    async def _load_drafts(self) -> dict[str, int]:
        """For the content the frontend has no data for. Nothing if any is still there: the
        owner may have removed the others."""
        file = self.folder / "drafts.json"
        try:
            drafts = json.loads(await asyncio.to_thread(file.read_text, "utf-8"))
        except FileNotFoundError:
            return {}
        kinds = (
            ("faqs", self.faqs, FaqIn),
            ("pages", self.pages, PageIn),
            ("testimonials", self.testimonials, TestimonialIn),
        )
        for name, service, _ in kinds:
            if await service.exists_any({UUID(item["id"]) for item in drafts[name]}):
                return {}
        for name, service, schema in kinds:
            for item in drafts[name]:
                await service.load(UUID(item["id"]), _body(schema, item), publish=False)
        return {name: len(drafts[name]) for name, _, _ in kinds}

    async def start_site(self) -> None:
        async with self._photos_only_if_saved():
            await self._start_site()
        await self.session.commit()

    async def _start_site(self) -> None:
        content = await self._content()
        if await self.site.is_set_up():
            raise ConflictError("The site is already set up.")
        used = json.dumps([content["siteSettings"], content["homepage"]])
        content, _ = await self._with_photos(
            content, (item for item in content["media"] if item["id"] in used)
        )
        await self._load_site(content)
        await self.audit.record(SYSTEM, "site.init", "success", meta=None)

    async def _content(self) -> dict[str, Any]:
        """The file's content, read once it is this run's turn to change anything."""
        text = await asyncio.to_thread((self.folder / "content.json").read_text, "utf-8")
        await self.destinations.take_turn()
        content: dict[str, Any] = json.loads(text)
        return content

    async def _with_photos(
        self, content: dict[str, Any], records: Iterable[dict[str, Any]]
    ) -> tuple[dict[str, Any], int]:
        """Store the photos. One that is in the library already keeps its id there, and the
        content is changed to name that one."""
        text, added = json.dumps(content), 0
        for record in records:
            photo = self.folder / "photos" / Path(record["file"]).name
            media_id, new = await self.media.load(
                UUID(record["id"]),
                await asyncio.to_thread(photo.read_bytes),
                filename=record["filename"],
                default_alt=record["defaultAlt"],
                now=self.clock.now(),
            )
            text = text.replace(record["id"], str(media_id))
            added += new
        changed: dict[str, Any] = json.loads(text)
        return changed, added

    async def _load_site(self, content: dict[str, Any]) -> None:
        await self.site.initialise(
            _body(SiteSettingsFields, content["siteSettings"]),
            [_body(HomepageStart, section) for section in content["homepage"]],
        )

    async def _load_catalogue(self, content: dict[str, Any]) -> dict[str, int]:
        # A destination names its route and the route its destination, so the
        # destinations are saved twice: first without the route.
        for item in content["destinations"]:
            body = _body(DestinationIn, item | {"referenceRouteId": None})
            await self.destinations.load(UUID(item["id"]), body)
        for item in content["routes"]:
            await self.routes.load(UUID(item["id"]), _body(RouteIn, item))
        for item in content["destinations"]:
            await self.destinations.load(UUID(item["id"]), _body(DestinationIn, item))
        for item in content["guides"]:
            await self.guides.load(UUID(item["id"]), _body(GuideIn, item))
        for item in content["packages"]:
            await self.packages.load(UUID(item["id"]), _body(PackageIn, item))
        today = nepal_date(self.clock.now())
        for item in content["departures"]:
            await self.departures.load(
                UUID(item["id"]),
                UUID(item["packageId"]),
                today + timedelta(days=item["startOffsetDays"]),
                Seats(item["seatsTotal"], item["seatsHeld"], item["seatsBooked"], item["status"]),
            )
        names = ("routes", "destinations", "guides", "packages", "departures")
        return {name: len(content[name]) for name in names}
