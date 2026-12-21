from datetime import UTC, datetime

from app.enums import Permission
from tests.factories import make_admin_user, make_role, make_user
from tests.xlsx import read_xlsx


async def test_list_users_with_search(api_client, login_as, db_session) -> None:
    await login_as(await make_admin_user(db_session, await make_role(db_session, Permission.USERS_VIEW)))
    user = await make_user(
        db_session,
        full_name="Анна Белова",
        vk_id=42,
        vk_linked_at=datetime(2026, 9, 1, 9, 0, tzinfo=UTC),
    )
    await make_user(db_session, full_name="Борис")

    response = await api_client.get("/api/v1/users", params={"q": "анна"})

    assert response.status_code == 200
    body = response.json()
    assert body["total_items"] == 1
    assert body["items"][0]["id"] == user.id
    assert body["items"][0]["vk_id"] == 42
    assert body["items"][0]["vk_linked_at"] == "2026-09-01T09:00:00Z"


async def test_users_require_permission(api_client, login_as, db_session) -> None:
    await login_as(await make_admin_user(db_session, await make_role(db_session)))

    response = await api_client.get("/api/v1/users")

    assert response.status_code == 403


async def test_export_users(api_client, login_as, db_session) -> None:
    await login_as(await make_admin_user(db_session, await make_role(db_session, Permission.USERS_VIEW)))
    await make_user(db_session, full_name="Анна Белова")

    response = await api_client.get("/api/v1/users/export", params={"q": "анна"})

    assert response.status_code == 200
    assert response.headers["content-disposition"] == 'attachment; filename="users.xlsx"'
    assert [row[0] for row in read_xlsx(response.content)[1:]] == ["Анна Белова"]


async def test_export_users_requires_permission(api_client, login_as, db_session) -> None:
    await login_as(await make_admin_user(db_session, await make_role(db_session, Permission.CLUBS_VIEW)))

    response = await api_client.get("/api/v1/users/export")

    assert response.status_code == 403
    assert response.json()["code"] == "PERMISSION_DENIED"


async def test_unlink_vk(api_client, login_as, db_session) -> None:
    await login_as(await make_admin_user(db_session, await make_role(db_session, Permission.USERS_VK_UNLINK)))
    user = await make_user(db_session, vk_id=42, vk_linked_at=datetime(2026, 9, 1, 9, 0, tzinfo=UTC))

    response = await api_client.post(f"/api/v1/users/{user.id}/vk/unlink")

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == user.id
    assert body["vk_id"] is None
    assert body["vk_linked_at"] is None


async def test_unlink_vk_of_user_without_vk(api_client, login_as, db_session) -> None:
    await login_as(await make_admin_user(db_session, await make_role(db_session, Permission.USERS_VK_UNLINK)))
    user = await make_user(db_session)

    response = await api_client.post(f"/api/v1/users/{user.id}/vk/unlink")

    assert response.status_code == 409
    assert response.json()["code"] == "VK_NOT_LINKED"


async def test_unlink_vk_of_unknown_user(api_client, login_as, db_session) -> None:
    await login_as(await make_admin_user(db_session, await make_role(db_session, Permission.USERS_VK_UNLINK)))

    response = await api_client.post("/api/v1/users/999999/vk/unlink")

    assert response.status_code == 404
    assert response.json()["code"] == "USER_NOT_FOUND"


async def test_unlink_vk_requires_permission(api_client, login_as, db_session) -> None:
    await login_as(await make_admin_user(db_session, await make_role(db_session, Permission.USERS_VIEW)))
    user = await make_user(db_session, vk_id=42)

    response = await api_client.post(f"/api/v1/users/{user.id}/vk/unlink")

    assert response.status_code == 403
    assert response.json()["code"] == "PERMISSION_DENIED"
    assert user.vk_id == 42
