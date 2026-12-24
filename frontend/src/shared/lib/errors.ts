import { ApiError } from '@/shared/api/http';

const MESSAGES: Record<string, string> = {
  NOT_AUTHENTICATED: 'Сессия закончилась, войдите снова.',
  PERMISSION_DENIED: 'Недостаточно прав.',
  PERMISSION_ESCALATION: 'Нельзя выдавать или менять права, которых нет у вас.',
  OWN_ACCESS_CHANGE: 'Нельзя менять свою роль или отключать себя.',
  OWNER_NOT_EDITABLE: 'Владельцы задаются на сервере и не редактируются.',
  INVALID_LOGIN_CODE: 'Код неверный или истёк. Запросите новый командой /login.',
  TOO_MANY_LOGIN_ATTEMPTS: 'Слишком много попыток. Подождите 15 минут.',
  INVALID_WIDGET_DATA: 'Telegram не подтвердил вход. Попробуйте ещё раз.',
  LOGIN_UNAVAILABLE: 'Вход временно недоступен. Попробуйте через пару минут.',
  TELEGRAM_UNAVAILABLE: 'Telegram сейчас недоступен. Попробуйте позже.',
  ADMIN_ACCESS_DENIED: 'У этого Telegram-аккаунта нет доступа к админке.',
  EMPTY_UPDATE: 'Нечего сохранять: ничего не изменилось.',
  ROLE_TITLE_TAKEN: 'Роль с таким названием уже есть.',
  ROLE_IN_USE: 'Роль назначена админам — сначала смените им роль.',
  ADMIN_ALREADY_EXISTS: 'Админ с таким Telegram id уже есть.',
  CLUB_NOT_FOUND: 'Клуб не найден.',
  CLUB_TITLE_TAKEN: 'Клуб с таким названием уже есть.',
  BLOCK_COLUMN_TAKEN: 'В этом клубе уже есть блок с таким столбцом таблицы.',
  INVALID_BLOCK_PERIOD: 'Блок должен заканчиваться позже, чем начинается.',
  BLOCK_HAS_MEMBERS: 'В блоке есть участники из таблицы — удалить нельзя.',
  LESSON_NOT_FOUND: 'Урок не найден.',
  LESSON_CANCELLED: 'Урок отменён — изменить его нельзя.',
  REMINDER_NOT_FOUND: 'Напоминание не найдено.',
  REMINDER_NOT_PENDING: 'Напоминание уже отправлено или отменено.',
  REMINDER_PREVIEW_UNAVAILABLE: 'У урока нет ДЗ — текст напоминания о дедлайне не собрать.',
  LESSON_ALREADY_STARTED: 'Урок уже начался — напоминать о нём поздно.',
  LESSON_HAS_NO_HOMEWORK: 'У урока нет ДЗ.',
  HOMEWORK_DEADLINE_PASSED: 'Дедлайн ДЗ уже прошёл.',
  CLUB_NOT_REACHABLE: 'Клуб выключен или у него не указаны чат и топик напоминаний.',
  CLUB_MESSAGE_NOT_FOUND: 'Сообщение не найдено.',
  CLUB_MESSAGE_NOT_PENDING: 'Сообщение уже отправлено или отменено.',
  CLUB_MESSAGE_SEND_TIME_PASSED: 'Это время уже прошло — выберите позже или отправьте сейчас.',
  USER_NOT_FOUND: 'Пользователь не найден.',
  VK_NOT_LINKED: 'У пользователя уже нет привязанного ВК.',
  CHAT_REMOVAL_FAILED: 'Не получилось убрать из чата, привязка не сброшена. Попробуйте ещё раз.',
  VK_LINK_MODE_NOT_CONFIGURED: 'Этот способ привязки VK не настроен на сервере.',
  CLUB_NOT_SYNCABLE: 'Клуб выключен или у него не указаны таблица и лист.',
  SHEET_SYNC_DISABLED: 'Синк выключен: на сервере не настроен ключ Google.',
  CLUB_HAS_NO_PLATFORM_COURSE: 'В настройках клуба не указан курс на платформе.',
  PLATFORM_COURSE_NOT_FOUND:
    'Курс клуба не найден на платформе — проверьте ссылку в настройках клуба.',
  PLATFORM_LESSON_NOT_FOUND: 'Урок не найден на платформе.',
  PLATFORM_LINKING_DISABLED: 'Платформа не подключена: на сервере не задан токен.',
  PLATFORM_TOKEN_REJECTED: 'Платформа не принимает токен. Владелец уже получил алерт.',
  PLATFORM_UNAVAILABLE: 'Платформа не отвечает. Урок можно сохранить без привязки.',
  VALIDATION_FAILED: 'Проверьте заполнение полей.',
};

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    return MESSAGES[error.code] ?? error.message;
  }
  return 'Не удалось связаться с сервером.';
}

/** Field errors from a 422 response keyed by body field name, ready for Mantine form.setErrors. */
export function fieldErrors(error: unknown): Record<string, string> {
  if (!(error instanceof ApiError)) {
    return {};
  }
  const entries = error.fields
    .filter((field) => field.loc[0] === 'body' && field.loc.length > 1)
    .map((field) => [field.loc.slice(1).join('.'), field.message] as const);
  return Object.fromEntries(entries);
}

export function isUnauthenticated(error: unknown): boolean {
  return error instanceof ApiError && error.status === 401;
}
