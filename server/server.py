import argparse
from contextlib import contextmanager
from datetime import date, datetime, timezone
from functools import partial
import hashlib
import hmac
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
from threading import Lock, BoundedSemaphore
import time
import unicodedata
from urllib.parse import parse_qs, urlsplit
import sqlserver

ROOT = Path(__file__).resolve().parent
PAGE = ROOT.parent / "app/src/main/assets/index.html"
COOKIE = "mood_session"
LIFETIME = 30 * 24 * 3600
MAX_BODY = 32768
MAX_USAGE_INTERVAL_MS = 15000
BASE_STYLES = {"green", "lilac", "night"}
DARK_VARIANTS = {"oled", "slate"}
AVAILABLE_STYLES = BASE_STYLES | DARK_VARIANTS
QUESTIONS_PER_DAY = 7
MOOD_QUESTIONS = (
    ("Насколько тебе сейчас радостно?", False),
    ("Насколько тебе сейчас грустно?", True),
    ("Насколько тебе сейчас спокойно?", False),
    ("Насколько ты сейчас раздражён?", True),
    ("Насколько тебе сейчас интересно то, чем ты занимаешься?", False),
    ("Насколько тебя сейчас тяготят переживания?", True),
    ("Насколько тебе сейчас приятно то, что происходит вокруг?", False),
    ("Насколько сейчас тебе не хватает сил?", True),
    ("Насколько тебе хочется заняться чем-нибудь приятным?", False),
    ("Насколько ты сейчас чувствуешь напряжение?", True),
    ("Насколько легко тебе сейчас замечать приятные мелочи?", False),
    ("Насколько тебе сейчас одиноко?", True),
    ("Насколько тебя радует мысль о ближайших планах?", False),
    ("Насколько тебе сейчас трудно собраться с мыслями?", True),
    ("Насколько тебе сейчас комфортно там, где ты находишься?", False),
    ("Насколько тебе сейчас тревожно?", True),
    ("Насколько ты сейчас доволен тем, как проходит день?", False),
    ("Насколько тебе сейчас хочется от всего отстраниться?", True),
    ("Насколько тебе сейчас легко улыбнуться?", False),
    ("Насколько сейчас всё кажется тебе утомительным?", True),
)
KDF_SLOTS = BoundedSemaphore(2)
ATTEMPTS = {}
ATTEMPT_LOCK = Lock()
ACTIONS = {
    "open_home", "open_settings", "open_history", "open_profile", "open_support",
    "answer_question", "previous_question",
}


class APIError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def audit(db, user, action):
    db.execute("INSERT INTO activity(user_id,action,created_at) VALUES(?,?,?)",
               (user, action, now()))


def kdf(password, salt):
    with KDF_SLOTS:
        return hashlib.scrypt(password.encode(), salt=salt, n=2**17, r=8, p=1,
                              maxmem=192 * 1024**2, dklen=32)


def password_hash(password):
    salt = secrets.token_bytes(16)
    return f"scrypt:v1:{salt.hex()}:{kdf(password, salt).hex()}"


def matches(password, stored):
    _, _, salt, value = stored.split(":")
    return hmac.compare_digest(kdf(password, bytes.fromhex(salt)), bytes.fromhex(value))


def token_digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def login_parts(value):
    if not isinstance(value, str):
        raise APIError(400, "Введите логин.")
    login = unicodedata.normalize("NFKC", value).strip()
    if not re.fullmatch(r"[\w.-]{1,40}", login):
        raise APIError(400, "Логин: до 40 букв, цифр и знаков . _ -.")
    return login, login.casefold()


def field(data, name, maximum):
    value = data.get(name)
    if not isinstance(value, str) or len(value) > maximum:
        raise APIError(400, "Неверное значение поля.")
    return value


def limit_auth(ip):
    current = time.monotonic()
    with ATTEMPT_LOCK:
        for key in tuple(ATTEMPTS):
            if ATTEMPTS[key][0] <= current:
                del ATTEMPTS[key]
        end, count = ATTEMPTS.get(ip, (current + 60, 0))
        if count >= 12:
            raise APIError(429, "Слишком много попыток. Подождите минуту.")
        ATTEMPTS[ip] = (end, count + 1)


@contextmanager
def connection(path):
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    try:
        with db:
            yield db
    finally:
        db.close()


def rows(db, sql, params=()):
    return [dict(row) for row in db.execute(sql, params)]


def messages(db, user):
    return rows(db, "SELECT id,text,sender,created_at FROM messages WHERE user_id=? ORDER BY id", (user,))


def result(db, user, day=None):
    if day is None:
        row = db.execute(
            sqlserver.statement(
                db, "SELECT date,score,note FROM daily_results WHERE user_id=? ORDER BY date DESC LIMIT 1",
                "SELECT TOP (1) date,score,note FROM daily_results WHERE user_id=? ORDER BY date DESC",
            ),
            (user,),
        ).fetchone()
    else:
        row = db.execute(
            "SELECT date,score,note FROM daily_results WHERE user_id=? AND date=?", (user, day),
        ).fetchone()
    return dict(row) if row else None


def survey_date(value):
    try:
        day = date.fromisoformat(value)
        if day.isoformat() == value:
            return day
    except (TypeError, ValueError):
        pass
    raise APIError(400, "Некорректная дата.")


def questions_for(day):
    start = day.toordinal() * QUESTIONS_PER_DAY % len(MOOD_QUESTIONS)
    return tuple(
        MOOD_QUESTIONS[(start + index) % len(MOOD_QUESTIONS)]
        for index in range(QUESTIONS_PER_DAY)
    )


def add_message(db, user, value, sender):
    if not value.strip():
        raise APIError(400, "Введите сообщение.")
    message_id = sqlserver.insert_identity(
        db, "INSERT INTO messages(user_id,text,sender,created_at) VALUES(?,?,?,?)",
        "INSERT INTO messages(user_id,text,sender,created_at) OUTPUT INSERTED.id VALUES(?,?,?,?)",
        (user, value, sender, now()),
    )
    return dict(db.execute("SELECT id,text,sender,created_at FROM messages WHERE id=?",
                           (message_id,)).fetchone())


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def do_GET(self):
        self.handle_request("GET")

    def do_POST(self):
        self.handle_request("POST")

    def handle_request(self, method):
        try:
            request = urlsplit(self.path)
            path = request.path
            if self.headers.get("Host") not in self.server.hosts:
                raise APIError(403, "Недопустимый адрес сервера.")
            if path == "/" and method == "GET":
                self.respond(200, PAGE.read_bytes(), "text/html; charset=utf-8")
                return
            if not path.startswith("/api/"):
                raise APIError(404, "Страница не найдена.")
            data = self.read_post() if method == "POST" else {}
            if method == "GET" and path == "/api/me":
                data = {key: values[0] for key, values in parse_qs(request.query).items()}
            with self.server.database() as db:
                payload, cookie = self.route(db, method, path, data)
            self.json_response(200, payload, cookie)
        except APIError as error:
            self.json_response(error.status, {"error": error.message})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return
        except Exception:
            import traceback
            traceback.print_exc()
            self.json_response(500, {"error": "Ошибка сервера. Повторите позже."})

    def read_post(self):
        origin = self.headers.get("Origin")
        if (origin and origin not in self.server.origins) or self.headers.get("Sec-Fetch-Site") == "cross-site":
            raise APIError(403, "Запрос с другого сайта отклонён.")
        if self.headers.get_content_type() != "application/json" or self.headers.get("X-Mood-Request") != "1":
            raise APIError(415, "Ожидается JSON-запрос приложения.")
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_BODY:
                raise APIError(413, "Недопустимый размер запроса.")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError
            return data
        except (ValueError, UnicodeError):
            raise APIError(400, "Неверный JSON.")

    def session(self, db):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except CookieError:
            return None, None
        item = cookie.get(COOKIE)
        if not item or not re.fullmatch(r"[\w-]{43}", item.value, re.ASCII):
            return None, None
        digest = token_digest(item.value)
        user = db.execute(
            """SELECT u.id,u.login,
                      CASE WHEN u.style='night' THEN COALESCE(d.style,u.style) ELSE u.style END AS style,
                      u.is_admin,CASE WHEN a.user_id IS NOT NULL THEN 1 ELSE 0 END AS admin_open
               FROM sessions s JOIN users u ON u.id=s.user_id
               LEFT JOIN user_dark_styles d ON d.user_id=u.id
               LEFT JOIN admin_unlocks a ON a.user_id=u.id
               WHERE s.token_hash=? AND s.expires>?""",
            (digest, int(time.time()))).fetchone()
        return user, digest

    def session_cookie(self, token="", age=0):
        secure = "; Secure" if self.server.secure else ""
        return f"{COOKIE}={token}; Max-Age={age}; Path=/; HttpOnly; SameSite=Strict{secure}"

    def authenticate(self, db, path, data):
        limit_auth(self.client_address[0])
        login, key = login_parts(data.get("login"))
        password = field(data, "password", 256)
        try:
            password.encode()
        except UnicodeError:
            raise APIError(400, "Пароль содержит недопустимые символы.")
        if len(password) < 6:
            raise APIError(400, "Пароль должен содержать минимум 6 символов.")
        if path == "/api/register":
            encoded = password_hash(password)
            try:
                user_id = sqlserver.insert_identity(
                    db,
                    "INSERT INTO users(login,login_key,password_hash,created_at) VALUES(?,?,?,?)",
                    "INSERT INTO users(login,login_key,password_hash,created_at) OUTPUT INSERTED.id VALUES(?,?,?,?)",
                    (login, key, encoded, now()))
            except Exception as error:
                if isinstance(error, sqlite3.IntegrityError) or sqlserver.duplicate_login(error):
                    raise APIError(409, "Этот логин уже занят.") from error
                raise
            audit(db, user_id, "register")
        else:
            row = db.execute("SELECT id,password_hash FROM users WHERE login_key=?", (key,)).fetchone()
            valid = matches(password, row["password_hash"] if row else self.server.dummy_hash)
            if not row or not valid:
                if row:
                    audit(db, row["id"], "login_failed")
                    db.commit()
                raise APIError(401, "Неверный логин или пароль.")
            user_id = row["id"]
        _, old_digest = self.session(db)
        if old_digest:
            db.execute("DELETE FROM sessions WHERE token_hash=?", (old_digest,))
        token = secrets.token_urlsafe(32)
        db.execute("DELETE FROM sessions WHERE expires<=?", (int(time.time()),))
        db.execute("INSERT INTO sessions(token_hash,user_id,expires) VALUES(?,?,?)",
                   (token_digest(token), user_id, int(time.time()) + LIFETIME))
        db.execute("UPDATE users SET last_login=? WHERE id=?", (now(), user_id))
        audit(db, user_id, "login")
        return {"ok": True}, self.session_cookie(token, LIFETIME)

    def route(self, db, method, path, data):
        if method == "POST" and path in ("/api/login", "/api/register"):
            return self.authenticate(db, path, data)
        user, digest = self.session(db)
        if method == "GET" and path == "/api/me" and user is None:
            return {"user": None}, None
        if user is None:
            raise APIError(401, "Войдите в аккаунт.")
        uid = user["id"]
        can_admin = bool(user["is_admin"] and user["admin_open"])
        if method == "GET" and path == "/api/me":
            style = user["style"] if user["style"] in AVAILABLE_STYLES else "night"
            requested_day = data.get("date")
            day = survey_date(requested_day) if requested_day is not None else date.today()
            history = rows(db, "SELECT date,score,note FROM daily_results WHERE user_id=? ORDER BY date DESC", (uid,))
            today_key = day.isoformat()
            today = next((entry for entry in history if entry["date"] == today_key), None)
            return {"user": {"id": uid, "login": user["login"], "style": style,
                             "admin": can_admin},
                    "result": today if requested_day is not None else (history[0] if history else None),
                    "history": history,
                    "questions": [] if today else [text for text, _ in questions_for(day)]}, None
        if method == "POST" and path == "/api/logout":
            db.execute("DELETE FROM sessions WHERE token_hash=?", (digest,))
            audit(db, uid, "logout")
            return {"ok": True}, self.session_cookie()
        if method == "POST" and path == "/api/activity":
            action = field(data, "action", 40)
            if action not in ACTIONS:
                raise APIError(400, "Неизвестное действие.")
            audit(db, uid, action)
            return {"ok": True}, None
        if method == "POST" and path == "/api/usage":
            elapsed = data.get("elapsed_ms")
            if type(elapsed) is not int or not 0 <= elapsed <= MAX_USAGE_INTERVAL_MS:
                raise APIError(400, "Некорректный интервал активности.")
            current = time.time_ns() // 1_000_000
            db.execute(sqlserver.statement(
                db,
                """INSERT INTO usage_time(user_id,total_ms,last_seen_ms) VALUES (?,0,?)
                   ON CONFLICT(user_id) DO UPDATE SET
                       total_ms=total_ms+min(?,max(0,excluded.last_seen_ms-last_seen_ms)),
                       last_seen_ms=max(last_seen_ms,excluded.last_seen_ms)""",
                """DECLARE @user bigint = ?, @now bigint = ?, @elapsed bigint = ?;
                   UPDATE usage_time WITH (UPDLOCK,HOLDLOCK)
                   SET total_ms=total_ms+CASE
                           WHEN @now<=last_seen_ms THEN 0
                           WHEN @now-last_seen_ms<@elapsed THEN @now-last_seen_ms
                           ELSE @elapsed END,
                       last_seen_ms=CASE WHEN @now>last_seen_ms THEN @now ELSE last_seen_ms END
                   WHERE user_id=@user;
                   IF @@ROWCOUNT=0 INSERT INTO usage_time(user_id,total_ms,last_seen_ms) VALUES (@user,0,@now);""",
                ),
                (uid, current, elapsed),
            )
            return {"ok": True}, None
        if method == "POST" and path == "/api/score":
            values, day = data.get("answers"), field(data, "date", 10)
            if not isinstance(values, list) or len(values) != QUESTIONS_PER_DAY or any(
                type(value) is not int or not 0 <= value <= 4 for value in values
            ):
                raise APIError(400, "Нужно семь ответов от 0 до 4.")
            questions = questions_for(survey_date(day))
            total = sum(4 - value if reverse else value for value, (_, reverse) in zip(values, questions))
            score = (84 + 18 * total) // 56
            cur = db.execute(sqlserver.statement(
                db,
                "INSERT INTO daily_results(user_id,date,score) VALUES(?,?,?) ON CONFLICT(user_id,date) DO NOTHING",
                """INSERT INTO daily_results(user_id,date,score)
                   SELECT v.user_id,v.date,v.score FROM (VALUES (?,?,?)) v(user_id,date,score)
                   WHERE NOT EXISTS (SELECT 1 FROM daily_results WITH (UPDLOCK,HOLDLOCK)
                                     WHERE user_id=v.user_id AND date=v.date)""",
                ),
                (uid, day, score),
            )
            if cur.rowcount:
                audit(db, uid, "complete_survey")
            return {"result": result(db, uid, day)}, None
        if method == "POST" and path == "/api/note":
            note = field(data, "note", 500).strip()
            if "date" in data:
                day = survey_date(field(data, "date", 10)).isoformat()
            else:
                latest = result(db, uid)
                day = latest["date"] if latest else None
            cur = db.execute("UPDATE daily_results SET note=? WHERE user_id=? AND date=?", (note, uid, day))
            if not cur.rowcount:
                raise APIError(409, "Сначала пройдите опрос.")
            audit(db, uid, "save_note" if note else "clear_note")
            return {"result": result(db, uid, day)}, None
        if method == "POST" and path == "/api/style":
            style = field(data, "style", 10)
            if style not in AVAILABLE_STYLES:
                raise APIError(400, "Неизвестный стиль.")
            if style in DARK_VARIANTS:
                # Keep the existing users.style constraint compatible with old databases.
                db.execute("UPDATE users SET style='night' WHERE id=?", (uid,))
                updated = db.execute("UPDATE user_dark_styles SET style=? WHERE user_id=?", (style, uid))
                if not updated.rowcount:
                    db.execute("INSERT INTO user_dark_styles(user_id,style) VALUES (?,?)", (uid, style))
            else:
                db.execute("UPDATE users SET style=? WHERE id=?", (style, uid))
                db.execute("DELETE FROM user_dark_styles WHERE user_id=?", (uid,))
            audit(db, uid, "change_style")
            return {"style": style}, None
        if method == "GET" and path == "/api/messages":
            return {"messages": messages(db, uid)}, None
        if method == "POST" and path == "/api/messages":
            value = field(data, "text", 4000)
            if value == "5051":
                if not user["is_admin"]:
                    audit(db, uid, "admin_denied")
                    db.commit()
                    raise APIError(403, "У аккаунта нет прав администратора.")
                unlocked = db.execute(sqlserver.statement(
                    db, "INSERT INTO admin_unlocks(user_id) VALUES (?) ON CONFLICT DO NOTHING",
                    """INSERT INTO admin_unlocks(user_id)
                       SELECT u.id FROM users u WHERE u.id=? AND u.is_admin=1
                         AND NOT EXISTS (SELECT 1 FROM admin_unlocks WITH (UPDLOCK,HOLDLOCK) WHERE user_id=u.id)""",
                    ), (uid,),
                )
                if unlocked.rowcount:
                    audit(db, uid, "admin_open")
                return {"admin": True}, None
            item = add_message(db, uid, value, "user")
            audit(db, uid, "send_message")
            return {"message": item}, None
        if path.startswith("/api/admin/"):
            if not can_admin:
                raise APIError(403, "Доступ запрещён.")
            if method == "GET" and path == "/api/admin/users":
                audit(db, uid, "admin_view_users")
                return {"users": rows(db, "SELECT id,login,created_at FROM users ORDER BY id")}, None
            target = re.fullmatch(r"/api/admin/users/([0-9]{1,18})", path)
            if method == "GET" and target:
                target_id = int(target[1])
                profile = db.execute(
                    "SELECT id,login,created_at,last_login FROM users WHERE id=?",
                    (target_id,)).fetchone()
                if profile is None:
                    raise APIError(404, "Пользователь не найден.")
                audit(db, uid, "admin_view_user")
                usage = db.execute("SELECT total_ms FROM usage_time WHERE user_id=?", (target_id,)).fetchone()
                return {"user": dict(profile), "messages": messages(db, target_id),
                        "result": result(db, target_id),
                        "usage_seconds": usage["total_ms"] // 1000 if usage else None}, None
        raise APIError(404, "Запрос не найден.")

    def json_response(self, status, payload, cookie=None):
        self.respond(status, json.dumps(payload, ensure_ascii=True).encode(),
                     "application/json; charset=utf-8", cookie)

    def respond(self, status, body, content_type, cookie=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                         "connect-src 'self'; img-src 'self' data:; form-action 'self'; frame-ancestors 'none'")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(body)


def migrate_daily_results(db):
    migration = db.execute(
        "INSERT INTO applied_migrations(name) VALUES ('daily_results') ON CONFLICT DO NOTHING RETURNING name",
    ).fetchone()
    if migration is not None:
        db.execute(
            """INSERT INTO daily_results(user_id,date,score,note)
               SELECT user_id,date,score,note FROM results WHERE 1
               ON CONFLICT(user_id,date) DO NOTHING"""
        )


def migrate_admin_unlocks(db):
    migration = db.execute(
        "INSERT INTO applied_migrations(name) VALUES ('admin_unlocks') ON CONFLICT DO NOTHING RETURNING name",
    ).fetchone()
    if migration is not None:
        db.execute(
            """INSERT INTO admin_unlocks(user_id)
               SELECT u.id FROM users u WHERE u.is_admin=1 AND (
                   SELECT action FROM activity
                   WHERE user_id=u.id AND action IN ('admin_open','admin_granted','admin_revoked')
                   ORDER BY id DESC LIMIT 1
               )='admin_open'
               ON CONFLICT DO NOTHING"""
        )


def grant_existing_klight(db):
    migration = db.execute(
        "INSERT INTO applied_migrations(name) VALUES (?) ON CONFLICT DO NOTHING RETURNING name",
        ("grant_existing_klight_admin",),
    ).fetchone()
    if migration is None:
        return
    user = db.execute(
        """UPDATE users SET is_admin=1
           WHERE login_key=? AND is_admin=0 AND NOT EXISTS (
               SELECT 1 FROM activity WHERE user_id=users.id AND action='admin_revoked'
           )
           RETURNING id""",
        ("klight",),
    ).fetchone()
    if user is not None:
        audit(db, user["id"], "admin_granted")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, help="Путь к SQLite, даже если настроен SQL Server.")
    parser.add_argument("--port", type=int, default=8080)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--grant-admin", metavar="LOGIN")
    action.add_argument("--revoke-admin", metavar="LOGIN")
    parser.add_argument("--https-origin", help="Публичный HTTPS-адрес за обратным прокси")
    args = parser.parse_args()
    sqlserver_dsn = os.environ.get("BOTKIO_SQLSERVER") if args.db is None else None
    if sqlserver_dsn:
        database = partial(sqlserver.connection, sqlserver_dsn)
    else:
        db_path = args.db or ROOT / "mood.sqlite3"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        database = partial(connection, db_path)
    with database() as db:
        if sqlserver_dsn:
            db.execute("SELECT TOP (1) name FROM dbo.applied_migrations").fetchone()
        else:
            db.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
            migrate_daily_results(db)
            migrate_admin_unlocks(db)
        if args.grant_admin is not None or args.revoke_admin is not None:
            value = args.grant_admin if args.grant_admin is not None else args.revoke_admin
            try:
                _, key = login_parts(value)
            except APIError as error:
                parser.error(error.message)
            admin = int(args.grant_admin is not None)
            row = db.execute(sqlserver.statement(
                db, "UPDATE users SET is_admin=? WHERE login_key=? RETURNING id",
                "UPDATE users SET is_admin=? OUTPUT INSERTED.id WHERE login_key=?",
                ), (admin, key)).fetchone()
            if row is None:
                parser.error("Сначала зарегистрируйте этот логин.")
            db.execute("UPDATE sessions SET admin_open=0 WHERE user_id=?", (row["id"],))
            db.execute("DELETE FROM admin_unlocks WHERE user_id=?", (row["id"],))
            audit(db, row["id"], "admin_granted" if admin else "admin_revoked")
            print("Роль обновлена.")
            return
        if not sqlserver_dsn:
            grant_existing_klight(db)
    origins = {f"http://{host}:{args.port}" for host in ("127.0.0.1", "localhost", "10.0.2.2")}
    if args.https_origin:
        origin = urlsplit(args.https_origin)
        if origin.scheme != "https" or not origin.netloc or origin.username or origin.path not in ("", "/") or origin.query or origin.fragment:
            parser.error("--https-origin должен содержать только HTTPS-адрес")
        origins.add(f"https://{origin.netloc}")
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.database = database
        server.origins = origins
        server.hosts = {urlsplit(origin).netloc for origin in origins}
        server.secure = bool(args.https_origin)
        server.dummy_hash = password_hash(secrets.token_urlsafe(24))
        print(f"http://127.0.0.1:{args.port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
