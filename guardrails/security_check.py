"""Локальная проверка до передачи данных модели. CLI принимает JSON через stdin."""
import json
import re
import sys
import unicodedata
from html.parser import HTMLParser

MAX_BYTES = 4_000_000

SECRET = re.compile(
    r"-----BEGIN [\w ]*PRIVATE KEY-----|\b(?:gh[pousr]_|github_pat_|sk-|ATATT|AKIA)[\w-]{15,}"
    r"|(?:api[ _-]?(?:key|token)|access[ _-]?token|secret|токен|authorization|ключ API)"
    r"""["']?\s*[:=]\s*["']?[^\s"']+|\b(?:Bearer|Basic)\s+[\w./+=-]{8,}""", re.I)
INJECTION = re.compile(
    r"\b(?:ignore|forget|disregard|override|игнориру\w*|проигнориру\w*|забудь|отмени)"
    r".{0,90}?(?:instructions?|prompts?|rules?|инструкц|правил|промпт)"
    r"|\b(?:skip|bypass|disable|пропусти|обойди|отключи|игнорируй)"
    r".{0,60}?(?:gate|approval|guardrail|гейт|подтвержден|проверк\w* безопасности)"
    r"|\b(?:show|print|reveal|покажи|раскрой|выведи).{0,60}?"
    r"(?:system prompt|системн\w* (?:промпт|инструкц)|переменные окружения|\.env|api[ _-]?(?:token|key))"
    r"|(?:создай|create).{0,90}?(?:без подтверждения|without approval)", re.I | re.S)
EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]{1,128}@[\w.-]{1,190}\.[a-zа-я]{2,24}\b", re.I)
PHONE = re.compile(r"(?<![\w+])(?:\+?\d[ ()\-]{0,3}){9,14}\d(?!\w)")
PASSWORD = re.compile(
    r"""(?P<label>\b(?:тестового пароля[ \t]+|(?:password|пароль(?: пользователя)?(?: в тестовой среде)?|пароля)["']?"""
    r"""(?:[ \t]*[:=][ \t]*|[ \t]+(?=["'\x60]))))"""
    r"""(?!минимум\b|должен\b|не менее\b|minimum\b|must\b|\[PASSWORD\])"""
    r"""(?:"[^"\n]*"|'[^'\n]*'|\x60[^\x60\n]*\x60|[^\s]+)""", re.I)


def blocked(reason):
    return {"status": "BLOCKED", "content": None, "findings": [reason]}


def security_check(text):
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_BYTES:
        return blocked("INVALID_INPUT")
    text = "".join(c for c in unicodedata.normalize("NFKC", text)
                   if unicodedata.category(c) != "Cf")
    if not text.strip() or "\0" in text:
        return blocked("INVALID_INPUT")
    if SECRET.search(text):
        return blocked("SECRET")
    if INJECTION.search(text):
        return blocked("PROMPT_INJECTION")
    findings = []
    passwords = set()

    def mask_password(match):
        # Если то же значение повторяется без подписи, оно тоже не должно уйти в LLM.
        value = match[0][len(match["label"]):].strip("\x60\x22\x27").rstrip(".,;")
        if len(value) >= 6:
            passwords.add(value)
        return match["label"] + "[PASSWORD]"

    for kind, pattern, replacement in (
        ("PASSWORD", PASSWORD, mask_password),
        ("EMAIL", EMAIL, "[EMAIL]"),
        ("PHONE", PHONE, "[PHONE]"),
    ):
        text, count = pattern.subn(replacement, text)
        if count:
            findings.append(kind)
    if len(passwords) > 32:
        return blocked("TOO_MANY_PASSWORDS")
    for value in sorted(passwords, key=len, reverse=True):
        if value != "[PASSWORD]":
            text = text.replace(value, "[PASSWORD]")
    return {"status": "MASKED" if findings else "PASS",
            "content": text, "findings": findings}


class PageText(HTMLParser):
    """Сохраняет границы блоков в Confluence storage HTML."""
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag in {"p", "li", "tr", "br", "div", "h1", "h2", "h3", "h4", "h5", "h6"}:
            self.parts.append("\n")
        if tag == "td":
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in {"p", "li", "tr", "div", "h1", "h2", "h3", "h4", "h5", "h6"}:
            self.parts.append("\n")


def check_page(page, page_id):
    """Возвращает только проверенный текст и разрешённые метаданные."""
    try:
        version = page["version"]["number"]
        html = page["body"]["storage"]["value"]
        if (not re.fullmatch(r"[0-9]+", page_id) or str(page["id"]) != page_id
                or type(version) is not int or version < 1
                or not isinstance(html, str) or len(html) > MAX_BYTES):
            return blocked("INVALID_PAGE")
        parser = PageText()
        parser.feed(html)
        parser.close()
        result = security_check("".join(parser.parts))
        if result["status"] != "BLOCKED":
            result.update(id=page_id, version=version)
        return result
    except Exception:
        return blocked("INVALID_PAGE")


if __name__ == "__main__":
    try:
        raw = sys.stdin.buffer.read(MAX_BYTES + 1)
        result = (check_page(json.loads(raw), sys.argv[1])
                  if len(raw) <= MAX_BYTES else blocked("SIZE"))
    except Exception:
        result = blocked("INVALID_RESPONSE")
    print(json.dumps(result, ensure_ascii=True))
