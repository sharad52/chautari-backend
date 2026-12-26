"""/admin/pages, /admin/faqs and /admin/testimonials."""

from typing import Annotated

from fastapi import APIRouter, Depends, status

from app.modules.admins.editor import EditorDep
from app.modules.admins.sessions import current_admin
from app.modules.content.router import add_content_routes, service_of
from app.modules.editorial.schemas import (
    AdminFaqOut,
    AdminFaqPageOut,
    AdminPageOut,
    AdminPagePageOut,
    AdminTestimonialOut,
    AdminTestimonialPageOut,
    FaqFilters,
    FaqIn,
    FaqOrderIn,
    FaqUpdateIn,
    PageFilters,
    PageIn,
    PageUpdateIn,
    TestimonialFilters,
    TestimonialIn,
    TestimonialUpdateIn,
)
from app.modules.editorial.service import FaqService, PageService, TestimonialService

admin_router = APIRouter(
    prefix="/admin", tags=["admin content"], dependencies=[Depends(current_admin)]
)


@admin_router.put("/faqs/order", status_code=status.HTTP_204_NO_CONTENT)
async def order_faqs(
    body: FaqOrderIn,
    editor: EditorDep,
    service: Annotated[FaqService, Depends(service_of(FaqService))],
) -> None:
    await service.order(editor, body)


add_content_routes(
    admin_router,
    "/pages",
    PageService,
    filters=PageFilters,
    create=PageIn,
    update=PageUpdateIn,
    out=AdminPageOut,
    page=AdminPagePageOut,
)
add_content_routes(
    admin_router,
    "/faqs",
    FaqService,
    filters=FaqFilters,
    create=FaqIn,
    update=FaqUpdateIn,
    out=AdminFaqOut,
    page=AdminFaqPageOut,
)
add_content_routes(
    admin_router,
    "/testimonials",
    TestimonialService,
    filters=TestimonialFilters,
    create=TestimonialIn,
    update=TestimonialUpdateIn,
    out=AdminTestimonialOut,
    page=AdminTestimonialPageOut,
)
