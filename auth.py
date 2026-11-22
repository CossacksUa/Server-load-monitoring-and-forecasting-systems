"""Користувачі дашборду: PBKDF2-хеші паролів, ролі, захист від підбору пароля."""
import hashlib
import hmac
import os
import re
import secrets
import threading
import time

import common

USERS_FILE = os.environ.get("SYSMONITOR_DASH_USERS") or os.path.join(common.app_dir(), "dashboard_users.json")
ADMIN_PASSWORD_FILE = os.path.join(common.app_dir(), "dashboard_admin_password.txt")

ROLES = ("admin", "viewer")
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
MIN_PASSWORD_LEN = 8
PBKDF2_ITERATIONS = 240_000
MAX_FAILURES = 5
LOCKOUT_SEC = 60

_lock = threading.Lock()
_failures = {}  # username.lower() -> (кількість невдач, заблоковано до)
_dummy_hash = None


# ---------- паролі ----------
def hash_password(password, iterations=PBKDF2_ITERATIONS):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${dk.hex()}"


def verify_password(password, stored):
    try:
        algo, iterations, salt, expected = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), int(iterations))
    except (ValueError, AttributeError):
        return False
    return hmac.compare_digest(dk.hex(), expected)


def _get_dummy_hash():
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = hash_password(secrets.token_hex(8))
    return _dummy_hash


# ---------- сховище ----------
def load_users():
    data = common.load_json(USERS_FILE, {})
    users = data.get("users") if isinstance(data, dict) else None
    return users if isinstance(users, dict) else {}


def _save_users(users):
    common.save_json(USERS_FILE, {"users": users}, private=True)


def _validate_username(username):
    if not USERNAME_RE.match(username or ""):
        raise ValueError("Логін: 3–32 символи, лише літери латиницею, цифри та _ . -")


def _validate_password(password):
    if len(password or "") < MIN_PASSWORD_LEN:
        raise ValueError(f"Пароль має містити щонайменше {MIN_PASSWORD_LEN} символів")


def _validate_role(role):
    if role not in ROLES:
        raise ValueError("Роль має бути admin або viewer")


def _admin_count(users):
    return sum(1 for u in users.values() if u.get("role") == "admin")


def add_user(username, password, role="viewer"):
    username = (username or "").strip()
    _validate_username(username)
    _validate_password(password)
    _validate_role(role)
    with _lock:
        users = load_users()
        if any(u.lower() == username.lower() for u in users):
            raise ValueError("Користувач із таким логіном уже існує")
        users[username] = {"password": hash_password(password), "role": role}
        _save_users(users)


def set_password(username, password):
    _validate_password(password)
    with _lock:
        users = load_users()
        if username not in users:
            raise ValueError("Користувача не знайдено")
        users[username]["password"] = hash_password(password)
        _save_users(users)


def set_role(username, role):
    _validate_role(role)
    with _lock:
        users = load_users()
        if username not in users:
            raise ValueError("Користувача не знайдено")
        if users[username].get("role") == "admin" and role != "admin" and _admin_count(users) <= 1:
            raise ValueError("Не можна понизити останнього адміністратора")
        users[username]["role"] = role
        _save_users(users)


def delete_user(username):
    with _lock:
        users = load_users()
        if username not in users:
            raise ValueError("Користувача не знайдено")
        if users[username].get("role") == "admin" and _admin_count(users) <= 1:
            raise ValueError("Не можна видалити останнього адміністратора")
        del users[username]
        _save_users(users)


# ---------- вхід ----------
def authenticate(username, password):
    """Повертає (роль, None) при успіху або (None, текст помилки)."""
    name = (username or "").strip()
    key = name.lower()
    now = time.time()
    with _lock:
        _count, locked_until = _failures.get(key, (0, 0.0))
        if locked_until > now:
            return None, f"Забагато невдалих спроб. Спробуйте через {int(locked_until - now) + 1} с."

    users = load_users()
    record = users.get(name)
    # перевіряємо хеш і для неіснуючих користувачів — щоб час відповіді не видавав, чи існує логін
    ok = verify_password(password or "", record["password"] if record else _get_dummy_hash())
    if record and ok:
        with _lock:
            _failures.pop(key, None)
        return record.get("role", "viewer"), None

    with _lock:
        if len(_failures) > 1000:
            _failures.clear()
        count, _until = _failures.get(key, (0, 0.0))
        count += 1
        if count >= MAX_FAILURES:
            _failures[key] = (0, time.time() + LOCKOUT_SEC)
        else:
            _failures[key] = (count, 0.0)
    time.sleep(0.5)
    return None, "Невірний логін або пароль"


# ---------- перший адміністратор ----------
def bootstrap_admin():
    """Створює першого адміністратора, якщо користувачів ще немає. Повертає повідомлення або None."""
    if load_users():
        return None
    if common.interactive_available():
        print("\n" + "=" * 55)
        print("СТВОРЕННЯ ПЕРШОГО АДМІНІСТРАТОРА ДАШБОРДУ")
        print("=" * 55)
        username = common.prompt_with_timeout("Логін", "admin", timeout=120)
        for _ in range(3):
            pw1 = common.prompt_with_timeout(f"Пароль (мін. {MIN_PASSWORD_LEN} символів)", "", timeout=300, secret=True)
            pw2 = common.prompt_with_timeout("Повторіть пароль", "", timeout=300, secret=True)
            if pw1 != pw2:
                print("Паролі не збігаються, спробуйте ще раз.")
                continue
            try:
                add_user(username, pw1, "admin")
                return f"Адміністратора '{username}' створено."
            except ValueError as e:
                print(f"Помилка: {e}")
                username = common.prompt_with_timeout("Логін", "admin", timeout=120)
        print("Не вдалося створити адміністратора. Скористайтесь: python manage_users.py add admin --role admin")
        return None

    password = secrets.token_urlsafe(12)
    add_user("admin", password, "admin")
    try:
        with open(ADMIN_PASSWORD_FILE, "w", encoding="utf-8") as f:
            f.write(f"login: admin\npassword: {password}\n\nЗмініть пароль і ВИДАЛІТЬ цей файл.\n")
    except OSError:
        pass
    return f"Створено адміністратора 'admin'. Початковий пароль збережено у {ADMIN_PASSWORD_FILE}"
