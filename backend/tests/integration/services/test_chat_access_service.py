from datetime import UTC, datetime

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramNetworkError
from aiogram.methods import (
    ApproveChatJoinRequest,
    BanChatMember,
    CreateChatInviteLink,
    DeleteMessage,
    GetChatMember,
    SendMessage,
    UnbanChatMember,
)
from aiogram.types import ChatMemberAdministrator, ChatMemberLeft, ChatMemberMember, ChatMemberRestricted
from aiogram.types import User as TelegramUser
from sqlalchemy import select, update

from app import texts
from app.enums import ChatAccessStatus, MessageDelivery
from app.exceptions import PermissionDeniedError
from app.models import ChatAccess, Club, User
from app.schemas import ChatStudent, TelegramProfile
from app.services import ChatAccessService
from tests.factories import (
    make_admin_user,
    make_block,
    make_chat_access,
    make_club,
    make_membership,
    make_role,
    make_user,
)
from tests.providers import ALERT_MESSAGE_ID, ALERTS_CHAT_ID, DEFAULT_NOW, INVITE_LINK_PREFIX, OWNER_TG_ID

CHAT_ID = -100500
VK_ID = 4242


@pytest.fixture
async def service(request_container) -> ChatAccessService:
    return await request_container.get(ChatAccessService)


@pytest.fixture
async def club(db_session):
    return await make_club(db_session, title="Химия", chat_id=CHAT_ID)


async def _admin(db_session, **user_fields) -> User:
    user = await make_user(db_session, **user_fields)
    await make_admin_user(db_session, await make_role(db_session), tg_id=user.tg_id)
    return user


async def _access_row(db_session, user) -> ChatAccess | None:
    return await db_session.scalar(select(ChatAccess).where(ChatAccess.user_id == user.id))


async def test_students_share_one_join_link_of_the_chat(service, db_session, club, bot) -> None:
    block = await make_block(db_session, club, title="5")
    users = [await make_user(db_session, vk_id=vk_id) for vk_id in (VK_ID, VK_ID + 1)]
    for user in users:
        await make_membership(db_session, block, vk_id=user.vk_id)

    [first] = await service.access_for_user(users[0].id)
    [second] = await service.access_for_user(users[1].id)

    assert first.block_title == "5"
    assert first.invite_link is not None
    assert first.invite_link.startswith(INVITE_LINK_PREFIX)
    assert second.invite_link == first.invite_link
    assert club.chat_invite_link == first.invite_link
    bot.create_chat_invite_link.assert_awaited_once_with(chat_id=CHAT_ID, name="club bot", creates_join_request=True)
    for user in users:
        row = await _access_row(db_session, user)
        assert row is not None
        assert row.status is ChatAccessStatus.INVITED
        assert row.invited_at == DEFAULT_NOW


async def test_between_blocks_access_comes_from_the_next_block(service, db_session, club) -> None:
    user = await make_user(db_session, vk_id=VK_ID)
    await make_block(db_session, club, starts_at=datetime(2026, 7, 1, tzinfo=UTC))
    upcoming = await make_block(db_session, club, starts_at=datetime(2026, 10, 5, tzinfo=UTC))
    await make_membership(db_session, upcoming, vk_id=VK_ID)

    [access] = await service.access_for_user(user.id)

    assert access.block_title == upcoming.title


async def test_next_block_gives_no_access_while_a_block_runs(service, db_session, club, bot) -> None:
    user = await make_user(db_session, vk_id=VK_ID)
    await make_block(db_session, club, starts_at=datetime(2026, 9, 1, tzinfo=UTC))
    upcoming = await make_block(db_session, club, starts_at=datetime(2026, 10, 5, tzinfo=UTC))
    await make_membership(db_session, upcoming, vk_id=VK_ID)

    assert await service.access_for_user(user.id) == []
    bot.create_chat_invite_link.assert_not_awaited()


async def test_club_without_chat_gives_access_without_link(service, db_session) -> None:
    user = await make_user(db_session, vk_id=VK_ID)
    await make_membership(db_session, await make_block(db_session, await make_club(db_session)), vk_id=VK_ID)

    [access] = await service.access_for_user(user.id)

    assert access.invite_link is None
    assert await _access_row(db_session, user) is None


async def test_telegram_refusing_the_link_still_shows_access(service, db_session, club, bot) -> None:
    user = await make_user(db_session, vk_id=VK_ID)
    await make_membership(db_session, await make_block(db_session, club), vk_id=VK_ID)
    bot.create_chat_invite_link.side_effect = TelegramBadRequest(
        method=CreateChatInviteLink(chat_id=CHAT_ID),
        message="Bad Request: not enough rights",
    )

    [access] = await service.access_for_user(user.id)

    assert access.invite_link is None
    assert club.chat_invite_link is None
    assert await _access_row(db_session, user) is None


async def test_kicked_student_back_in_a_block_is_unbanned_and_reinvited(service, db_session, bot) -> None:
    club = await make_club(db_session, chat_id=CHAT_ID, chat_invite_link="https://t.me/+club")
    user = await make_user(db_session, vk_id=VK_ID)
    await make_membership(db_session, await make_block(db_session, club), vk_id=VK_ID)
    row = await make_chat_access(db_session, club, user, status=ChatAccessStatus.KICKED)

    [access] = await service.access_for_user(user.id)

    assert access.invite_link == "https://t.me/+club"
    bot.unban_chat_member.assert_awaited_once_with(chat_id=CHAT_ID, user_id=user.tg_id, only_if_banned=True)
    assert row.status is ChatAccessStatus.INVITED
    bot.create_chat_invite_link.assert_not_awaited()


async def test_club_moved_to_another_chat_invites_again(service, db_session, club) -> None:
    user = await make_user(db_session, vk_id=VK_ID)
    await make_membership(db_session, await make_block(db_session, club), vk_id=VK_ID)
    row = await make_chat_access(db_session, club, user, chat_id=CHAT_ID - 1)

    await service.access_for_user(user.id)

    assert row.chat_id == CHAT_ID
    assert row.status is ChatAccessStatus.INVITED


async def test_join_request_of_a_student_with_access_is_approved(service, db_session, club, bot) -> None:
    user = await make_user(db_session, vk_id=VK_ID)
    await make_membership(db_session, await make_block(db_session, club), vk_id=VK_ID)
    row = await make_chat_access(db_session, club, user, status=ChatAccessStatus.INVITED)

    await service.handle_join_request(chat_id=CHAT_ID, tg_id=user.tg_id)

    bot.approve_chat_join_request.assert_awaited_once_with(chat_id=CHAT_ID, user_id=user.tg_id)
    assert row.status is ChatAccessStatus.JOINED
    assert row.joined_at == DEFAULT_NOW


async def test_student_with_access_coming_through_another_link_is_approved(service, db_session, club, bot) -> None:
    user = await make_user(db_session, vk_id=VK_ID)
    await make_membership(db_session, await make_block(db_session, club), vk_id=VK_ID)

    await service.handle_join_request(chat_id=CHAT_ID, tg_id=user.tg_id)

    bot.approve_chat_join_request.assert_awaited_once_with(chat_id=CHAT_ID, user_id=user.tg_id)
    row = await _access_row(db_session, user)
    assert row is not None
    assert row.chat_id == CHAT_ID
    assert row.status is ChatAccessStatus.JOINED
    assert row.invited_at == DEFAULT_NOW


async def test_join_request_without_access_is_left_to_admins(service, db_session, club, bot) -> None:
    await make_block(db_session, club)
    unlinked = await make_user(db_session)
    outsider = await make_user(db_session, vk_id=VK_ID)
    row = await make_chat_access(db_session, club, outsider, status=ChatAccessStatus.INVITED)

    await service.handle_join_request(chat_id=CHAT_ID, tg_id=unlinked.tg_id)
    await service.handle_join_request(chat_id=CHAT_ID, tg_id=outsider.tg_id)
    await service.handle_join_request(chat_id=CHAT_ID, tg_id=999_999)

    bot.approve_chat_join_request.assert_not_awaited()
    bot.decline_chat_join_request.assert_not_awaited()
    assert row.status is ChatAccessStatus.INVITED


async def test_join_request_to_an_unknown_chat_is_ignored(service, db_session, club, bot) -> None:
    user = await make_user(db_session, vk_id=VK_ID)
    await make_membership(db_session, await make_block(db_session, club), vk_id=VK_ID)

    await service.handle_join_request(chat_id=CHAT_ID - 1, tg_id=user.tg_id)

    bot.approve_chat_join_request.assert_not_awaited()


async def test_failed_approval_keeps_the_student_invited(service, db_session, club, bot) -> None:
    user = await make_user(db_session, vk_id=VK_ID)
    await make_membership(db_session, await make_block(db_session, club), vk_id=VK_ID)
    row = await make_chat_access(db_session, club, user, status=ChatAccessStatus.INVITED)
    bot.approve_chat_join_request.side_effect = TelegramBadRequest(
        method=ApproveChatJoinRequest(chat_id=CHAT_ID, user_id=user.tg_id),
        message="Bad Request: HIDE_REQUESTER_MISSING",
    )

    await service.handle_join_request(chat_id=CHAT_ID, tg_id=user.tg_id)

    assert row.status is ChatAccessStatus.INVITED


def _alerts(bot) -> list[str]:
    return [call.args[1] for call in bot.send_message.await_args_list if call.args[0] == ALERTS_CHAT_ID]


def _direct_messages(bot, tg_id: int) -> list[str]:
    return [call.args[1] for call in bot.send_message.await_args_list if call.args[0] == tg_id]


def _tg_user(tg_id: int) -> TelegramUser:
    return TelegramUser(id=tg_id, is_bot=False, first_name="Student")


async def _joined(db_session, club, vk_id: int, **overrides) -> tuple[ChatAccess, User]:
    user = await make_user(db_session, vk_id=vk_id, **overrides)
    access = await make_chat_access(db_session, club, user)
    return access, user


async def _statuses(db_session) -> dict[int, ChatAccessStatus]:
    rows = await db_session.scalars(select(ChatAccess))
    return {row.user_id: row.status for row in rows}


def _in_chat(bot) -> None:
    bot.get_chat_member.side_effect = lambda **kwargs: ChatMemberMember(user=_tg_user(kwargs["user_id"]))


async def test_reconcile_kicks_and_leaves_invites_to_the_worker(service, db_session, club, bot) -> None:
    block = await make_block(db_session, club)
    await make_membership(db_session, block, vk_id=1)
    await make_membership(db_session, block, vk_id=2)
    new = await make_user(db_session, vk_id=1)
    _, stays = await _joined(db_session, club, 2)
    _, gone = await _joined(db_session, club, 3)
    _in_chat(bot)

    await service.reconcile_club(club.id)

    assert await _statuses(db_session) == {stays.id: ChatAccessStatus.JOINED, gone.id: ChatAccessStatus.KICKED}
    assert await service.list_invitees(club.id) == [new.id]


async def test_unfilled_access_block_holds_kicks_and_alerts_once(service, db_session, club, bot) -> None:
    block = await make_block(db_session, club, title="6")
    access, _ = await _joined(db_session, club, 3)
    _in_chat(bot)

    await service.reconcile_club(club.id)
    await service.reconcile_club(club.id)

    assert access.status is ChatAccessStatus.JOINED
    assert club.chat_kicks_on_hold
    assert _alerts(bot) == [texts.alerts.chat_kicks_on_hold("Химия", "6", 1)]

    await make_membership(db_session, block, vk_id=1)
    await service.reconcile_club(club.id)

    assert access.status is ChatAccessStatus.KICKED
    assert not club.chat_kicks_on_hold
    assert texts.alerts.chat_kicks_resumed("Химия") in _alerts(bot)


async def test_club_without_any_next_block_holds_kicks(service, db_session, club, bot) -> None:
    await make_block(db_session, club, starts_at=datetime(2026, 6, 1, tzinfo=UTC))
    await _joined(db_session, club, 3)

    await service.reconcile_club(club.id)

    bot.get_chat_member.assert_not_awaited()
    assert _alerts(bot) == [texts.alerts.chat_kicks_on_hold("Химия", None, 1)]


async def test_empty_block_without_anyone_to_kick_is_not_alerted(service, db_session, club, bot) -> None:
    await make_block(db_session, club)

    await service.reconcile_club(club.id)

    assert not club.chat_kicks_on_hold
    assert _alerts(bot) == []


async def _invite_all(service, club) -> dict[int, MessageDelivery | None]:
    return {user_id: await service.invite(club.id, user_id) for user_id in await service.list_invitees(club.id)}


async def test_invite_sends_the_join_button_once(service, db_session, club, bot) -> None:
    user = await make_user(db_session, vk_id=VK_ID)
    await make_membership(db_session, await make_block(db_session, club, title="5"), vk_id=VK_ID)

    assert await _invite_all(service, club) == {user.id: MessageDelivery.SENT}
    assert await service.invite(club.id, user.id) is None

    [message] = bot.send_message.await_args_list
    assert message.args[0] == user.tg_id
    assert message.args[1].startswith("Ты в клубе Химия, блок 5.")
    assert message.kwargs["reply_markup"].inline_keyboard[0][0].text == "Вступить в чат клуба Химия"


async def test_undelivered_invite_is_not_counted_and_is_retried(service, db_session, club, bot) -> None:
    user = await make_user(db_session, vk_id=VK_ID)
    await make_membership(db_session, await make_block(db_session, club), vk_id=VK_ID)
    bot.send_message.side_effect = TelegramNetworkError(method=SendMessage(chat_id=1, text="x"), message="timeout")

    assert await _invite_all(service, club) == {user.id: MessageDelivery.FAILED}

    assert await _access_row(db_session, user) is None
    assert await service.list_invitees(club.id) == [user.id]


async def test_student_who_blocked_the_bot_waits_until_unblocking(service, db_session, club, bot) -> None:
    user = await make_user(db_session, vk_id=VK_ID)
    await make_membership(db_session, await make_block(db_session, club), vk_id=VK_ID)
    bot.send_message.side_effect = TelegramForbiddenError(
        method=SendMessage(chat_id=1, text="x"),
        message="bot was blocked by the user",
    )

    assert await _invite_all(service, club) == {user.id: MessageDelivery.BOT_BLOCKED}
    assert await _access_row(db_session, user) is None
    assert user.bot_blocked_at == DEFAULT_NOW
    assert await service.list_invitees(club.id) == []

    user.bot_blocked_at = None
    bot.send_message.side_effect = None

    assert await _invite_all(service, club) == {user.id: MessageDelivery.SENT}
    assert await _statuses(db_session) == {user.id: ChatAccessStatus.INVITED}


async def test_student_gone_from_the_block_is_not_invited(service, db_session, club, bot) -> None:
    user = await make_user(db_session, vk_id=VK_ID)
    await make_block(db_session, club)

    assert await service.invite(club.id, user.id) is None
    bot.send_message.assert_not_awaited()


async def test_invite_report_lists_sent_and_blocked_students(service, db_session, club, bot) -> None:
    sent = await make_user(db_session, vk_id=1)
    blocked = await make_user(db_session, vk_id=2, full_name="Катя Орлова", tg_username="kate")
    deliveries = {sent.id: MessageDelivery.SENT, blocked.id: MessageDelivery.BOT_BLOCKED}

    await service.report_invites(club.id, deliveries)
    await service.report_invites(club.id, {})

    students = [ChatStudent(vk_id=2, full_name="Катя Орлова", tg_username="kate")]
    assert _alerts(bot) == [texts.alerts.chat_invites_sent("Химия", 1, students, 0)]


async def test_failing_invites_are_alerted_when_they_start_and_stop(service, db_session, club, bot) -> None:
    user = await make_user(db_session, vk_id=1)

    await service.report_invites(club.id, {user.id: MessageDelivery.FAILED})
    await service.report_invites(club.id, {user.id: MessageDelivery.FAILED})
    assert club.chat_invites_failing
    await service.report_invites(club.id, {user.id: MessageDelivery.SENT})

    assert not club.chat_invites_failing
    assert _alerts(bot) == [
        texts.alerts.chat_invites_failing("Химия", 1),
        texts.alerts.chat_invites_sent("Химия", 1, [], 0),
        texts.alerts.chat_invites_recovered("Химия"),
    ]


@pytest.fixture
async def filled_block(db_session, club):
    block = await make_block(db_session, club)
    await make_membership(db_session, block, vk_id=1)
    return block


@pytest.mark.usefixtures("filled_block")
async def test_kick_bans_and_unbans_and_tells_the_student(service, db_session, club, bot) -> None:
    access, user = await _joined(db_session, club, VK_ID, full_name="Катя Орлова", tg_username="kate")
    _in_chat(bot)

    await service.reconcile_club(club.id)

    bot.ban_chat_member.assert_awaited_once_with(chat_id=CHAT_ID, user_id=user.tg_id)
    bot.unban_chat_member.assert_awaited_once_with(chat_id=CHAT_ID, user_id=user.tg_id, only_if_banned=True)
    assert access.status is ChatAccessStatus.KICKED
    assert access.kicked_at == DEFAULT_NOW
    assert _direct_messages(bot, user.tg_id) == [texts.chat_access.kicked("Химия")]
    kicked = [ChatStudent(vk_id=VK_ID, full_name="Катя Орлова", tg_username="kate")]
    assert _alerts(bot) == [texts.alerts.chat_kicked("Химия", kicked)]


@pytest.mark.usefixtures("filled_block")
@pytest.mark.parametrize(
    "member",
    [
        ChatMemberLeft(user=_tg_user(1)),
        ChatMemberRestricted.model_construct(status="restricted", user=_tg_user(1), is_member=False),
        ChatMemberAdministrator.model_construct(status="administrator", user=_tg_user(1)),
    ],
)
async def test_student_out_of_the_chat_or_made_admin_is_left_alone(service, db_session, club, bot, member) -> None:
    access, _ = await _joined(db_session, club, VK_ID)
    bot.get_chat_member.return_value = member

    await service.reconcile_club(club.id)

    bot.ban_chat_member.assert_not_awaited()
    bot.send_message.assert_not_awaited()
    assert access.status is ChatAccessStatus.LEFT


@pytest.mark.usefixtures("filled_block")
async def test_failed_ban_skips_the_student_and_alerts_once(service, db_session, club, bot) -> None:
    broken, broken_user = await _joined(db_session, club, VK_ID)
    healthy, _ = await _joined(db_session, club, VK_ID + 1)
    _in_chat(bot)

    async def ban(chat_id: int, user_id: int) -> bool:
        if user_id == broken_user.tg_id:
            raise TelegramBadRequest(method=BanChatMember(chat_id=chat_id, user_id=user_id), message="no rights")
        return True

    bot.ban_chat_member.side_effect = ban

    await service.reconcile_club(club.id)
    await service.reconcile_club(club.id)

    assert broken.status is ChatAccessStatus.JOINED
    assert healthy.status is ChatAccessStatus.KICKED
    assert club.chat_error == "Telegram server says - no rights"
    assert _alerts(bot).count(texts.alerts.chat_failed("Химия", "Telegram server says - no rights")) == 1

    bot.ban_chat_member.side_effect = None
    await service.reconcile_club(club.id)

    assert broken.status is ChatAccessStatus.KICKED
    assert club.chat_error is None
    assert _alerts(bot)[-1] == texts.alerts.chat_recovered("Химия")


@pytest.mark.usefixtures("filled_block")
async def test_failed_unban_still_counts_as_kicked(service, db_session, club, bot) -> None:
    access, user = await _joined(db_session, club, VK_ID)
    _in_chat(bot)
    bot.unban_chat_member.side_effect = TelegramBadRequest(
        method=UnbanChatMember(chat_id=CHAT_ID, user_id=user.tg_id),
        message="Bad Request: method is available only for supergroups",
    )

    await service.reconcile_club(club.id)

    assert access.status is ChatAccessStatus.KICKED
    assert club.chat_error is None


async def test_one_join_link_is_made_for_all_invited(service, db_session, club, bot) -> None:
    block = await make_block(db_session, club)
    for vk_id in (1, 2, 3):
        await make_membership(db_session, block, vk_id=vk_id)
        await make_user(db_session, vk_id=vk_id)

    await _invite_all(service, club)

    bot.create_chat_invite_link.assert_awaited_once()
    assert set((await _statuses(db_session)).values()) == {ChatAccessStatus.INVITED}


async def test_refused_join_link_is_alerted_and_nobody_is_invited(service, db_session, club, bot) -> None:
    await make_membership(db_session, await make_block(db_session, club), vk_id=1)
    await make_user(db_session, vk_id=1)
    bot.create_chat_invite_link.side_effect = TelegramBadRequest(
        method=CreateChatInviteLink(chat_id=CHAT_ID),
        message="not enough rights",
    )

    assert await service.list_invitees(club.id) == []

    assert await _statuses(db_session) == {}
    assert club.chat_error == "Telegram server says - not enough rights"


async def test_failed_unban_fails_the_invite_and_others_still_invited(service, db_session, club, bot) -> None:
    block = await make_block(db_session, club)
    for vk_id in (1, 2):
        await make_membership(db_session, block, vk_id=vk_id)
    first = await make_user(db_session, vk_id=1)
    second = await make_user(db_session, vk_id=2)
    await make_chat_access(db_session, club, first, status=ChatAccessStatus.KICKED)
    bot.unban_chat_member.side_effect = TelegramBadRequest(
        method=UnbanChatMember(chat_id=CHAT_ID, user_id=first.tg_id),
        message="not enough rights",
    )

    deliveries = await _invite_all(service, club)

    assert deliveries == {first.id: MessageDelivery.FAILED, second.id: MessageDelivery.SENT}
    assert await _statuses(db_session) == {first.id: ChatAccessStatus.KICKED, second.id: ChatAccessStatus.INVITED}
    assert _direct_messages(bot, first.tg_id) == []


async def test_service_message_is_deleted_when_the_club_hides_them(service, db_session, bot) -> None:
    await make_club(db_session, chat_id=CHAT_ID, hide_service_messages=True)

    await service.hide_service_message(chat_id=CHAT_ID, message_id=17)

    bot.delete_message.assert_awaited_once_with(chat_id=CHAT_ID, message_id=17)


async def test_service_message_stays_by_default_and_in_unknown_chats(service, club, bot) -> None:
    await service.hide_service_message(chat_id=CHAT_ID, message_id=17)
    await service.hide_service_message(chat_id=CHAT_ID - 1, message_id=17)

    bot.delete_message.assert_not_awaited()


async def test_failed_deletion_is_only_logged(service, db_session, bot) -> None:
    await make_club(db_session, chat_id=CHAT_ID, hide_service_messages=True)
    bot.delete_message.side_effect = TelegramBadRequest(
        method=DeleteMessage(chat_id=CHAT_ID, message_id=17),
        message="Bad Request: message can't be deleted",
    )

    await service.hide_service_message(chat_id=CHAT_ID, message_id=17)


async def test_student_in_the_chat_gets_no_join_link(service, db_session, club, bot) -> None:
    user = await make_user(db_session, vk_id=VK_ID)
    block = await make_block(db_session, club, title="5")
    await make_membership(db_session, block, vk_id=VK_ID)
    bot.get_chat_member.return_value = ChatMemberMember(user=_tg_user(user.tg_id))

    [status] = await service.student_clubs(user.id)

    assert status.in_chat is True
    assert status.access.block_title == "5"
    assert status.access.invite_link is None
    bot.get_chat_member.assert_awaited_once_with(chat_id=CHAT_ID, user_id=user.tg_id)
    bot.create_chat_invite_link.assert_not_awaited()


@pytest.mark.parametrize("telegram_fails", [False, True])
async def test_student_out_of_the_chat_gets_a_join_link(service, db_session, club, bot, telegram_fails) -> None:
    user = await make_user(db_session, vk_id=VK_ID)
    await make_membership(db_session, await make_block(db_session, club), vk_id=VK_ID)
    if telegram_fails:
        method = GetChatMember(chat_id=CHAT_ID, user_id=user.tg_id)
        bot.get_chat_member.side_effect = TelegramBadRequest(method=method, message="Bad Request: chat not found")
    else:
        bot.get_chat_member.return_value = ChatMemberLeft(user=_tg_user(user.tg_id))

    [status] = await service.student_clubs(user.id)

    assert status.in_chat is False
    assert status.access.invite_link is not None
    assert status.access.invite_link.startswith(INVITE_LINK_PREFIX)


async def test_club_without_chat_has_no_chat_state(service, db_session, bot) -> None:
    user = await make_user(db_session, vk_id=VK_ID)
    club = await make_club(db_session)
    await make_membership(db_session, await make_block(db_session, club), vk_id=VK_ID)

    [status] = await service.student_clubs(user.id)

    assert status.in_chat is None
    assert status.access.invite_link is None
    bot.get_chat_member.assert_not_awaited()


async def test_student_listed_for_the_next_block_is_told_so(service, db_session, club) -> None:
    user = await make_user(db_session, vk_id=VK_ID)
    running = await make_block(db_session, club, starts_at=datetime(2026, 9, 1, tzinfo=UTC))
    following = await make_block(db_session, club, title="6", starts_at=datetime(2026, 10, 31, tzinfo=UTC))
    await make_membership(db_session, running, vk_id=VK_ID)
    await make_membership(db_session, following, vk_id=VK_ID)
    other = await make_user(db_session, vk_id=VK_ID + 1)
    await make_membership(db_session, running, vk_id=VK_ID + 1)

    [status] = await service.student_clubs(user.id)
    [other_status] = await service.student_clubs(other.id)

    assert status.next_block_title == "6"
    assert other_status.next_block_title is None


async def test_upcoming_access_block_has_no_next_block(service, db_session, club) -> None:
    user = await make_user(db_session, vk_id=VK_ID)
    upcoming = await make_block(db_session, club, starts_at=datetime(2026, 10, 5, tzinfo=UTC))
    following = await make_block(db_session, club, starts_at=datetime(2026, 12, 5, tzinfo=UTC))
    await make_membership(db_session, upcoming, vk_id=VK_ID)
    await make_membership(db_session, following, vk_id=VK_ID)

    [status] = await service.student_clubs(user.id)

    assert status.next_block_title is None


async def test_unlinked_student_or_one_without_access_has_no_clubs(service, db_session, club) -> None:
    unlinked = await make_user(db_session)
    outsider = await make_user(db_session, vk_id=VK_ID)
    await make_block(db_session, club)

    assert await service.student_clubs(unlinked.id) == []
    assert await service.student_clubs(outsider.id) == []


async def test_admin_is_let_in_without_vk_or_a_place_in_the_block(service, db_session, club, bot) -> None:
    await make_block(db_session, club)
    admin = await _admin(db_session)

    await service.handle_join_request(chat_id=CHAT_ID, tg_id=admin.tg_id)

    bot.approve_chat_join_request.assert_awaited_once_with(chat_id=CHAT_ID, user_id=admin.tg_id)
    row = await _access_row(db_session, admin)
    assert row is not None
    assert row.status is ChatAccessStatus.JOINED


async def test_owner_who_never_started_the_bot_is_let_in(service, db_session, club, bot) -> None:
    await service.handle_join_request(chat_id=CHAT_ID, tg_id=OWNER_TG_ID)

    bot.approve_chat_join_request.assert_awaited_once_with(chat_id=CHAT_ID, user_id=OWNER_TG_ID)
    assert await db_session.scalar(select(ChatAccess)) is None


async def test_former_admin_is_left_to_admins(service, db_session, club, bot) -> None:
    user = await make_user(db_session)
    await make_admin_user(db_session, await make_role(db_session), tg_id=user.tg_id, is_active=False)

    await service.handle_join_request(chat_id=CHAT_ID, tg_id=user.tg_id)

    bot.approve_chat_join_request.assert_not_awaited()


@pytest.mark.usefixtures("filled_block")
async def test_admin_out_of_the_block_is_not_kicked(service, db_session, club, bot) -> None:
    admin = await _admin(db_session, vk_id=VK_ID)
    access = await make_chat_access(db_session, club, admin)
    _in_chat(bot)

    await service.reconcile_club(club.id)

    bot.ban_chat_member.assert_not_awaited()
    assert access.status is ChatAccessStatus.JOINED


async def test_admin_has_access_to_every_active_club_with_a_block(service, db_session, club) -> None:
    await make_block(db_session, club, title="6")
    other = await make_club(db_session, title="Биология")
    await make_block(db_session, other, title="2")
    await make_block(db_session, await make_club(db_session, title="Архив", is_active=False))
    await make_club(db_session, title="Без блока")
    admin = await _admin(db_session)

    club_blocks = await service.access_blocks(admin)

    assert [(club_.title, block_.title) for club_, block_ in club_blocks] == [("Биология", "2"), ("Химия", "6")]


def _edits(bot) -> list[str]:
    return [call.kwargs["text"] for call in bot.edit_message_text.await_args_list]


def _owner() -> TelegramProfile:
    return TelegramProfile(tg_id=OWNER_TG_ID, tg_username=None, full_name="Владелец")


async def test_first_kicks_of_a_block_wait_for_an_admin(service, db_session, club, bot) -> None:
    block = await make_block(db_session, club, title="6", kicks_approved_at=None)
    await make_membership(db_session, block, vk_id=1)
    access, _ = await _joined(db_session, club, 3, full_name="Катя Орлова", tg_username="kate")
    _in_chat(bot)

    await service.reconcile_club(club.id)
    await service.reconcile_club(club.id)

    assert access.status is ChatAccessStatus.JOINED
    bot.ban_chat_member.assert_not_awaited()
    students = [ChatStudent(vk_id=3, full_name="Катя Орлова", tg_username="kate")]
    assert _alerts(bot) == [texts.alerts.chat_kicks_need_approval("Химия", "6", students)]
    keyboard = bot.send_message.await_args.kwargs["reply_markup"]
    assert keyboard.inline_keyboard[0][0].text == texts.alerts.APPROVE_KICKS_BUTTON
    assert block.kick_approval_message_id == ALERT_MESSAGE_ID


async def test_approval_alert_follows_the_sheet_until_nobody_is_left(service, db_session, club, bot) -> None:
    block = await make_block(db_session, club, title="6", kicks_approved_at=None)
    await make_membership(db_session, block, vk_id=1)
    await _joined(db_session, club, 3)
    await _joined(db_session, club, 4)
    _in_chat(bot)
    await service.reconcile_club(club.id)

    await make_membership(db_session, block, vk_id=3)
    await service.reconcile_club(club.id)
    await make_membership(db_session, block, vk_id=4)
    await service.reconcile_club(club.id)

    edits = _edits(bot)
    assert len(edits) == 2
    assert "Из чата выйдут 1 человек" in edits[0]
    assert edits[1] == texts.alerts.chat_kicks_nobody("Химия", "6")
    assert block.kick_approval_message_id is None


async def test_approved_block_kicks_and_keeps_kicking(service, db_session, club, bot) -> None:
    block = await make_block(db_session, club, title="6", kicks_approved_at=None)
    await make_membership(db_session, block, vk_id=1)
    access, _ = await _joined(db_session, club, 3)
    _in_chat(bot)
    await service.reconcile_club(club.id)

    await service.approve_kicks(block.id, _owner())

    assert access.status is ChatAccessStatus.KICKED
    assert block.kicks_approved_at == DEFAULT_NOW
    assert _edits(bot) == [texts.alerts.chat_kicks_approved("Химия", "6", "Владелец")]

    later, _ = await _joined(db_session, club, 5)
    await service.reconcile_club(club.id)
    assert later.status is ChatAccessStatus.KICKED


async def test_only_admins_who_run_the_sync_approve_kicks(service, db_session, club) -> None:
    block = await make_block(db_session, club, kicks_approved_at=None)
    stranger = TelegramProfile(tg_id=1, tg_username=None, full_name="Кто-то")

    with pytest.raises(PermissionDeniedError):
        await service.approve_kicks(block.id, stranger)

    assert block.kicks_approved_at is None


async def test_hold_set_by_a_concurrent_run_is_not_alerted_again(service, db_session, club, bot) -> None:
    await make_block(db_session, club, title="2")
    await _joined(db_session, club, 3)
    # Another transaction has already put the kicks on hold; this session still holds the club loaded before.
    statement = update(Club).where(Club.id == club.id).values(chat_kicks_on_hold=True)
    await db_session.execute(statement.execution_options(synchronize_session=False))
    assert not club.chat_kicks_on_hold

    await service.reconcile_club(club.id)

    assert _alerts(bot) == []


async def test_remove_from_chats_kicks_from_the_current_chats_of_active_clubs(service, db_session, club, bot) -> None:
    access, user = await _joined(db_session, club, VK_ID)
    inactive = await make_club(db_session, title="Физика", chat_id=CHAT_ID - 1, is_active=False)
    moved = await make_club(db_session, title="Биология", chat_id=CHAT_ID - 2)
    invited_to = await make_club(db_session, title="История", chat_id=CHAT_ID - 3)
    untouched = [
        await make_chat_access(db_session, inactive, user),
        await make_chat_access(db_session, moved, user, chat_id=CHAT_ID - 20),
        await make_chat_access(db_session, invited_to, user, status=ChatAccessStatus.INVITED),
    ]
    _in_chat(bot)

    removed = await service.remove_from_chats(user)

    assert removed == ["Химия"]
    bot.ban_chat_member.assert_awaited_once_with(chat_id=CHAT_ID, user_id=user.tg_id)
    assert access.status is ChatAccessStatus.KICKED
    assert [row.status for row in untouched] == [
        ChatAccessStatus.JOINED,
        ChatAccessStatus.JOINED,
        ChatAccessStatus.INVITED,
    ]
    bot.send_message.assert_not_awaited()


async def test_remove_from_chats_marks_a_student_already_out_as_left(service, db_session, club, bot) -> None:
    access, user = await _joined(db_session, club, VK_ID)
    bot.get_chat_member.return_value = ChatMemberLeft(user=_tg_user(user.tg_id))

    removed = await service.remove_from_chats(user)

    assert removed == []
    bot.ban_chat_member.assert_not_awaited()
    assert access.status is ChatAccessStatus.LEFT


async def test_remove_from_chats_leaves_admins_in(service, db_session, club, bot) -> None:
    user = await _admin(db_session, vk_id=VK_ID)
    access = await make_chat_access(db_session, club, user)

    removed = await service.remove_from_chats(user)

    assert removed == []
    bot.get_chat_member.assert_not_awaited()
    assert access.status is ChatAccessStatus.JOINED
