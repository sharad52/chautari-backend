"""/auth endpoints for visitors. Routers only translate HTTP to service calls."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status

from app.core.access import Access, declare
from app.core.bff import RequestMetaDep
from app.core.db import SessionDep
from app.core.ratelimit import visitor_limiter
from app.core.schemas import LoginIn, RefreshIn, TokenPairOut
from app.core.security import IssuedTokens
from app.modules.visitors.models import Visitor
from app.modules.visitors.schemas import (
    ChangePasswordIn,
    EmailIn,
    PasswordConfirmIn,
    ProfileUpdateIn,
    ResetPasswordIn,
    SignupIn,
    TokenIn,
    VisitorOut,
    VisitorSessionOut,
)
from app.modules.visitors.service import VisitorAuthService
from app.modules.visitors.sessions import CurrentVisitorDep

router = APIRouter(prefix="/auth", tags=["auth"])

PUBLIC = [declare(Access.PUBLIC)]


def auth_service(request: Request, session: SessionDep) -> VisitorAuthService:
    state = request.app.state
    return VisitorAuthService(
        session, state.services, state.settings, visitor_limiter(request), state.queue
    )


AuthServiceDep = Annotated[VisitorAuthService, Depends(auth_service)]


def session_out(visitor: Visitor, tokens: IssuedTokens) -> VisitorSessionOut:
    return VisitorSessionOut(
        access_token=tokens.access_token,
        access_token_expires_at=tokens.access_expires_at,
        refresh_token=tokens.refresh_token,
        refresh_token_expires_at=tokens.refresh_expires_at,
        visitor=VisitorOut.model_validate(visitor),
    )


@router.post("/signup", status_code=status.HTTP_202_ACCEPTED, dependencies=PUBLIC)
async def signup(body: SignupIn, meta: RequestMetaDep, service: AuthServiceDep) -> Response:
    await service.signup(body, meta)
    return Response(status_code=status.HTTP_202_ACCEPTED)


@router.post("/verify-email", dependencies=PUBLIC)
async def verify_email(
    body: TokenIn, meta: RequestMetaDep, service: AuthServiceDep
) -> VisitorSessionOut:
    visitor, tokens = await service.verify_email(body.token, meta)
    return session_out(visitor, tokens)


@router.post("/resend-verification", status_code=status.HTTP_202_ACCEPTED, dependencies=PUBLIC)
async def resend_verification(
    body: EmailIn, meta: RequestMetaDep, service: AuthServiceDep
) -> Response:
    await service.resend_verification(body.email, meta)
    return Response(status_code=status.HTTP_202_ACCEPTED)


@router.post("/login", dependencies=PUBLIC)
async def login(body: LoginIn, meta: RequestMetaDep, service: AuthServiceDep) -> VisitorSessionOut:
    visitor, tokens = await service.login(body.email, body.password, meta)
    return session_out(visitor, tokens)


@router.post("/refresh", dependencies=PUBLIC)
async def refresh(body: RefreshIn, meta: RequestMetaDep, service: AuthServiceDep) -> TokenPairOut:
    tokens = await service.refresh(body.refresh_token, meta)
    return TokenPairOut(
        access_token=tokens.access_token,
        access_token_expires_at=tokens.access_expires_at,
        refresh_token=tokens.refresh_token,
        refresh_token_expires_at=tokens.refresh_expires_at,
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, dependencies=PUBLIC)
async def logout(body: RefreshIn, service: AuthServiceDep) -> Response:
    await service.logout(body.refresh_token)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT)
async def logout_all(current: CurrentVisitorDep, service: AuthServiceDep) -> Response:
    await service.logout_all(current)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/forgot-password", status_code=status.HTTP_202_ACCEPTED, dependencies=PUBLIC)
async def forgot_password(body: EmailIn, meta: RequestMetaDep, service: AuthServiceDep) -> Response:
    await service.forgot_password(body.email, meta)
    return Response(status_code=status.HTTP_202_ACCEPTED)


@router.post("/reset-password", status_code=status.HTTP_204_NO_CONTENT, dependencies=PUBLIC)
async def reset_password(
    body: ResetPasswordIn, meta: RequestMetaDep, service: AuthServiceDep
) -> Response:
    await service.reset_password(body.token, body.password, meta)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/change-password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(
    body: ChangePasswordIn, current: CurrentVisitorDep, service: AuthServiceDep
) -> Response:
    await service.change_password(current, body.current_password, body.new_password)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/me")
async def get_me(current: CurrentVisitorDep) -> VisitorOut:
    return VisitorOut.model_validate(current.visitor)


@router.patch("/me")
async def update_me(
    body: ProfileUpdateIn, current: CurrentVisitorDep, service: AuthServiceDep
) -> VisitorOut:
    return VisitorOut.model_validate(await service.update_me(current, body))


@router.delete("/me", status_code=status.HTTP_204_NO_CONTENT)
async def delete_me(
    body: PasswordConfirmIn, current: CurrentVisitorDep, service: AuthServiceDep
) -> Response:
    await service.delete_me(current, body.password)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
