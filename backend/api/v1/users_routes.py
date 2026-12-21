from typing import Annotated

from dishka.integrations.fastapi import FromDishka
from fastapi import APIRouter, Query, Response

from api.core.auth import require
from api.core.files import XLSX_RESPONSES, xlsx_response
from api.core.params import IdPath
from api.core.routing import UnitOfWorkRoute
from api.schemas import Page
from api.schemas.user_schemas import UserFilters, UserListParams, UserResponse
from app.enums import Permission
from app.schemas import AdminPrincipal
from app.services import ExportService, UserService, VkLinkService

router = APIRouter(prefix="/users", tags=["users"], route_class=UnitOfWorkRoute)


@router.get("", dependencies=[require(Permission.USERS_VIEW)])
async def list_users(
    params: Annotated[UserListParams, Query()],
    user_service: FromDishka[UserService],
) -> Page[UserResponse]:
    users = await user_service.search_page(params.q, params)
    return Page.from_paginated(users, params, UserResponse.from_dto)


@router.get(
    "/export",
    dependencies=[require(Permission.USERS_VIEW)],
    response_class=Response,
    responses=XLSX_RESPONSES,
)
async def export_users(
    filters: Annotated[UserFilters, Query()],
    export_service: FromDishka[ExportService],
) -> Response:
    file = await export_service.users(filters.q)
    return xlsx_response(file)


@router.post("/{user_id}/vk/unlink")
async def unlink_vk(
    actor: Annotated[AdminPrincipal, require(Permission.USERS_VK_UNLINK)],
    user_id: IdPath,
    vk_link_service: FromDishka[VkLinkService],
) -> UserResponse:
    user = await vk_link_service.unlink(user_id, actor)
    return UserResponse.from_dto(user)
