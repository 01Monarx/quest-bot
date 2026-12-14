import asyncio, math, os, sqlite3
import emoji
from datetime import datetime, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramRetryAfter
from aiogram.filters import Command, CommandStart
from aiogram.types import (CallbackQuery, InlineKeyboardButton as Btn,
                           InlineKeyboardMarkup as Kb, Message, WebAppInfo)

TOKEN = os.environ["BOT_TOKEN"]
ADMIN = int(os.environ["ADMIN_ID"])
WEBAPP = os.environ.get("WEBAPP_URL", "")
TZ = ZoneInfo("Asia/Tashkent")
DAILY_XP, BONUS_XP, BOSS_XP, PENALTY = 30, 10, 300, 50
QUESTS = {"push": "Otjimaniya", "press": "Press", "squat": "O'tirib turish"}
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
AVATAR_DIR = os.path.join(os.path.dirname(os.path.abspath(os.environ.get("DB_PATH", "quest.db"))), "avatars")
os.makedirs(AVATAR_DIR, exist_ok=True)

db = sqlite3.connect(os.environ.get("DB_PATH", "quest.db"), check_same_thread=False)
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT, level INT DEFAULT 1,
  xp INT DEFAULT 0, streak INT DEFAULT 0, joined TEXT, penalized TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS done(uid INT, day TEXT, quest TEXT, PRIMARY KEY(uid, day, quest));
CREATE TABLE IF NOT EXISTS pend(uid INTEGER PRIMARY KEY, quest TEXT, stage TEXT, ts INT, day TEXT);
CREATE TABLE IF NOT EXISTS boss(uid INT, week TEXT, status TEXT, PRIMARY KEY(uid, week));
CREATE TABLE IF NOT EXISTS ltest(uid INTEGER PRIMARY KEY, target INT, status TEXT, day TEXT);
CREATE TABLE IF NOT EXISTS trophy(uid INT, week TEXT, PRIMARY KEY(uid, week));
CREATE TABLE IF NOT EXISTS bc(admin INTEGER PRIMARY KEY, state TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS rej(admin INTEGER PRIMARY KEY, kind TEXT, uid INT, key TEXT);
""")
bot, dp = Bot(TOKEN), Dispatcher()


def now(): return datetime.now(TZ)
def today(): return now().strftime("%Y-%m-%d")
def week():
    y, w, _ = now().isocalendar()
    return f"{y}-W{w}"
def need(lv): return 100 + 10 * lv
def amount(q, lv): return min(100, 20 + 2 * (lv - 1))
def label(q, lv): return f"{amount(q, lv)} ta"
def min_sec(q, lv): return int(amount(q, lv) * 1.5)  # eng kam vaqt
def rank(lv):
    for lim, r in ((10, "E"), (20, "D"), (30, "C"), (40, "B"), (50, "A")):
        if lv <= lim: return r
    return "S"
def user(uid): return db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
for col in ("total_xp INT DEFAULT 0", "last_active TEXT DEFAULT ''"):
    try:
        db.execute("ALTER TABLE users ADD COLUMN " + col)
    except sqlite3.OperationalError:
        pass  # ustun allaqachon bor
for _u in db.execute("SELECT id, level, xp FROM users WHERE total_xp=0").fetchall():
    _t = sum(need(l) for l in range(1, _u["level"])) + _u["xp"]  # taxminiy boshlang'ich qiymat
    db.execute("UPDATE users SET total_xp=? WHERE id=?", (_t, _u["id"]))
db.commit()

db.execute("INSERT OR IGNORE INTO trophy SELECT uid, week FROM boss WHERE status='ok'")
db.commit()

NICK_HELP = ("Player nikini yoz (2-20 belgi).\nRuxsat: harf, raqam, _ | ^ ~ $ va emoji.\n"
             "Bo'sh joy va boshqa belgilar mumkin emas.")


def avatar_path(uid): return os.path.join(AVATAR_DIR, f"{int(uid)}.jpg")
def trophies(uid): return db.execute("SELECT COUNT(*) FROM trophy WHERE uid=?", (uid,)).fetchone()[0]
def avatar_url(uid):
    f = avatar_path(uid)
    if PUBLIC_URL and os.path.exists(f):
        return f"{PUBLIC_URL}/a/{int(uid)}.jpg?v={int(os.path.getmtime(f))}"
    return ""


MAX_TEST = 60
RANK_STARTS = {11, 21, 31, 41, 51}


def test_text(n):
    k = 2 if n in RANK_STARTS else 1
    return (f"Otjimaniya: {amount('push', n) * k} ta\nPress: {amount('press', n) * k} ta\n"
            f"O'tirib turish: {amount('squat', n) * k} ta")


def test_blocked(uid):
    row = db.execute("SELECT * FROM ltest WHERE uid=?", (uid,)).fetchone()
    if row and row["status"] == "wait":
        return "Videong tekshirilmoqda."
    if row and row["status"] == "no" and row["day"] == today():
        return "Test bugun rad etilgan. Ertaga qayta urinib ko'r."
    return None


def valid_nick(s):
    if not 2 <= len(emoji.replace_emoji(s, "x")) <= 20:
        return False
    return all(c.isalnum() or c in "_|^~$" for c in emoji.replace_emoji(s, ""))


def done_today(uid):
    return {r["quest"] for r in db.execute("SELECT quest FROM done WHERE uid=? AND day=?", (uid, today()))
            if r["quest"] in QUESTS}


def add_xp(uid, n):
    u = user(uid)
    lv, xp = u["level"], u["xp"] + n
    while xp >= need(lv):
        xp -= need(lv)
        lv += 1
    db.execute("UPDATE users SET level=?, xp=?, total_xp=total_xp+? WHERE id=?", (lv, xp, n, uid))
    db.commit()
    return lv


def app_url(u):
    lv = u["level"]
    p = dict(n=u["name"], l=lv, r=rank(lv), x=u["xp"], need=need(lv), s=u["streak"],
             pu=label("push", lv), pr=label("press", lv), sq=label("squat", lv),
             d=",".join(sorted(done_today(u["id"]))), b=6 - now().weekday(),
             tr=trophies(u["id"]), av=avatar_url(u["id"]))
    return WEBAPP + "?" + urlencode(p)


def menu(u):
    rows = [[Btn(text="Bugungi kvest", callback_data="q")],
            [Btn(text="Profil", callback_data="p"), Btn(text="Reyting", callback_data="top")],
            [Btn(text="Haftalik boss", callback_data="boss")],
            [Btn(text="Level testi", callback_data="lt"), Btn(text="Avatar", callback_data="av")]]
    if WEBAPP:
        rows.append([Btn(text="Mini App ochish", web_app=WebAppInfo(url=app_url(u)))])
    return Kb(inline_keyboard=rows)


def profile_text(u):
    lv = u["level"]
    return (f"Player: {u['name']}\nLevel {lv} | Rank {rank(lv)}\n"
            f"XP: {u['xp']} / {need(lv)}\nStreak: {u['streak']} kun")


@dp.update.outer_middleware()
async def track_active(handler, event, data):
    u = data.get("event_from_user")
    if u:
        db.execute("UPDATE users SET last_active=? WHERE id=?", (now().strftime("%Y-%m-%d %H:%M"), u.id))
        db.commit()
    return await handler(event, data)


async def ask_nick(m: Message):
    db.execute("REPLACE INTO pend VALUES(?,?,?,?,?)", (m.from_user.id, "nick", "ask", 0, today()))
    db.commit()
    await m.answer(NICK_HELP)


@dp.message(CommandStart())
async def start(m: Message):
    uid = m.from_user.id
    if not user(uid):
        db.execute("INSERT INTO users(id, name, joined, last_active) VALUES(?,?,?,?)",
                   (uid, m.from_user.first_name, today(), now().strftime("%Y-%m-%d %H:%M")))
        db.commit()
        await m.answer("Xush kelibsan! Tizimga kirish uchun nik tanla.")
        return await ask_nick(m)
    u = user(uid)
    await m.answer("Xush kelibsan, Player. Tizim bugungi kvestingni tayyorladi.\n\n" + profile_text(u),
                   reply_markup=menu(u))


@dp.message(Command("nick"))
async def nick_cmd(m: Message):
    if not user(m.from_user.id):
        return await m.answer("Avval /start bos.")
    await ask_nick(m)


@dp.message(Command("users"))
async def users_cmd(m: Message):
    if m.from_user.id != ADMIN:
        return
    rows = db.execute("SELECT * FROM users ORDER BY level DESC, xp DESC").fetchall()
    if not rows:
        return await m.answer("Foydalanuvchi yo'q.")
    chunks, cur = [], ""
    for i, u in enumerate(rows, 1):
        n = len(done_today(u["id"]))
        block = (f"{i}. {u['name']}\n"
                 f"   Level {u['level']} | Rank {rank(u['level'])} | XP {u['xp']}/{need(u['level'])} | Jami XP {u['total_xp']}\n"
                 f"   Streak {u['streak']} | Boshlagan: {u['joined']} | Oxirgi faollik: {u['last_active'] or '-'}\n"
                 f"   Bugun: {n}/3 | ID {u['id']}\n\n")
        if len(cur) + len(block) > 3500:
            chunks.append(cur)
            cur = ""
        cur += block
    chunks.append(cur)
    for c in chunks:
        await m.answer(c)


async def ask_avatar(uid, answer):
    db.execute("REPLACE INTO pend VALUES(?,?,?,?,?)", (uid, "avatar", "photo", 0, today()))
    db.commit()
    await answer("Avatar uchun rasm yubor (oddiy rasm sifatida, fayl emas).")


@dp.message(Command("avatar"))
async def avatar_cmd(m: Message):
    if not user(m.from_user.id):
        return await m.answer("Avval /start bos.")
    await ask_avatar(m.from_user.id, m.answer)


@dp.callback_query(F.data == "av")
async def avatar_btn(c: CallbackQuery):
    await ask_avatar(c.from_user.id, c.message.answer)
    await c.answer()


@dp.message(Command("delavatar"))
async def delavatar(m: Message):
    if m.from_user.id != ADMIN:
        return
    parts = (m.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        return await m.answer("Ishlatish: /delavatar ID")
    f = avatar_path(parts[1])
    if os.path.exists(f):
        os.remove(f)
        return await m.answer("Avatar o'chirildi.")
    await m.answer("Bu o'yinchida avatar yo'q.")


TASKS = set()


@dp.message(Command("xabar"))
async def xabar_cmd(m: Message):
    if m.from_user.id != ADMIN:
        return
    if db.execute("SELECT 1 FROM rej WHERE admin=?", (ADMIN,)).fetchone():
        return await m.answer("Avval rad etish sababini yozib yubor.")
    db.execute("REPLACE INTO bc VALUES(?,?,?)", (ADMIN, "ask", ""))
    db.commit()
    await m.answer("Hamma o'yinchilarga yuboriladigan xabar matnini yoz.")


async def run_broadcast(text):
    ids = [r["id"] for r in db.execute("SELECT id FROM users").fetchall()]
    ok = bad = 0
    for uid in ids:
        for _ in range(2):
            try:
                await bot.send_message(uid, text)
                ok += 1
                break
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
            except Exception:
                bad += 1
                break
        else:
            bad += 1
        await asyncio.sleep(0.06)
    await bot.send_message(ADMIN, f"Xabar yuborildi: {ok} ta yetdi, {bad} ta yetmadi.")


@dp.callback_query(F.data.in_({"bc:go", "bc:no"}))
async def bc_btn(c: CallbackQuery):
    if c.from_user.id != ADMIN:
        return await c.answer()
    row = db.execute("SELECT * FROM bc WHERE admin=?", (ADMIN,)).fetchone()
    if not row or row["state"] != "ready":
        return await c.answer("Xabar topilmadi.", show_alert=True)
    db.execute("DELETE FROM bc WHERE admin=?", (ADMIN,))
    db.commit()
    await c.message.edit_reply_markup(reply_markup=None)
    if c.data == "bc:no":
        await c.message.answer("Bekor qilindi.")
        return await c.answer()
    task = asyncio.create_task(run_broadcast(row["text"]))
    TASKS.add(task)
    task.add_done_callback(TASKS.discard)
    await c.message.answer("Yuborilmoqda... Tugagach hisobot keladi.")
    await c.answer()


RANK_START = {"E": 1, "D": 11, "C": 21, "B": 31, "A": 41, "S": 51}
MAX_LEVEL = 999
SET_HELP = "Nik bo'sh joyli bo'lsa, o'rniga ID yoz (ID'ni /users dan ol)."


def find_user(who):
    u = db.execute("SELECT * FROM users WHERE name=?", (who,)).fetchone()
    if not u and who.isdigit():
        u = user(int(who))
    return u


async def admin_set_level(m: Message, u, lv):
    db.execute("UPDATE users SET level=?, xp=0 WHERE id=?", (lv, u["id"]))
    db.commit()
    try:
        await bot.send_message(u["id"], f"Admin levelingni {lv} ga o'zgartirdi (Rank {rank(lv)}).")
    except Exception:
        pass
    await m.answer(f"{u['name']}: Level {lv}, Rank {rank(lv)}.")


@dp.message(Command("setlevel"))
async def setlevel(m: Message):
    if m.from_user.id != ADMIN:
        return
    parts = (m.text or "").split()
    if len(parts) != 3 or not parts[2].isdigit():
        return await m.answer("Ishlatish: /setlevel nik_yoki_ID level\nMasalan: /setlevel Sardor 25\n" + SET_HELP)
    u = find_user(parts[1])
    if not u:
        return await m.answer("Bunday o'yinchi topilmadi.")
    lv = int(parts[2])
    if not 1 <= lv <= MAX_LEVEL:
        return await m.answer(f"Level 1 dan {MAX_LEVEL} gacha bo'lishi kerak.")
    await admin_set_level(m, u, lv)


@dp.message(Command("setrank"))
async def setrank(m: Message):
    if m.from_user.id != ADMIN:
        return
    parts = (m.text or "").split()
    if len(parts) != 3 or parts[2].upper() not in RANK_START:
        return await m.answer("Ishlatish: /setrank nik_yoki_ID rank (E, D, C, B, A yoki S)\n"
                              "Masalan: /setrank Sardor D\n" + SET_HELP)
    u = find_user(parts[1])
    if not u:
        return await m.answer("Bunday o'yinchi topilmadi.")
    await admin_set_level(m, u, RANK_START[parts[2].upper()])


@dp.message(F.text)
async def nick_text(m: Message):
    uid = m.from_user.id
    if uid == ADMIN:
        r = db.execute("SELECT * FROM rej WHERE admin=?", (uid,)).fetchone()
        if r:
            db.execute("DELETE FROM rej WHERE admin=?", (uid,))
            db.commit()
            if await send_reject(r, m.text.strip()):
                return await m.answer("Rad etish xabari o'yinchiga yuborildi.")
            return await m.answer("O'yinchiga xabar yuborib bo'lmadi (botni bloklagan bo'lishi mumkin).")
        b = db.execute("SELECT * FROM bc WHERE admin=?", (uid,)).fetchone()
        if b and b["state"] == "ask":
            text = m.text.strip()
            if len(text) > 4000:
                return await m.answer("Matn juda uzun (4000 belgigacha bo'lsin). Qisqaroq yoz.")
            db.execute("REPLACE INTO bc VALUES(?,?,?)", (uid, "ready", text))
            db.commit()
            return await m.answer("Ko'rib chiq, shu matn hamma o'yinchilarga yuboriladi:\n\n" + text,
                                  reply_markup=Kb(inline_keyboard=[[
                                      Btn(text="Yuborish", callback_data="bc:go"),
                                      Btn(text="Bekor qilish", callback_data="bc:no")]]))
    p = db.execute("SELECT quest FROM pend WHERE uid=?", (uid,)).fetchone()
    if not p or p["quest"] != "nick":
        return await m.answer("Menyuni ochish uchun /start yoz.")
    nick = m.text.strip()
    if not valid_nick(nick):
        return await m.answer("Bu nik mos emas.\n" + NICK_HELP)
    if db.execute("SELECT 1 FROM users WHERE name=? AND id!=?", (nick, uid)).fetchone():
        return await m.answer("Bu nik band, boshqasini yoz.")
    db.execute("UPDATE users SET name=? WHERE id=?", (nick, uid))
    db.execute("DELETE FROM pend WHERE uid=?", (uid,))
    db.commit()
    await m.answer(f"Nik saqlandi: {nick}", reply_markup=menu(user(uid)))


@dp.callback_query(F.data == "menu")
async def to_menu(c: CallbackQuery):
    u = user(c.from_user.id)
    await c.message.answer(profile_text(u), reply_markup=menu(u))
    await c.answer()


@dp.callback_query(F.data == "p")
async def prof(c: CallbackQuery):
    u = user(c.from_user.id)
    await c.message.answer(profile_text(u), reply_markup=menu(u))
    await c.answer()


@dp.callback_query(F.data == "top")
async def top(c: CallbackQuery):
    rows = db.execute("SELECT name, level FROM users ORDER BY level DESC, xp DESC LIMIT 10").fetchall()
    text = "Reyting:\n" + "\n".join(f"{i}. {r['name']} | Level {r['level']} ({rank(r['level'])})"
                                    for i, r in enumerate(rows, 1))
    await c.message.answer(text)
    await c.answer()


@dp.callback_query(F.data == "q")
async def quests(c: CallbackQuery):
    u = user(c.from_user.id)
    lv, d = u["level"], done_today(u["id"])
    lines = [f"Kunlik kvest (Level {lv})"] + [
        f"{'✅' if k in d else '⬜'} {v}: {label(k, lv)}" for k, v in QUESTS.items()]
    rows = [[Btn(text=f"{v} boshlash", callback_data=f"go:{k}")] for k, v in QUESTS.items() if k not in d]
    rows.append([Btn(text="Orqaga", callback_data="menu")])
    await c.message.answer("\n".join(lines), reply_markup=Kb(inline_keyboard=rows))
    await c.answer()


@dp.callback_query(F.data.startswith("go:"))
async def go(c: CallbackQuery):
    k, uid = c.data[3:], c.from_user.id
    if k not in QUESTS:
        return await c.answer("Bu tugma eskirgan, /start bos.", show_alert=True)
    if k in done_today(uid):
        return await c.answer("Bu kvest bajarilgan", show_alert=True)
    u = user(uid)
    db.execute("REPLACE INTO pend VALUES(?,?,?,?,?)", (uid, k, "start", 0, today()))
    db.commit()
    await c.message.answer(f"{QUESTS[k]}: {label(k, u['level'])}\n\nBoshlashdan oldin soat rasmini yubor "
                           "(vaqt aniq ko'rinsin). Rasm hozir kamerada olingan bo'lsin.")
    await c.answer()


@dp.message(F.photo)
async def photo(m: Message):
    uid = m.from_user.id
    p = db.execute("SELECT * FROM pend WHERE uid=?", (uid,)).fetchone()
    if p and p["quest"] == "avatar":
        if m.forward_origin:
            return await m.answer("Forward qilingan rasm qabul qilinmaydi.")
        await bot.download(m.photo[-1], destination=avatar_path(uid))
        db.execute("DELETE FROM pend WHERE uid=?", (uid,))
        db.commit()
        u = user(uid)
        await bot.send_photo(ADMIN, m.photo[-1].file_id, caption=f"Yangi avatar: {u['name']} ({uid})")
        return await m.answer("Avatar saqlandi. Mini App'ni qaytadan och.", reply_markup=menu(u))
    if not p or p["quest"] in ("boss", "nick", "ltest") or p["day"] != today():
        return await m.answer("Avval menyudan kvestni tanla.")
    if m.forward_origin:
        return await m.answer("Forward qilingan rasm qabul qilinmaydi.")
    u, k, ts = user(uid), p["quest"], int(m.date.timestamp())
    if k not in QUESTS:
        db.execute("DELETE FROM pend WHERE uid=?", (uid,))
        db.commit()
        return await m.answer("Kvest o'zgargan. Menyudan qaytadan tanla.")
    await bot.send_photo(ADMIN, m.photo[-1].file_id,
                         caption=f"{u['name']} ({uid}) | {QUESTS[k]} | {p['stage']}")
    if p["stage"] == "start":
        db.execute("UPDATE pend SET stage='end', ts=? WHERE uid=?", (ts, uid))
        db.commit()
        return await m.answer("Qabul qilindi. Kvestni bajar, tugagach soat rasmini yubor.")
    min_s = min_sec(k, u["level"])
    db.execute("DELETE FROM pend WHERE uid=?", (uid,))
    if ts - p["ts"] < min_s:
        db.commit()
        return await m.answer(f"Juda tez: kamida {min_s // 60} daq {min_s % 60} soniya kerak. "
                              "Kvestni qaytadan boshla.")
    db.execute("INSERT OR IGNORE INTO done VALUES(?,?,?)", (uid, today(), k))
    gain, all_done = DAILY_XP, len(done_today(uid)) == 3
    if all_done:
        gain += BONUS_XP
        db.execute("UPDATE users SET streak=streak+1 WHERE id=?", (uid,))
    db.commit()
    lv = add_xp(uid, gain)
    text = f"Kvest bajarildi! +{gain} XP"
    if lv > u["level"]:
        text += f"\nLEVEL UP! Endi level {lv}, rank {rank(lv)}"
    if all_done:
        text += "\nBugungi barcha kvestlar bajarildi."
    await m.answer(text, reply_markup=menu(user(uid)))


@dp.callback_query(F.data == "boss")
async def boss(c: CallbackQuery):
    uid, w = c.from_user.id, week()
    u = user(uid)
    lv = u["level"]
    row = db.execute("SELECT status FROM boss WHERE uid=? AND week=?", (uid, w)).fetchone()
    if row and row["status"] == "wait":
        await c.message.answer("Videong tekshirilmoqda.")
    elif row and row["status"] == "ok":
        await c.message.answer("Bu haftaning boss'i yengilgan!")
    else:
        db.execute("REPLACE INTO pend VALUES(?,?,?,?,?)", (uid, "boss", "video", 0, today()))
        db.commit()
        await c.message.answer(
            f"HAFTALIK BOSS\nOtjimaniya: {amount('push', lv) * 2} ta\nPress: {amount('press', lv) * 2} ta\n"
            f"O'tirib turish: {amount('squat', lv) * 2} ta\n\nHamma mashqlar 30 daqiqa ichida bajarilishi kerak.\n"
            f"Hammasini bitta videoda yubor. "
            f"Muddat: yakshanbagacha ({6 - now().weekday()} kun qoldi).")
    await c.answer()


@dp.message(F.video | F.video_note)
async def boss_video(m: Message):
    uid, w = m.from_user.id, week()
    p = db.execute("SELECT * FROM pend WHERE uid=?", (uid,)).fetchone()
    if not p or p["quest"] not in ("boss", "ltest"):
        return await m.answer("Avval menyudan Haftalik boss'ni yoki Level testini tanla.")
    if m.forward_origin:
        return await m.answer("Forward qilingan video qabul qilinmaydi.")
    u = user(uid)
    if p["quest"] == "ltest":
        target = p["ts"]
        if target <= u["level"]:
            db.execute("DELETE FROM pend WHERE uid=?", (uid,))
            db.commit()
            return await m.answer("Bu level senga mos emas. Menyudan qaytadan tanla.")
        db.execute("REPLACE INTO ltest VALUES(?,?,?,?)", (uid, target, "wait", today()))
        db.execute("DELETE FROM pend WHERE uid=?", (uid,))
        db.commit()
        await bot.send_message(ADMIN, f"Level testi: {u['name']} ({uid})\n"
                                      f"Hozir: Level {u['level']}, Rank {rank(u['level'])}\n"
                                      f"So'ralgan: Level {target}, Rank {rank(target)}")
        await m.copy_to(ADMIN, reply_markup=Kb(inline_keyboard=[[
            Btn(text="Tasdiqlash", callback_data=f"lr:ok:{uid}:{target}"),
            Btn(text="Rad etish", callback_data=f"lr:no:{uid}:{target}")]]))
        return await m.answer("Video qabul qilindi. Admin tekshiradi.")
    db.execute("REPLACE INTO boss VALUES(?,?,?)", (uid, w, "wait"))
    db.execute("DELETE FROM pend WHERE uid=?", (uid,))
    db.commit()
    await bot.send_message(ADMIN, f"Boss: {u['name']} ({uid}) | Hozir: Level {u['level']}, Rank {rank(u['level'])}")
    await m.copy_to(ADMIN, reply_markup=Kb(inline_keyboard=[[
        Btn(text="Tasdiqlash", callback_data=f"bs:ok:{uid}:{w}"),
        Btn(text="Rad etish", callback_data=f"bs:no:{uid}:{w}")]]))
    await m.answer("Video qabul qilindi. Admin tekshiradi.")


async def send_reject(r, reason):
    is_boss = r["kind"] == "boss"
    text = ("Boss videosi" if is_boss else "Test videosi") + " rad etildi."
    if reason and reason != "-":
        text += f"\nSabab: {reason}"
    text += "\nMenyudan qaytadan video yubor." if is_boss else "\nErtaga qayta urinib ko'rishing mumkin."
    try:
        await bot.send_message(r["uid"], text)
        return True
    except Exception:
        return False


async def ask_reason(c: CallbackQuery, kind, uid, key):
    old = db.execute("SELECT * FROM rej WHERE admin=?", (ADMIN,)).fetchone()
    if old:
        await send_reject(old, "")  # oldingisi sababsiz yuboriladi
    db.execute("REPLACE INTO rej VALUES(?,?,?,?)", (ADMIN, kind, uid, key))
    db.commit()
    await c.message.answer("Rad etish sababini yoz. Sababsiz bo'lsa, - yoz.")


async def show_tests(c: CallbackQuery, page: int):
    u = user(c.from_user.id)
    msg = test_blocked(c.from_user.id)
    if msg:
        return await c.answer(msg, show_alert=True)
    levels = list(range(u["level"] + 1, MAX_TEST + 1))
    if not levels:
        return await c.answer("Yuqoriroq level testi yo'q.", show_alert=True)
    pages = (len(levels) - 1) // 10 + 1
    page = max(0, min(page, pages - 1))
    rows = [[Btn(text=f"Level {n} | Rank {rank(n)}" + (" (rank testi)" if n in RANK_STARTS else ""),
                 callback_data=f"lt:t:{n}")] for n in levels[page * 10:(page + 1) * 10]]
    nav = []
    if page > 0:
        nav.append(Btn(text="Oldingi", callback_data=f"lt:p:{page - 1}"))
    if page < pages - 1:
        nav.append(Btn(text="Keyingi", callback_data=f"lt:p:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([Btn(text="Orqaga", callback_data="menu")])
    await c.message.answer("Qaysi levelga sakramoqchisan? Mashqni tanla:", reply_markup=Kb(inline_keyboard=rows))
    await c.answer()


@dp.callback_query(F.data == "lt")
async def lt_menu(c: CallbackQuery):
    await show_tests(c, 0)


@dp.callback_query(F.data.startswith("lt:p:"))
async def lt_page(c: CallbackQuery):
    await show_tests(c, int(c.data[5:]))


@dp.callback_query(F.data.startswith("lt:t:"))
async def lt_pick(c: CallbackQuery):
    uid, n = c.from_user.id, int(c.data[5:])
    u = user(uid)
    msg = test_blocked(uid)
    if msg:
        return await c.answer(msg, show_alert=True)
    if not u["level"] < n <= MAX_TEST:
        return await c.answer("Bu level mos emas.", show_alert=True)
    db.execute("REPLACE INTO pend VALUES(?,?,?,?,?)", (uid, "ltest", "video", n, today()))
    db.commit()
    kind = "RANK TESTI" if n in RANK_STARTS else "LEVEL TESTI"
    await c.message.answer(f"{kind}: Level {n} (Rank {rank(n)})\n\n{test_text(n)}\n\n"
                           "Hamma mashqlar 30 daqiqa ichida bajarilishi kerak.\nHammasini bitta videoda ko'rsat va videoni yubor.")
    await c.answer()


@dp.callback_query(F.data.startswith("lr:"))
async def lt_review(c: CallbackQuery):
    if c.from_user.id != ADMIN:
        return await c.answer()
    _, ans, uid, target = c.data.split(":", 3)
    uid, target = int(uid), int(target)
    row = db.execute("SELECT * FROM ltest WHERE uid=?", (uid,)).fetchone()
    if not row or row["status"] != "wait" or row["target"] != target:
        return await c.answer("Allaqachon ko'rilgan", show_alert=True)
    if ans == "ok":
        if target > user(uid)["level"]:
            db.execute("UPDATE users SET level=?, xp=0 WHERE id=?", (target, uid))
        db.execute("UPDATE ltest SET status='ok' WHERE uid=?", (uid,))
        db.commit()
        await bot.send_message(uid, f"Test tasdiqlandi! Endi level {target}, rank {rank(target)}.",
                               reply_markup=menu(user(uid)))
    else:
        db.execute("UPDATE ltest SET status='no', day=? WHERE uid=?", (today(), uid))
        db.commit()
        await ask_reason(c, "ltest", uid, str(target))
    await c.message.edit_reply_markup(reply_markup=None)
    await c.answer("Tayyor")


@dp.callback_query(F.data.startswith("bs:"))
async def boss_review(c: CallbackQuery):
    if c.from_user.id != ADMIN:
        return await c.answer()
    _, ans, uid, w = c.data.split(":", 3)
    uid = int(uid)
    row = db.execute("SELECT status FROM boss WHERE uid=? AND week=?", (uid, w)).fetchone()
    if not row or row["status"] != "wait":
        return await c.answer("Allaqachon ko'rilgan", show_alert=True)
    db.execute("UPDATE boss SET status=? WHERE uid=? AND week=?", (ans, uid, w))
    db.commit()
    if ans == "ok":
        add_xp(uid, BOSS_XP)
        db.execute("INSERT OR IGNORE INTO trophy VALUES(?,?)", (uid, w))
        db.commit()
        await bot.send_message(uid, f"Boss yengildi! +{BOSS_XP} XP va yangi kubok!")
    else:
        await ask_reason(c, "boss", uid, w)
    await c.message.edit_reply_markup(reply_markup=None)
    await c.answer("Tayyor")


async def penalties():
    while True:
        y = (now() - timedelta(days=1)).strftime("%Y-%m-%d")
        for u in db.execute("SELECT * FROM users WHERE joined<? AND penalized<?", (y, y)).fetchall():
            n = db.execute("SELECT COUNT(*) FROM done WHERE uid=? AND day=? AND quest IN ('push','press','squat')", (u["id"], y)).fetchone()[0]
            if n < 3:
                db.execute("UPDATE users SET xp=MAX(0, xp-?), streak=0, penalized=? WHERE id=?",
                           (PENALTY, y, u["id"]))
                try:
                    await bot.send_message(u["id"], f"Kecha kvest bajarilmadi. Jarima: -{PENALTY} XP, streak 0 ga tushdi.")
                except Exception:
                    pass
            else:
                db.execute("UPDATE users SET penalized=? WHERE id=?", (y, u["id"]))
        db.commit()
        await asyncio.sleep(300)


async def avatar_file(request):
    f = avatar_path(request.match_info["uid"])
    if not os.path.exists(f):
        raise web.HTTPNotFound()
    return web.FileResponse(f, headers={"Cache-Control": "public, max-age=300"})


async def start_web():
    app = web.Application()
    app.router.add_get("/", lambda r: web.Response(text="ok"))
    app.router.add_get(r"/a/{uid:\d+}.jpg", avatar_file)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.environ.get("PORT", 8080))).start()


async def main():
    await start_web()
    asyncio.create_task(penalties())
    await dp.start_polling(bot)

asyncio.run(main())
