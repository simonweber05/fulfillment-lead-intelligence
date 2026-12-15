import hashlib
import hmac
import secrets

SESSION_COOKIE_NAME = "fli_session"
SESSION_TTL_DAYS = 14
PASSWORD_RESET_TTL_MINUTES = 60
PBKDF2_ITERATIONS = 600_000
MAX_FAILED_LOGIN_ATTEMPTS = 5
ACCOUNT_LOCKOUT_MINUTES = 15
RESET_REQUEST_COOLDOWN_SECONDS = 60

COMMON_WEAK_PASSWORDS: frozenset[str] = frozenset(
    {
        "12345678",
        "123456789",
        "1234567890",
        "87654321",
        "00000000",
        "11111111",
        "password",
        "password1",
        "password123",
        "passwort",
        "passwort1",
        "passwort123",
        "qwertzui",
        "qwertz123",
        "qwertyui",
        "qwerty123",
        "abcdefgh",
        "iloveyou",
        "admin123",
        "admin1234",
        "welcome1",
        "letmein1",
        "changeme",
        "fulfillment",
    }
)


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        PBKDF2_ITERATIONS,
    )
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt}${dk.hex()}"


DUMMY_PASSWORD_HASH = hash_password("dummy-timing-shield-constant-secret")


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        algo, raw_iters, salt, expected_hex = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt.encode("utf-8"),
            int(raw_iters),
        )
        return hmac.compare_digest(dk.hex(), expected_hex)
    except Exception:
        return False


def needs_password_rehash(stored_hash: str) -> bool:
    try:
        algo, raw_iters, _salt, _hex = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return True
        return int(raw_iters) < PBKDF2_ITERATIONS
    except Exception:
        return True


def validate_password_strength(password: str, *, email: str | None = None) -> None:
    if len(password) < 8:
        raise ValueError("Das Passwort muss mindestens 8 Zeichen lang sein.")
    if len(password) > 128:
        raise ValueError("Das Passwort darf maximal 128 Zeichen lang sein.")
    if not password.strip():
        raise ValueError("Das Passwort darf nicht nur aus Leerzeichen bestehen.")

    lowered = password.strip().lower()
    if lowered in COMMON_WEAK_PASSWORDS:
        raise ValueError(
            "Dieses Passwort ist zu häufig oder unsicher. Bitte wähle ein stärkeres Passwort."
        )
    if len(set(lowered)) < 3:
        raise ValueError(
            "Das Passwort ist zu einfach (zu wenige unterschiedliche Zeichen)."
        )

    if email:
        norm_email = email.strip().lower()
        local_part = norm_email.split("@", 1)[0]
        if lowered == norm_email or (len(local_part) >= 4 and lowered == local_part):
            raise ValueError(
                "Das Passwort darf nicht mit deiner E-Mail-Adresse übereinstimmen."
            )


def summarize_user_agent(raw_ua: str | None) -> str:
    if not raw_ua:
        return "Unbekanntes Gerät"
    ua = raw_ua.lower()

    if "edg/" in ua:
        browser = "Edge"
    elif "firefox/" in ua:
        browser = "Firefox"
    elif "chrome/" in ua and "safari/" in ua:
        browser = "Chrome"
    elif "safari/" in ua:
        browser = "Safari"
    elif "testclient" in ua or "python" in ua or "httpx" in ua:
        browser = "API-Client"
    else:
        browser = "Browser"

    if "windows" in ua:
        os_name = "Windows"
    elif "iphone" in ua or "ipad" in ua:
        os_name = "iOS"
    elif "mac os" in ua or "macintosh" in ua:
        os_name = "macOS"
    elif "android" in ua:
        os_name = "Android"
    elif "linux" in ua:
        os_name = "Linux"
    else:
        os_name = ""

    return f"{browser} · {os_name}" if os_name else browser


def hash_session_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def mask_secret(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip()
    if len(cleaned) <= 8:
        return "••••"
    return f"{cleaned[:6]}••••{cleaned[-4:]}"
