"""Tell Telegram whether the NSE bhavcopy is up, at every exact IST hour.

PythonAnywhere always-on task, from the folder that contains this file:

    python3 /home/USERNAME/bhavcopy_bot/service.py

The bot token stays in .env next to this file. This is a different bot from
the relative-strength alerts.
"""

from __future__ import annotations

import json
import os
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


def next_hour(now: datetime) -> datetime:
    """The following exact hour. A time already on :00:00 waits until the next one."""
    base = now.replace(minute=0, second=0, microsecond=0)
    return base + timedelta(hours=1)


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


def build_report(now: datetime | None = None) -> str:
    moment = now or datetime.now(IST)
    session, note = session_for(moment.date())
    stamp = session.strftime("%Y%m%d")
    cash = bhavcopy_status(CM_URL.format(stamp=stamp))
    futures = bhavcopy_status(FO_URL.format(stamp=stamp))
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


def publish(token: str, chats: list[str], text: str) -> int:
    delivered = 0
    for chat_id in chats:
        try:
            send_message(token, chat_id, text)
            delivered += 1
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


def run_once(token: str) -> str:
    """One NSE check and one Telegram send. GitHub Actions calls this, then exits."""
    chats = with_seed(refresh_chats(token, None)[0])
    if not chats:
        return "waiting for someone to press Start on the bhavcopy bot"
    text = build_report()
    delivered = publish(token, chats, text)
    print(text, flush=True)
    return f"sent chats={delivered}"


def sleep_until(moment: datetime) -> None:
    while True:
        remaining = (moment - datetime.now(IST)).total_seconds()
        if remaining <= 0:
            return
        time.sleep(min(remaining, 30))


def main() -> None:
    env = load_env()
    token = env.get("BHAVCOPY_BOT_TOKEN") or os.environ.get("BHAVCOPY_BOT_TOKEN") or ""
    if not token:
        raise RuntimeError("BHAVCOPY_BOT_TOKEN is missing from bhavcopy_bot/.env")
    offset: int | None = None
    sent_stamp: str | None = None
    while True:
        try:
            chats, offset = refresh_chats(token, offset)
            chats = with_seed(chats)
            now = datetime.now(IST)
            stamp = now.strftime("%Y-%m-%dT%H")
            if not chats:
                print("waiting for someone to press Start on the bhavcopy bot", flush=True)
            elif sent_stamp != stamp:
                text = build_report(now)
                delivered = publish(token, chats, text)
                sent_stamp = stamp
                print(f"sent {stamp} chats={delivered}", flush=True)
                print(text, flush=True)
        except Exception as exc:
            print(f"bhavcopy check failed: {exc}", flush=True)
        if not load_chats():
            time.sleep(60)
            continue
        now = datetime.now(IST)
        wake = next_hour(now + timedelta(minutes=1)) if now.minute == 0 else next_hour(now)
        sleep_until(wake)


if __name__ == "__main__":
    if "--once" in sys.argv:
        env = load_env()
        token = env.get("BHAVCOPY_BOT_TOKEN") or os.environ.get("BHAVCOPY_BOT_TOKEN") or ""
        if not token:
            raise RuntimeError("BHAVCOPY_BOT_TOKEN is missing from bhavcopy_bot/.env")
        print(run_once(token), flush=True)
    else:
        main()
