"""The eight /admin endpoints every content type has."""

from collections.abc import Callable
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status

from app.core.content import StatusAction
from app.core.db import SessionDep
from app.core.fields import VersionIn
from app.core.pagination import PageMetaOut
from app.modules.admins.editor import EditorDep, ReauthedEditorDep
from app.modules.content.service import ContentService

ACTIONS: tuple[StatusAction, ...] = ("publish", "unpublish", "archive")


def service_of[S: ContentService[Any, Any]](service: type[S]) -> Callable[..., S]:
    def build(request: Request, session: SessionDep) -> S:
        return service(session, request.app.state.services)

    return build


# The body and filter types differ per content type; FastAPI reads them from the
# annotations, which a type checker cannot follow for a variable.
def add_content_routes(  # noqa: PLR0913  # one argument per part of the contract
    router: APIRouter,
    path: str,
    service: type[ContentService[Any, Any]],
    *,
    filters: Any,
    create: Any,
    update: Any,
    out: Any,
    page: type[PageMetaOut],
    action_paths: bool = False,
) -> None:
    """`action_paths`: /publish, /unpublish and /archive one by one, as the contract has
    them for destinations; otherwise as one path with `{action}`."""
    service_dep = Annotated[Any, Depends(service_of(service))]
    name = path.strip("/").replace("-", "_")

    async def list_items(
        filters: Annotated[filters, Query()],
        service: service_dep,
    ) -> Any:
        items, total = await service.page(filters)
        return page.model_validate(filters.meta(total) | {"items": items})

    async def create_item(
        body: create,
        editor: EditorDep,
        service: service_dep,
    ) -> Any:
        return await service.create(editor, body)

    async def get_item(id: UUID, service: service_dep) -> Any:  # noqa: A002
        return await service.get(id)

    async def update_item(
        id: UUID,  # noqa: A002
        body: update,
        editor: EditorDep,
        service: service_dep,
    ) -> Any:
        return await service.update(editor, id, body)

    async def delete_item(
        id: UUID,  # noqa: A002
        editor: ReauthedEditorDep,
        service: service_dep,
    ) -> None:
        await service.delete(editor, id)

    async def set_status(
        id: UUID,  # noqa: A002
        action: StatusAction,
        body: VersionIn,
        editor: EditorDep,
        service: service_dep,
    ) -> Any:
        return await service.set_status(editor, id, action, body.version)

    def one_action(action: StatusAction) -> Callable[..., Any]:
        async def set_one_status(
            id: UUID,  # noqa: A002
            body: VersionIn,
            editor: EditorDep,
            service: service_dep,
        ) -> Any:
            return await service.set_status(editor, id, action, body.version)

        return set_one_status

    item = f"{path}/{{id}}"
    router.get(path, response_model=page, name=f"list_{name}")(list_items)
    router.post(
        path, response_model=out, status_code=status.HTTP_201_CREATED, name=f"create_{name}"
    )(create_item)
    router.get(item, response_model=out, name=f"get_{name}")(get_item)
    router.patch(item, response_model=out, name=f"update_{name}")(update_item)
    router.delete(item, status_code=status.HTTP_204_NO_CONTENT, name=f"delete_{name}")(delete_item)
    if action_paths:
        for action in ACTIONS:
            router.post(f"{item}/{action}", response_model=out, name=f"{action}_{name}")(
                one_action(action)
            )
    else:
        router.post(f"{item}/{{action}}", response_model=out, name=f"set_{name}_status")(set_status)
