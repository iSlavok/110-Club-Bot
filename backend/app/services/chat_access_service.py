from aiogram import Bot
from aiogram.enums import ChatMemberStatus
from aiogram.exceptions import TelegramAPIError
from aiogram.types import ChatMemberRestricted, ResultChatMemberUnion
from loguru import logger

from app import texts
from app.enums import ChatAccessStatus, MessageDelivery, Permission
from app.exceptions import BlockNotFoundError, ChatRemovalFailedError, ClubNotFoundError, PermissionDeniedError
from app.models import Block, ChatAccess, Club, User
from app.queries import ChatAccessQueries
from app.repositories import BlockRepository, ChatAccessRepository, ClubRepository, MembershipRepository, UserRepository
from app.schemas import ChatStudent, ClubAccess, StudentClubStatus, TelegramProfile
from app.services.bot_admin_service import BotAdminService
from app.services.direct_message_service import DirectMessageService
from app.telegram import AdminAlerts, chat_invite_keyboard, kick_approval_keyboard
from app.utils import Clock

REINVITED_STATUSES = (ChatAccessStatus.LEFT, ChatAccessStatus.KICKED)
OUT_OF_CHAT_STATUSES = (ChatMemberStatus.LEFT, ChatMemberStatus.KICKED)
CHAT_ADMIN_STATUSES = (ChatMemberStatus.CREATOR, ChatMemberStatus.ADMINISTRATOR)
ERROR_MAX_LEN = 1000
JOIN_LINK_NAME = "club bot"


# The bot lets in only students with access and admins, and never declines a request: admins approve everyone else
# by hand. Admins are members of every active club: they join any chat, see its schedule and are never removed.
class ChatAccessService:
    def __init__(
        self,
        *,
        chat_access_repository: ChatAccessRepository,
        chat_access_queries: ChatAccessQueries,
        club_repository: ClubRepository,
        block_repository: BlockRepository,
        membership_repository: MembershipRepository,
        user_repository: UserRepository,
        bot_admin_service: BotAdminService,
        direct_message_service: DirectMessageService,
        bot: Bot,
        admin_alerts: AdminAlerts,
        clock: Clock,
    ) -> None:
        self._chat_access_repository = chat_access_repository
        self._chat_access_queries = chat_access_queries
        self._club_repository = club_repository
        self._block_repository = block_repository
        self._membership_repository = membership_repository
        self._user_repository = user_repository
        self._bot_admin_service = bot_admin_service
        self._direct_message_service = direct_message_service
        self._bot = bot
        self._admin_alerts = admin_alerts
        self._clock = clock

    async def list_chat_club_ids(self) -> list[int]:
        clubs = await self._club_repository.list_with_chat()
        return [club.id for club in clubs]

    # Runs in the caller's transaction (sheet sync, confirmed removal, chat job), so it sees members changed just
    # before. Telegram errors are collected per student and alerted, never raised: they must not undo the caller.
    # Kicks only: invites go out from the worker, one student per transaction (see invite).
    async def reconcile_club(self, club_id: int) -> None:
        club = await self._club_repository.get_for_update(club_id)
        if club is None or not club.is_active or club.chat_id is None:
            return
        chat_id = club.chat_id
        block = await self._block_repository.get_access_block(club_id=club.id, now=self._clock.now())
        # An access block without members means the sheet is not filled yet: kicking then would empty the chat.
        filled: Block | None = None
        if block is not None and await self._membership_repository.exists_for_block(block.id):
            filled = block
        kick_ids = await self._chat_access_queries.list_joined_without_access(
            club_id=club.id,
            chat_id=chat_id,
            block_id=filled.id if filled is not None else None,
        )
        on_hold = filled is None and bool(kick_ids)
        await self._set_kicks_on_hold(club, on_hold=on_hold, block=block, waiting=len(kick_ids))
        if filled is None:
            return
        if filled.kicks_approved_at is None:
            await self._ask_kick_approval(club, filled, kick_ids)
            return
        errors: list[str] = []
        kicked: list[ChatStudent] = []
        for access_id in kick_ids:
            try:
                member = await self._kick(club, access_id)
            except TelegramAPIError as error:
                logger.warning("Cannot kick chat access {} of club {}: {}", access_id, club.id, error)
                errors.append(str(error))
                continue
            if member is not None:
                kicked.append(member)
        await self._report(
            club,
            kicked=kicked,
            attempted=bool(kick_ids),
            error=errors[0] if errors else None,
        )

    # Without a VK the reconcile never checks the user again, so a reset link takes them out of every chat at once.
    # A Telegram failure aborts the reset; chats already left are marked as such when it is tried again.
    async def remove_from_chats(self, user: User) -> list[str]:
        removed: list[str] = []
        accesses = await self._chat_access_repository.list_joined_for_user(user.id)
        for access in accesses:
            club = await self._club_repository.get_by_id(access.club_id)
            if club is None or not club.is_active or club.chat_id != access.chat_id:
                continue
            try:
                is_removed = await self._remove_from_chat(club, access, user)
            except TelegramAPIError as error:
                logger.warning("Cannot remove user {} from the chat of club {}: {}", user.id, club.id, error)
                raise ChatRemovalFailedError(club.title) from error
            if is_removed:
                removed.append(club.title)
        return removed

    # Makes the join link before the run: without it nobody can be invited, and a chat the bot cannot manage is
    # alerted once for the club instead of once per student.
    async def list_invitees(self, club_id: int) -> list[int]:
        club = await self._club_repository.get_for_update(club_id)
        if club is None or not club.is_active or club.chat_id is None:
            return []
        block = await self._block_repository.get_access_block(club_id=club.id, now=self._clock.now())
        if block is None:
            return []
        user_ids = await self._chat_access_queries.list_users_to_invite(
            club_id=club.id,
            chat_id=club.chat_id,
            block_id=block.id,
        )
        if not user_ids or club.chat_invite_link is not None:
            return user_ids
        try:
            await self._chat_link(club, club.chat_id)
        except TelegramAPIError as error:
            logger.warning("Cannot make the join link of club {}: {}", club.id, error)
            await self._report(club, kicked=[], attempted=True, error=str(error))
            return []
        await self._report(club, kicked=[], attempted=True, error=None)
        return user_ids

    # One student per call, each in its own transaction: a failure late in a run of a thousand invites must not undo
    # the ones already sent. The student counts as invited only once the message is delivered.
    async def invite(self, club_id: int, user_id: int) -> MessageDelivery | None:
        club = await self._club_repository.get_by_id(club_id)
        if club is None or not club.is_active or club.chat_id is None or club.chat_invite_link is None:
            return None
        user = await self._user_repository.get_for_update(user_id)
        if user is None or user.vk_id is None or user.bot_blocked_at is not None:
            return None
        block = await self._access_block(club, user.vk_id)
        if block is None:
            return None
        access = await self._chat_access_repository.get_for_user(club_id=club.id, user_id=user.id)
        if access is not None and access.chat_id == club.chat_id and access.status not in REINVITED_STATUSES:
            return None
        try:
            await self._lift_ban(access, club.chat_id, user)
        except TelegramAPIError as error:
            logger.warning("Cannot unban user {} in the chat of club {}: {}", user.id, club.id, error)
            return MessageDelivery.FAILED
        item = self._club_access(club, block, club.chat_invite_link)
        keyboard = chat_invite_keyboard([item])
        delivery = await self._direct_message_service.send(user, texts.chat_access.invite(item), keyboard)
        if delivery is MessageDelivery.SENT:
            await self._mark_invited(access, club.id, club.chat_id, user)
            logger.info("User {} invited to the chat of club {}", user.id, club.id)
        return delivery

    # A summary only when something happened; failures are alerted when they start and stop, not on every run.
    async def report_invites(self, club_id: int, deliveries: dict[int, MessageDelivery]) -> None:
        club = await self._club_repository.get_for_update(club_id)
        if club is None:
            return
        sent = sum(delivery is MessageDelivery.SENT for delivery in deliveries.values())
        failed = sum(delivery is MessageDelivery.FAILED for delivery in deliveries.values())
        blocked_ids = [user_id for user_id, delivery in deliveries.items() if delivery is MessageDelivery.BOT_BLOCKED]
        if sent or blocked_ids:
            blocked_users = await self._user_repository.list_by_ids(blocked_ids) if blocked_ids else []
            blocked = [
                ChatStudent(vk_id=user.vk_id, full_name=user.full_name, tg_username=user.tg_username)
                for user in blocked_users
                if user.vk_id is not None
            ]
            await self._admin_alerts.send(texts.alerts.chat_invites_sent(club.title, sent, blocked, failed))
        failing = failed > 0
        if failing == club.chat_invites_failing:
            return
        club.chat_invites_failing = failing
        await self._club_repository.flush()
        if failing:
            await self._admin_alerts.send(texts.alerts.chat_invites_failing(club.title, failed))
        else:
            await self._admin_alerts.send(texts.alerts.chat_invites_recovered(club.title))

    async def approve_kicks(self, block_id: int, decider: TelegramProfile) -> None:
        if not await self._bot_admin_service.has_permission(decider.tg_id, Permission.SYNC_RUN):
            raise PermissionDeniedError
        block = await self._block_repository.get_by_id(block_id)
        if block is None:
            raise BlockNotFoundError(block_id)
        club = await self._club_repository.get_by_id(block.club_id)
        if club is None:
            raise ClubNotFoundError(block.club_id)
        if block.kicks_approved_at is None:
            block.kicks_approved_at = self._clock.now()
            await self._block_repository.flush()
            logger.info("Kicks of block {} approved by {}", block.id, decider.tg_id)
        if block.kick_approval_message_id is not None:
            text = texts.alerts.chat_kicks_approved(club.title, block.title, decider.full_name)
            await self._admin_alerts.edit(block.kick_approval_message_id, text)
        await self.reconcile_club(club.id)

    async def access_blocks(self, user: User) -> list[tuple[Club, Block]]:
        is_admin = await self._bot_admin_service.is_admin(user.tg_id)
        if not is_admin and user.vk_id is None:
            return []
        club_blocks: list[tuple[Club, Block]] = []
        clubs = await self._club_repository.list_active()
        for club in clubs:
            if is_admin:
                block = await self._block_repository.get_access_block(club_id=club.id, now=self._clock.now())
            elif user.vk_id is not None:
                block = await self._access_block(club, user.vk_id)
            else:
                block = None
            if block is not None:
                club_blocks.append((club, block))
        return club_blocks

    # Every access comes with the student's join link: showing the status is the moment they need it.
    async def access_for_user(self, user_id: int) -> list[ClubAccess]:
        user = await self._user_repository.get_by_id(user_id)
        if user is None:
            return []
        access: list[ClubAccess] = []
        club_blocks = await self.access_blocks(user)
        for club, block in club_blocks:
            invite_link = await self._try_invite_link(club, user)
            access.append(self._club_access(club, block, invite_link))
        return access

    # Telegram is asked directly: a student an admin let in by hand is in the chat too.
    async def student_clubs(self, user_id: int) -> list[StudentClubStatus]:
        user = await self._user_repository.get_by_id(user_id)
        if user is None:
            return []
        statuses: list[StudentClubStatus] = []
        club_blocks = await self.access_blocks(user)
        for club, block in club_blocks:
            in_chat = await self._is_in_chat(club, user)
            invite_link = await self._try_invite_link(club, user) if in_chat is False else None
            next_block_title = None
            if user.vk_id is not None:
                next_block_title = await self._next_block_title(club, block, user.vk_id)
            statuses.append(
                StudentClubStatus(
                    access=self._club_access(club, block, invite_link),
                    in_chat=in_chat,
                    next_block_title=next_block_title,
                ),
            )
        return statuses

    # The link does not matter, the student who asked does: a forwarded link lets nobody else in.
    async def handle_join_request(self, *, chat_id: int, tg_id: int) -> None:
        club = await self._club_repository.get_active_by_chat_id(chat_id)
        if club is None:
            return
        user = await self._user_repository.get_by_tg_id(tg_id)
        if not await self._bot_admin_service.is_admin(tg_id):
            if user is None or user.vk_id is None:
                logger.info("Join request of {} to club {} without a linked VK, left to admins", tg_id, club.id)
                return
            if await self._access_block(club, user.vk_id) is None:
                logger.info("Join request of user {} to club {} without access, left to admins", user.id, club.id)
                return
        try:
            await self._bot.approve_chat_join_request(chat_id=chat_id, user_id=tg_id)
        except TelegramAPIError as error:
            logger.warning("Cannot approve the join request of {} to club {}: {}", tg_id, club.id, error)
            return
        # An admin who never started the bot has no user row to keep the access in.
        if user is None:
            logger.info("Admin {} joined the chat of club {}", tg_id, club.id)
            return
        now = self._clock.now()
        access = await self._chat_access_repository.get_for_user(club_id=club.id, user_id=user.id)
        if access is None:
            access = ChatAccess(club_id=club.id, user_id=user.id, invited_at=now)
            self._chat_access_repository.add(access)
        access.chat_id = chat_id
        access.status = ChatAccessStatus.JOINED
        access.joined_at = now
        await self._chat_access_repository.flush()
        logger.info("User {} joined the chat of club {}", user.id, club.id)

    # Join and leave notices clutter the chat; Telegram has no setting to turn them off.
    async def hide_service_message(self, *, chat_id: int, message_id: int) -> None:
        club = await self._club_repository.get_active_by_chat_id(chat_id)
        if club is None or not club.hide_service_messages:
            return
        try:
            await self._bot.delete_message(chat_id=chat_id, message_id=message_id)
        except TelegramAPIError as error:
            logger.warning("Cannot delete service message {} in club {}: {}", message_id, club.id, error)

    def _club_access(self, club: Club, block: Block, invite_link: str | None) -> ClubAccess:
        return ClubAccess(
            club_title=club.title,
            block_title=block.title,
            invite_link=invite_link,
        )

    async def _kick(self, club: Club, access_id: int) -> ChatStudent | None:
        access = await self._chat_access_repository.get_with_user(access_id)
        if access is None or access.user.vk_id is None:
            return None
        user, vk_id = access.user, access.user.vk_id
        if not await self._remove_from_chat(club, access, user):
            return None
        await self._direct_message_service.send(user, texts.chat_access.kicked(club.title))
        return ChatStudent(vk_id=vk_id, full_name=user.full_name, tg_username=user.tg_username)

    # False when nobody was removed: admins stay, and one already out of the chat only gets marked as left.
    async def _remove_from_chat(self, club: Club, access: ChatAccess, user: User) -> bool:
        if await self._bot_admin_service.is_admin(user.tg_id):
            return False
        member = await self._bot.get_chat_member(chat_id=access.chat_id, user_id=user.tg_id)
        if not _in_chat(member) or member.status in CHAT_ADMIN_STATUSES:
            # A student made a chat admin is managed by hand from then on.
            access.status = ChatAccessStatus.LEFT
            await self._chat_access_repository.flush()
            return False
        await self._bot.ban_chat_member(chat_id=access.chat_id, user_id=user.tg_id)
        access.status = ChatAccessStatus.KICKED
        access.kicked_at = self._clock.now()
        await self._chat_access_repository.flush()
        logger.info("User {} kicked from the chat of club {}", user.id, club.id)
        try:
            await self._bot.unban_chat_member(chat_id=access.chat_id, user_id=user.tg_id, only_if_banned=True)
        except TelegramAPIError:
            # Not fatal: the ban is lifted again when the student is invited back.
            logger.exception("Cannot lift the ban of user {} in club {}", user.id, club.id)
        return True

    # attempted: without any Telegram call in the run the chat state is unknown, so a past error is kept.
    async def _report(self, club: Club, *, kicked: list[ChatStudent], attempted: bool, error: str | None) -> None:
        if kicked:
            await self._admin_alerts.send(texts.alerts.chat_kicked(club.title, kicked))
        if error is not None and club.chat_error is None:
            club.chat_error = error[:ERROR_MAX_LEN]
            await self._admin_alerts.send(texts.alerts.chat_failed(club.title, error))
        elif error is None and attempted and club.chat_error is not None:
            club.chat_error = None
            await self._admin_alerts.send(texts.alerts.chat_recovered(club.title))
        await self._club_repository.flush()

    # One alert per block, edited when the number of students to remove changes as curators fill the sheet.
    async def _ask_kick_approval(self, club: Club, block: Block, access_ids: list[int]) -> None:
        waiting = len(access_ids)
        if waiting == (block.kick_approval_waiting or 0):
            return
        block.kick_approval_waiting = waiting
        if waiting:
            accesses = await self._chat_access_repository.list_with_users(access_ids)
            students = [
                ChatStudent(
                    vk_id=access.user.vk_id, full_name=access.user.full_name, tg_username=access.user.tg_username
                )
                for access in accesses
                if access.user.vk_id is not None
            ]
            text = texts.alerts.chat_kicks_need_approval(club.title, block.title, students)
            keyboard = kick_approval_keyboard(block.id)
            if block.kick_approval_message_id is None:
                block.kick_approval_message_id = await self._admin_alerts.send(text, keyboard)
            else:
                await self._admin_alerts.edit(block.kick_approval_message_id, text, keyboard)
        elif block.kick_approval_message_id is not None:
            await self._admin_alerts.edit(
                block.kick_approval_message_id, texts.alerts.chat_kicks_nobody(club.title, block.title)
            )
            block.kick_approval_message_id = None
        await self._block_repository.flush()

    async def _set_kicks_on_hold(self, club: Club, *, on_hold: bool, block: Block | None, waiting: int) -> None:
        if club.chat_kicks_on_hold == on_hold:
            return
        club.chat_kicks_on_hold = on_hold
        await self._club_repository.flush()
        if on_hold:
            block_title = block.title if block is not None else None
            await self._admin_alerts.send(texts.alerts.chat_kicks_on_hold(club.title, block_title, waiting))
        else:
            await self._admin_alerts.send(texts.alerts.chat_kicks_resumed(club.title))

    async def _access_block(self, club: Club, vk_id: int) -> Block | None:
        block = await self._block_repository.get_access_block(club_id=club.id, now=self._clock.now())
        if block is None:
            return None
        is_member = await self._membership_repository.is_member(block_id=block.id, vk_id=vk_id)
        return block if is_member else None

    # An unknown state reads as "not in the chat": the student then gets a join link and loses nothing.
    async def _is_in_chat(self, club: Club, user: User) -> bool | None:
        if club.chat_id is None:
            return None
        try:
            member = await self._bot.get_chat_member(chat_id=club.chat_id, user_id=user.tg_id)
        except TelegramAPIError as error:
            logger.warning("Cannot check user {} in the chat of club {}: {}", user.id, club.id, error)
            return False
        return _in_chat(member)

    async def _next_block_title(self, club: Club, block: Block, vk_id: int) -> str | None:
        now = self._clock.now()
        if block.starts_at > now:
            return None
        upcoming = await self._block_repository.get_upcoming(club_id=club.id, now=now)
        if upcoming is None:
            return None
        is_member = await self._membership_repository.is_member(block_id=upcoming.id, vk_id=vk_id)
        return upcoming.title if is_member else None

    async def _try_invite_link(self, club: Club, user: User) -> str | None:
        if club.chat_id is None:
            return None
        try:
            invite_link = await self._chat_link(club, club.chat_id)
            access = await self._chat_access_repository.get_for_user(club_id=club.id, user_id=user.id)
            await self._lift_ban(access, club.chat_id, user)
            await self._mark_invited(access, club.id, club.chat_id, user)
        except TelegramAPIError:
            logger.exception("Cannot give the join link of club {} to user {}", club.id, user.id)
            return None
        return invite_link

    async def _chat_link(self, club: Club, chat_id: int) -> str:
        if club.chat_invite_link is not None:
            return club.chat_invite_link
        link = await self._bot.create_chat_invite_link(chat_id=chat_id, name=JOIN_LINK_NAME, creates_join_request=True)
        club.chat_invite_link = link.invite_link
        await self._club_repository.flush()
        return link.invite_link

    # A student the bot kicked stays banned until let back: a join link alone would not work.
    async def _lift_ban(self, access: ChatAccess | None, chat_id: int, user: User) -> None:
        if access is not None and access.chat_id == chat_id and access.status is ChatAccessStatus.KICKED:
            await self._bot.unban_chat_member(chat_id=chat_id, user_id=user.tg_id, only_if_banned=True)

    async def _mark_invited(self, access: ChatAccess | None, club_id: int, chat_id: int, user: User) -> None:
        now = self._clock.now()
        if access is not None and access.chat_id == chat_id:
            if access.status in REINVITED_STATUSES:
                access.status = ChatAccessStatus.INVITED
                access.invited_at = now
                await self._chat_access_repository.flush()
            return
        if access is None:
            access = ChatAccess(club_id=club_id, user_id=user.id)
            self._chat_access_repository.add(access)
        access.chat_id = chat_id
        access.status = ChatAccessStatus.INVITED
        access.invited_at = now
        access.joined_at = None
        access.kicked_at = None
        await self._chat_access_repository.flush()


def _in_chat(member: ResultChatMemberUnion) -> bool:
    if isinstance(member, ChatMemberRestricted):
        return member.is_member
    return member.status not in OUT_OF_CHAT_STATUSES
