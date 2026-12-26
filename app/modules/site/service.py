"""Site settings, regions and the homepage. Each public method is one transaction."""

from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping, Sequence
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.content import check_version
from app.core.errors import (
    ConflictError,
    ErrorCode,
    FieldError,
    NotFoundError,
    ValidationFailedError,
    validation_fields,
)
from app.core.services import Services
from app.modules.admins.editor import Editor
from app.modules.audit.service import AuditService, changes_between
from app.modules.media.service import MediaUses
from app.modules.site.models import HomepageSection, SiteSettings
from app.modules.site.repository import SiteRepository
from app.modules.site.schemas import (
    SECTION_DATA,
    AdminSectionOut,
    AdminSiteSettingsOut,
    HeroData,
    HomepageOrderIn,
    HomepageStart,
    PublicSectionOut,
    PublicSiteSettingsOut,
    RegionOut,
    SectionUpdateIn,
    SiteSettingsFields,
    SiteSettingsIn,
)

type Published = Callable[[Collection[UUID]], Awaitable[set[UUID]]]

NOT_IN_DATA = {"regions", "version"}


def _refuse_repeats(body: SiteSettingsFields) -> None:
    for name in ("id", "slug"):
        seen: set[Any] = set()
        for index, region in enumerate(body.regions):
            value = getattr(region, name)
            if value in seen:
                path = f"regions.{index}.{name}"
                message = "Another region already has this."
                raise ValidationFailedError(
                    fields=[FieldError(path=path, code="taken", message=message)]
                )
            seen.add(value)


def _section_data(section_type: str, data: dict[str, Any]) -> dict[str, Any]:
    """The data as its section type allows it, ready to store."""
    try:
        checked = SECTION_DATA[section_type].model_validate(data)
    except ValidationError as error:
        fields = [
            field.model_copy(update={"path": f"data.{field.path}"})
            for field in validation_fields(error.errors())
        ]
        raise ValidationFailedError(fields=fields) from None
    return checked.model_dump(mode="json", by_alias=True)


def _arrangement(sections: Iterable[HomepageSection]) -> dict[str, Any]:
    """For the audit log."""
    shown = list(sections)
    return {
        "order": [section.type for section in shown],
        "hidden": [section.type for section in shown if not section.visible],
    }


class SiteService:
    def __init__(self, session: AsyncSession, services: Services) -> None:
        self.session = session
        self.repo = SiteRepository(session)
        self.clock = services.clock
        self.audit = AuditService(session, services.clock)
        self.media = MediaUses(session, services.storage)

    # ---- settings

    async def _settings_out(self, settings: SiteSettings) -> AdminSiteSettingsOut:
        regions = [RegionOut.model_validate(region) for region in await self.repo.regions()]
        return AdminSiteSettingsOut.model_validate(
            settings.data
            | {
                "regions": regions,
                "version": settings.version,
                "updatedAt": settings.updated_at,
                "updatedBy": settings.updated_by,
            }
        )

    async def settings(self) -> AdminSiteSettingsOut:
        settings = await self.repo.settings()
        if settings is None:
            raise NotFoundError
        return await self._settings_out(settings)

    async def _save_uses(self, body: SiteSettingsFields) -> None:
        images = {
            "logo": body.logo.media_id if body.logo else None,
            "defaultSeo.ogImageId": body.default_seo.og_image_id,
        }
        await self.media.set("siteSettings", "site", body.site_name, images)

    async def replace_settings(self, editor: Editor, body: SiteSettingsIn) -> AdminSiteSettingsOut:
        settings = await self.repo.settings(lock=True)
        if settings is None:
            raise NotFoundError
        before = (await self._settings_out(settings)).model_dump(mode="json", by_alias=True)
        check_version(settings, body.version, lambda: before)
        _refuse_repeats(body)
        await self._save_uses(body)
        settings.data = body.model_dump(mode="json", by_alias=True, exclude=NOT_IN_DATA)
        settings.version += 1
        settings.updated_at = self.clock.now()
        settings.updated_by = editor.id
        try:
            await self.repo.remove_regions_except({region.id for region in body.regions})
        except IntegrityError:
            message = "A destination still uses a removed region."
            fields = [FieldError(path="regions", code="in_use", message=message)]
            raise ConflictError(code=ErrorCode.IN_USE, fields=fields) from None
        await self.repo.save_regions(body.regions)
        after = await self._settings_out(settings)
        changes = changes_between(before, after.model_dump(mode="json", by_alias=True))
        await editor.record(self.audit, "update", ("site_settings", None), changes)
        await self.session.commit()
        return after

    async def is_set_up(self) -> bool:
        return await self.repo.settings() is not None

    async def initialise(
        self,
        body: SiteSettingsFields,
        sections: Sequence[HomepageStart],
    ) -> None:
        """The first settings and homepage, from the command line only and in the caller's
        transaction."""
        if await self.is_set_up():
            raise ConflictError("The site is already set up.")
        _refuse_repeats(body)
        now = self.clock.now()
        await self.repo.save_regions(body.regions)
        await self._save_uses(body)
        data = body.model_dump(mode="json", by_alias=True, exclude=NOT_IN_DATA)
        rows = [
            HomepageSection(
                type=section.type,
                position=section.position,
                visible=section.visible,
                data=_section_data(section.type, section.data),
                version=1,
                updated_at=now,
            )
            for section in sections
        ]
        await self.repo.add(SiteSettings(id=1, data=data, version=1, updated_at=now), *rows)
        for row in rows:
            await self._save_section_uses(row)

    async def public_settings(self) -> PublicSiteSettingsOut:
        settings = await self.repo.settings()
        if settings is None:
            raise NotFoundError
        logo, seo = settings.data["logo"], settings.data["defaultSeo"]
        logo_id = UUID(logo["mediaId"]) if logo else None
        share_id = UUID(seo["ogImageId"]) if seo.get("ogImageId") else None
        images = await self.media.public_images({i for i in (logo_id, share_id) if i})
        shown_logo = images.get(logo_id) if logo_id else None
        return PublicSiteSettingsOut.model_validate(
            settings.data
            | {
                "logo": shown_logo.model_copy(update={"alt": logo["alt"]}) if shown_logo else None,
                "defaultSeo": {
                    "title": seo["title"],
                    "description": seo["description"],
                    "ogImage": images.get(share_id) if share_id else None,
                },
            }
        )

    async def regions(self) -> list[RegionOut]:
        return [RegionOut.model_validate(region) for region in await self.repo.regions()]

    async def hold_region(self, region_id: UUID) -> bool:
        """For an item that points at a region: called in the item's transaction."""
        return await self.repo.hold_region(region_id)

    # ---- homepage

    async def _save_section_uses(self, section: HomepageSection) -> None:
        images: dict[str, UUID | None] = {}
        if section.type == "hero":
            images["data.image"] = HeroData.model_validate(section.data).image.media_id
        await self.media.set("homepage", section.type, section.type, images)

    async def homepage(self) -> list[AdminSectionOut]:
        return [AdminSectionOut.model_validate(row) for row in await self.repo.sections()]

    async def update_section(
        self, editor: Editor, section_type: str, body: SectionUpdateIn
    ) -> AdminSectionOut:
        section = await self.repo.section(section_type) if section_type in SECTION_DATA else None
        if section is None:
            raise NotFoundError
        before = AdminSectionOut.model_validate(section).model_dump(mode="json", by_alias=True)
        check_version(section, body.version, lambda: before)
        section.data = _section_data(section_type, body.data)
        await self._save_section_uses(section)
        self._touch(section, editor)
        changes = changes_between(before["data"], section.data)
        await editor.record(self.audit, "update", ("homepage", section_type), changes)
        await self.session.commit()
        return AdminSectionOut.model_validate(section)

    def _touch(self, section: HomepageSection, editor: Editor) -> None:
        section.version += 1
        section.updated_at = self.clock.now()
        section.updated_by = editor.id

    async def order_homepage(self, editor: Editor, body: HomepageOrderIn) -> None:
        """All or nothing: one stale section refuses the whole order."""
        sections = {section.type: section for section in await self.repo.lock_sections()}
        if not sections:
            raise NotFoundError
        if any(sections[place.type].version != place.version for place in body.sections):
            current = [
                AdminSectionOut.model_validate(section).model_dump(mode="json", by_alias=True)
                for section in sections.values()
            ]
            raise ConflictError(code=ErrorCode.VERSION_CONFLICT, current=current)
        before = _arrangement(sections.values())
        for position, place in enumerate(body.sections):
            section = sections[place.type]
            section.position, section.visible = position, place.visible
            self._touch(section, editor)
        after = _arrangement(sorted(sections.values(), key=lambda section: section.position))
        changes = changes_between(before, after)
        await editor.record(self.audit, "reorder", ("homepage", None), changes)
        await self.session.commit()

    async def public_homepage(self, picks: Mapping[str, Published]) -> list[PublicSectionOut]:
        """`picks`: the lists of chosen items by their field, each with a function that says
        which are published. The others are left out. An empty list means "the usual ones",
        so a section whose picks are all hidden is left out as a whole."""
        shown = []
        for section in await self.repo.sections():
            if not section.visible:
                continue
            data = section.data
            hidden = False
            if section.type == "hero":
                image_id = UUID(data["image"]["mediaId"])
                image = (await self.media.public_images({image_id}))[image_id]
                image = image.model_copy(update={"alt": data["image"]["alt"]})
                data = data | {"image": image.model_dump(mode="json", by_alias=True)}
            for field, published in picks.items():
                if data.get(field):
                    seen = await published({UUID(item) for item in data[field]})
                    data = data | {field: [item for item in data[field] if UUID(item) in seen]}
                    hidden = not data[field]
            if hidden:
                continue
            shown.append(
                PublicSectionOut.model_validate(
                    {"type": section.type, "position": section.position, "data": data}
                )
            )
        return shown
