"""The rules of pages, FAQs and testimonials."""

from functools import partial
from typing import Any, ClassVar
from uuid import UUID

from sqlalchemy import ColumnElement, func

from app.core.content import check_version, touch
from app.core.dates import nepal_date
from app.core.errors import FieldError, NotFoundError
from app.modules.admins.editor import Editor
from app.modules.audit.service import changes_between
from app.modules.catalog.service import destination_ref, package_ref
from app.modules.content.service import ContentService, Ref, image_id, shown
from app.modules.editorial.models import Faq, Page, Testimonial
from app.modules.editorial.schemas import (
    AdminFaqOut,
    AdminPageOut,
    AdminTestimonialOut,
    FaqFilters,
    FaqOrderIn,
    TestimonialFilters,
)


class PageService(ContentService[Page, AdminPageOut]):
    entity = "page"
    title = "title"
    model = Page
    sorts: ClassVar = {"title": (func.lower(Page.title),), "updatedAt": (Page.updated_at,)}
    searched: ClassVar = (Page.title, Page.slug)

    async def out(self, items: list[Page]) -> list[AdminPageOut]:
        return [shown(AdminPageOut, item) for item in items]

    def images(self, item: Page) -> dict[str, UUID | None]:
        return {"seo.ogImageId": image_id(item.seo, "ogImageId")}


def _as_json(faq: Faq) -> dict[str, Any]:
    return shown(AdminFaqOut, faq).model_dump(mode="json", by_alias=True)


class FaqService(ContentService[Faq, AdminFaqOut]):
    entity = "faq"
    title = "question"
    model = Faq
    sorts: ClassVar = {
        # Those not ordered yet share one position: the oldest first, so new ones go last.
        "position": (Faq.position, Faq.created_at),
        "updatedAt": (Faq.updated_at,),
    }
    searched: ClassVar = (Faq.question, Faq.answer)

    async def out(self, items: list[Faq]) -> list[AdminFaqOut]:
        return [shown(AdminFaqOut, item) for item in items]

    def columns(self, values: dict[str, Any]) -> dict[str, Any]:
        columns = super().columns({k: v for k, v in values.items() if k != "scope"})
        if "scope" in values:
            scope = values["scope"]
            columns |= {
                "scope_type": scope.type,
                "destination_id": getattr(scope, "destination_id", None),
                "package_id": getattr(scope, "package_id", None),
            }
        return columns

    def conditions(self, filters: FaqFilters) -> list[ColumnElement[bool]]:
        found: list[ColumnElement[bool]] = []
        if filters.category is not None:
            found.append(Faq.category == filters.category)
        if filters.scope is not None:
            found.append(Faq.scope_type == filters.scope)
        return found

    async def check(self, item: Faq, values: dict[str, Any]) -> list[FieldError]:
        scope = values.get("scope")
        refs: list[Ref] = []
        if scope is not None and scope.type == "destination":
            refs.append(destination_ref("scope", scope.destination_id))
        if scope is not None and scope.type == "package":
            refs.append(package_ref("scope", scope.package_id))
        return await self.missing_refs(refs)

    async def order(self, editor: Editor, body: FaqOrderIn) -> None:
        """Top first. All or nothing: one stale FAQ refuses the whole order."""
        await self.repo.take_turn()
        faqs = await self.repo.locked_all([place.id for place in body.items])
        if len(faqs) != len(body.items):
            raise NotFoundError
        for place in body.items:
            faq = faqs[place.id]
            check_version(faq, place.version, partial(_as_json, faq))
        before = sorted(faqs.values(), key=lambda faq: (faq.position, faq.created_at, faq.id))
        old = {"order": [str(faq.id) for faq in before]}
        for position, place in enumerate(body.items):
            faqs[place.id].position = position
            touch(faqs[place.id], self.clock.now(), editor.id)
        changes = changes_between(old, {"order": [str(place.id) for place in body.items]})
        await editor.record(self.audit, "reorder", (self.entity, None), changes)
        await self.session.commit()


class TestimonialService(ContentService[Testimonial, AdminTestimonialOut]):
    entity = "testimonial"
    title = "author_name"
    model = Testimonial
    sorts: ClassVar = {
        "tripMonth": (Testimonial.trip_month,),
        "updatedAt": (Testimonial.updated_at,),
    }
    searched: ClassVar = (Testimonial.author_name, Testimonial.quote)

    async def out(self, items: list[Testimonial]) -> list[AdminTestimonialOut]:
        return [shown(AdminTestimonialOut, item) for item in items]

    def conditions(self, filters: TestimonialFilters) -> list[ColumnElement[bool]]:
        if filters.destination_id is None:
            return []
        return [Testimonial.destination_id == filters.destination_id]

    async def check(self, item: Testimonial, values: dict[str, Any]) -> list[FieldError]:
        today = nepal_date(self.clock.now())
        problems = []
        consent = values.get("consent")
        if values.get("trip_month", "") > today.isoformat()[:7]:
            message = "This month has not begun yet."
            problems.append(FieldError(path="tripMonth", code="future", message=message))
        if consent is not None and consent.given_at > today:
            message = "This day has not come yet."
            problems.append(FieldError(path="consent.givenAt", code="future", message=message))
        if item.status == "published" and "consent" in values and consent is None:
            message = "A published testimonial keeps its consent. Unpublish it first."
            problems.append(FieldError(path="consent", code="required", message=message))
        refs = []
        if values.get("destination_id") is not None:
            refs.append(destination_ref("destinationId", values["destination_id"]))
        if values.get("package_id") is not None:
            refs.append(package_ref("packageId", values["package_id"]))
        return problems + await self.missing_refs(refs)

    def images(self, item: Testimonial) -> dict[str, UUID | None]:
        return {"photo.mediaId": image_id(item.photo)}

    def not_ready(self, item: Testimonial) -> list[FieldError]:
        if item.consent is not None:
            return []
        message = "Record the traveller's consent first."
        return [FieldError(path="consent", code="unpublished_dependency", message=message)]
