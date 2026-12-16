"""Tell Telegram whether the NSE bhavcopy is up.

GitHub Actions starts this at 15:45, 18:45, and 21:45 IST every day, including
Saturday and Sunday. On a weekend the job stops without calling NSE. A Sunday
schedule that GitHub starts on Monday continues, because Monday is a weekday,
and then checks every 15 minutes from 15:45 until 23:00 IST.

    python3 service.py --once

The bot token is the BHAVCOPY_BOT_TOKEN Actions secret. This is a different bot
from the relative-strength alerts.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

try:
    IST = ZoneInfo("Asia/Kolkata")
except Exception:
    IST = timezone(timedelta(hours=5, minutes=30))
ROOT = Path(__file__).resolve().parent
ENV_PATH = ROOT / ".env"
CHATS_PATH = ROOT / "chats.json"
STATE_PATH = ROOT / "state.json"
DEFINITE = frozenset({"available", "not on NSE yet"})
WINDOW_START = 15 * 60 + 45
WINDOW_END = 23 * 60
HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "*/*",
    "Referer": "https://www.nseindia.com/",
}
CM_URL = "https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{stamp}_F_0000.csv.zip"
FO_URL = "https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{stamp}_F_0000.csv.zip"


def load_env(path: Path = ENV_PATH) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#") or "=" not in raw:
            continue
        key, value = raw.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def save_env_value(key: str, value: str, path: Path = ENV_PATH) -> None:
    values = load_env(path)
    values[key] = value
    path.write_text("".join(f"{name}={item}\n" for name, item in values.items()), encoding="utf-8")
    os.chmod(path, 0o600)


def load_chats(path: Path = CHATS_PATH) -> list[str]:
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    if not isinstance(raw, list):
        return []
    return [str(item) for item in raw if str(item)]


def save_chats(chats: list[str], path: Path = CHATS_PATH) -> None:
    path.write_text(json.dumps(chats), encoding="utf-8")
    os.chmod(path, 0o600)


def load_state(path: Path = STATE_PATH) -> dict:
    empty = {"fingerprint": "", "sent": [], "offset": None}
    if not path.exists():
        return empty
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return empty
    if not isinstance(raw, dict):
        return empty
    sent = raw.get("sent")
    offset = raw.get("offset")
    return {
        "fingerprint": str(raw.get("fingerprint") or ""),
        "sent": [str(item) for item in sent if str(item)] if isinstance(sent, list) else [],
        "offset": offset if isinstance(offset, int) else None,
    }


_state_restored = False
_state_seq = 0


def _on_github() -> bool:
    return os.environ.get("GITHUB_ACTIONS") == "true"


def restore_saved_state() -> None:
    """Load the availability note stored by an earlier run, including one GitHub cut off."""
    global _state_restored
    if _state_restored or not _on_github():
        _state_restored = True
        return
    _state_restored = True
    run_id = os.environ.get("GITHUB_RUN_ID", "0")
    subprocess.run(
        ["node", "cache_state.js", "restore", f"bhavcopy-state-{run_id}-lookup"],
        cwd=ROOT,
        check=False,
    )


def store_saved_state() -> None:
    """Remember the latest availability immediately, so a later run does not send it again."""
    global _state_seq
    if not _on_github():
        return
    _state_seq += 1
    run_id = os.environ.get("GITHUB_RUN_ID", "0")
    subprocess.run(
        ["node", "cache_state.js", "save", f"bhavcopy-state-{run_id}-{_state_seq}"],
        cwd=ROOT,
        check=False,
    )


def save_state(state: dict, path: Path = STATE_PATH) -> None:
    path.write_text(json.dumps(state), encoding="utf-8")
    os.chmod(path, 0o600)
    store_saved_state()


def in_window(now: datetime) -> bool:
    """Monday–Friday, 15:45 through 23:00 IST."""
    if now.weekday() >= 5:
        return False
    minutes = now.hour * 60 + now.minute
    return WINDOW_START <= minutes <= WINDOW_END


def next_check(now: datetime) -> datetime:
    """The next 15-minute mark inside the window, or the next weekday 15:45."""
    if in_window(now):
        slot = (now.minute // 15 + 1) * 15
        if slot >= 60:
            candidate = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
        else:
            candidate = now.replace(minute=slot, second=0, microsecond=0)
        if in_window(candidate):
            return candidate
    day = now.date()
    if now.weekday() < 5:
        start = datetime(day.year, day.month, day.day, WINDOW_START // 60, WINDOW_START % 60, tzinfo=now.tzinfo)
        if now < start:
            return start
    day += timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return datetime(day.year, day.month, day.day, WINDOW_START // 60, WINDOW_START % 60, tzinfo=now.tzinfo)


def session_for(day: date) -> tuple[date, str | None]:
    """Weekends have no file of their own, so the report uses the Friday before."""
    if day.weekday() < 5:
        return day, None
    previous = day
    while previous.weekday() >= 5:
        previous -= timedelta(days=1)
    return previous, "NSE is closed today."


def bhavcopy_status(url: str, timeout: float = 25.0) -> str:
    request = urllib.request.Request(url, method="HEAD", headers=HEADERS)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            code = response.status
    except urllib.error.HTTPError as exc:
        code = exc.code
    except (urllib.error.URLError, TimeoutError):
        return "NSE did not answer"
    if code == 200:
        return "available"
    if code == 404:
        return "not on NSE yet"
    return "NSE did not answer"


def format_report(now: datetime, session: date, note: str | None, cash: str, futures: str) -> str:
    label = session.strftime("%d %b %Y")
    lines = [now.strftime("%d %b %Y  %H:%M IST")]
    if note:
        lines.append(note)
    lines.append(f"Cash  {label}  {cash}")
    lines.append(f"F&O   {label}  {futures}")
    return "\n".join(lines)


def session_day(now: datetime) -> date:
    """The session whose file can exist. Before 15:45, that is the previous weekday."""
    day = now.date()
    if now.weekday() >= 5 or (now.hour * 60 + now.minute) < WINDOW_START:
        day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def probe(now: datetime) -> tuple[date, str | None, str, str]:
    session, note = session_for(session_day(now))
    stamp = session.strftime("%Y%m%d")
    cash = bhavcopy_status(CM_URL.format(stamp=stamp))
    futures = bhavcopy_status(FO_URL.format(stamp=stamp))
    return session, note, cash, futures


def status_key(session: date, cash: str, futures: str) -> str:
    """Availability of that day's copy. The clock is not part of the comparison."""
    return f"{session.isoformat()}|{cash}|{futures}"


def build_report(now: datetime | None = None) -> str:
    moment = now or datetime.now(IST)
    session, note, cash, futures = probe(moment)
    return format_report(moment, session, note, cash, futures)


def _api(token: str, method: str, params: dict | None = None, payload: dict | None = None) -> dict:
    query = f"?{urllib.parse.urlencode(params)}" if params else ""
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}{query}",
        data=data,
        headers={"Content-Type": "application/json"} if data else {},
        method="POST" if data else "GET",
    )
    with urllib.request.urlopen(request, timeout=25) as response:
        body = json.loads(response.read().decode())
    if not body.get("ok"):
        raise RuntimeError(body.get("description") or "Telegram did not accept the call")
    return body


def chats_from_updates(updates: list) -> tuple[list[str], list[str], int | None]:
    joined: list[str] = []
    blocked: list[str] = []
    newest: int | None = None
    for update in updates:
        update_id = update.get("update_id")
        if isinstance(update_id, int):
            newest = update_id if newest is None else max(newest, update_id)
        member = update.get("my_chat_member") or {}
        if member:
            chat_id = str((member.get("chat") or {}).get("id") or "")
            status = str((member.get("new_chat_member") or {}).get("status") or "")
            if chat_id and status in {"kicked", "left"}:
                blocked.append(chat_id)
            elif chat_id and status in {"member", "administrator"}:
                joined.append(chat_id)
            continue
        message = update.get("message") or update.get("edited_message") or {}
        chat_id = str((message.get("chat") or {}).get("id") or "")
        if chat_id:
            joined.append(chat_id)
    return joined, blocked, newest


def refresh_chats(token: str, offset: int | None) -> tuple[list[str], int | None]:
    params: dict[str, int] = {"timeout": 0}
    if offset is not None:
        params["offset"] = offset
    body = _api(token, "getUpdates", params)
    joined, blocked, newest = chats_from_updates(body.get("result") or [])
    existing = load_chats()
    blocked_set = set(blocked)
    seen: list[str] = []
    for chat_id in [*existing, *joined]:
        if chat_id and chat_id not in blocked_set and chat_id not in seen:
            seen.append(chat_id)
    if seen != existing:
        save_chats(seen)
    next_offset = newest + 1 if newest is not None else offset
    return seen, next_offset


def send_message(token: str, chat_id: str, text: str) -> None:
    _api(token, "sendMessage", payload={"chat_id": chat_id, "text": text, "disable_web_page_preview": True})


def publish(token: str, chats: list[str], text: str) -> list[str]:
    delivered: list[str] = []
    for chat_id in chats:
        try:
            send_message(token, chat_id, text)
            delivered.append(chat_id)
        except Exception as exc:
            detail = str(exc).lower()
            if "blocked" in detail or "not found" in detail or "deactivated" in detail:
                save_chats([item for item in load_chats() if item != chat_id])
                print(f"dropped a chat: {exc}", flush=True)
                continue
            print(f"send failed: {exc}", flush=True)
    return delivered


def with_seed(chats: list[str]) -> list[str]:
    """Keep a chat id from the environment when the Start message is already gone."""
    seed = os.environ.get("BHAVCOPY_CHAT_ID") or load_env().get("BHAVCOPY_CHAT_ID") or ""
    if seed and seed not in chats:
        chats = [seed, *chats]
        save_chats(chats)
    return chats


def run_once(token: str, now: datetime | None = None) -> str:
    """One NSE check. GitHub Actions calls this, then exits."""
    restore_saved_state()
    moment = now or datetime.now(IST)
    state = load_state()
    chats, offset = refresh_chats(token, state.get("offset"))
    chats = with_seed(chats)
    state["offset"] = offset
    if not chats:
        save_state(state)
        return "waiting for someone to press Start on the bhavcopy bot"
    session, note, cash, futures = probe(moment)
    if cash not in DEFINITE or futures not in DEFINITE:
        save_state(state)
        return "NSE did not answer, not sent"
    key = status_key(session, cash, futures)
    already = set(state.get("sent") or []) if state.get("fingerprint") == key else set()
    pending = [chat_id for chat_id in chats if chat_id not in already]
    if not pending:
        save_state(state)
        return "unchanged, not sent"
    text = format_report(moment, session, note, cash, futures)
    delivered = publish(token, pending, text)
    if not delivered:
        save_state(state)
        return "send failed"
    state["fingerprint"] = key
    state["sent"] = list(dict.fromkeys([*already, *delivered]))
    save_state(state)
    print(text, flush=True)
    return f"sent chats={len(delivered)}"


def sleep_until(moment: datetime) -> None:
    while True:
        remaining = (moment - datetime.now(IST)).total_seconds()
        if remaining <= 0:
            return
        time.sleep(min(remaining, 30))


def _clock(now: datetime, minutes: int) -> datetime:
    return now.replace(hour=minutes // 60, minute=minutes % 60, second=0, microsecond=0)


def watch(token: str) -> None:
    """Check every 15 minutes from 15:45 until 23:00 IST on weekdays.

    Saturday and Sunday stop without an NSE check. The day is read from the
    clock when the job is actually running, so a Sunday schedule that GitHub
    starts on Monday keeps going.
    """
    while True:
        now = datetime.now(IST)
        if now.weekday() >= 5:
            print("weekend, stop", flush=True)
            return
        start = _clock(now, WINDOW_START)
        end = _clock(now, WINDOW_END)
        if now < start:
            print("before 15:45 IST, waiting", flush=True)
            sleep_until(start)
            continue
        if now > end:
            print("evening finished", flush=True)
            return
        try:
            print(run_once(token), flush=True)
        except Exception as exc:
            print(f"bhavcopy check failed: {exc}", flush=True)
        nxt = next_check(datetime.now(IST))
        if nxt.date() != now.date() or nxt > end:
            print("evening finished", flush=True)
            return
        sleep_until(nxt)


def main() -> None:
    env = load_env()
    token = env.get("BHAVCOPY_BOT_TOKEN") or os.environ.get("BHAVCOPY_BOT_TOKEN") or ""
    if not token:
        raise RuntimeError("BHAVCOPY_BOT_TOKEN is missing from .env")
    while True:
        try:
            print(run_once(token), flush=True)
        except Exception as exc:
            print(f"bhavcopy check failed: {exc}", flush=True)
        if not load_chats():
            time.sleep(60)
            continue
        sleep_until(next_check(datetime.now(IST)))


if __name__ == "__main__":
    env = load_env()
    token = env.get("BHAVCOPY_BOT_TOKEN") or os.environ.get("BHAVCOPY_BOT_TOKEN") or ""
    if not token:
        raise RuntimeError("BHAVCOPY_BOT_TOKEN is missing from .env")
    if "--watch" in sys.argv:
        watch(token)
    elif "--once" in sys.argv:
        print(run_once(token), flush=True)
    else:
        main()
