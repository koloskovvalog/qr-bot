"""Conservative, local-only drafts for the seller; no sends or payment actions."""
import re

REVIEW = "Нужна ручная проверка: готовый ответ не отправляй."
RULES = (
    (re.compile(r"https?://|t\.me/|www\.|[\w-]+\.(?:ru|com|net|io)\b|"
                r"\b(?:парол\w*|код\w*|seed|otp|cvv|pin|секрет\w*|реквизит\w*|"
                r"отмен\w*|спор\w*|возврат\w*|верни\w*|чарджбэк|"
                r"друг\w*\s+(?:человек|карт\w*|аккаунт\w*)|чуж\w*\s+карт\w*|"
                r"refund|cancel|dispute|password)\b", re.I), None),
    (re.compile(r"не\s+(?:прош\w*|получа\w*|работа\w*|сканиру\w*)|"
                r"\b(?:ошибк\w*|завис\w*|просроч\w*|неверн\w*|failed|error)\b", re.I),
     "Если деньги уже списались, не оплачивайте повторно. Напишите о проблеме в чате этой сделки, чтобы я мог сверить статус."),
    (re.compile(r"\b(?:не\s+оплатил\w*|не\s+перев[её]л\w*|not\s+paid)\b", re.I), None),
    (re.compile(r"\b(?:оплатил\w*|оплачено|перев[её]л\w*|отправил\w*|поступил\w*|"
                r"ушло|получил\w*|подтвер[дь]\w*|paid|transferred)\b", re.I),
     "Спасибо. Проверю фактическое поступление по этому ордеру. Если платёж уже списался, не отправляйте его повторно."),
    (re.compile(r"как\s+оплатить|куда\s+(?:платить|перевести)|\b(?:qr|сбп)\b|how\s+to\s+pay", re.I),
     "Используйте только способ оплаты, указанный в карточке этой сделки xRocket. Проверьте сумму и реквизиты перед оплатой."),
    (re.compile(r"где\s+(?:крипт\w*|монет\w*|usdt)|когда\s+(?:отпустишь|выпустишь|получу)|"
                r"\b(?:крипт\w*|usdt)\b|when\s+release", re.I),
     "Криптовалюта будет доступна после подтверждения получения оплаты по этому ордеру. Статус можно проверить в карточке сделки."),
    (re.compile(r"^(?:привет|здравствуйте|добрый день|добрый вечер|hello|hi)[!?.\s]*$", re.I),
     "Здравствуйте! Если есть вопрос по оплате, напишите его здесь, в чате сделки."),
)


def buyer_reply(question: str) -> str | None:
    if not isinstance(question, str) or not 1 <= len(question.strip()) <= 500:
        return None
    for pattern, reply in RULES:
        if pattern.search(question.strip()):
            return reply
    return None
