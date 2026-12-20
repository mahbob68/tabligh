import datetime
import http.cookiejar
import json
import os
import random
import re
import ssl
import sys
import time
import urllib.error
import urllib.request

BASE_API = "https://api.mydot.one/mydot/api/v1"

MY_USER = os.getenv("MYDOT_USER", "").strip()
MY_PASS = os.getenv("MYDOT_PASS", "").strip()
TITLE = os.getenv("POST_TITLE", "تست").strip()
BODY = os.getenv("POST_BODY", "#عروس #کمدی #پانی").strip()
INTERVAL_SECONDS = float(os.getenv("INTERVAL_SECONDS", "5"))
MAX_POSTS = int(os.getenv("MAX_POSTS", "10"))
MAX_RUN_SECONDS = int(os.getenv("MAX_RUN_SECONDS", "540"))  # حداکثر ۹ دقیقه در هر نوبت

COOKIE_FILE = "/tmp/mydot_cookie.txt"

SSL_CONTEXT = ssl.create_default_context()
SSL_CONTEXT.check_hostname = False
SSL_CONTEXT.verify_mode = ssl.CERT_NONE

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36"
)


def log_out(text: str) -> None:
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    print(f"[{now}] {text}", flush=True)


def is_throttled(res: dict) -> bool:
    raw = (res.get("raw") or "").lower()
    return res.get("code") == 429 or "throttled" in raw or "expected available in" in raw


def extract_throttle_seconds(res: dict) -> int:
    jitter = random.randint(2, 5)
    data = res.get("data")
    if isinstance(data, dict) and data.get("retry_after") is not None:
        try:
            return int(float(data["retry_after"])) + jitter
        except (ValueError, TypeError):
            pass
    match = re.search(
        r"Expected available in\s+(\d+(?:\.\d+)?)\s+seconds?",
        res.get("raw") or "",
        re.IGNORECASE,
    )
    if match:
        return int(float(match.group(1))) + jitter
    return 30 + jitter


class MyDotSession:
    def __init__(self, cookie_path: str):
        self.cookie_path = cookie_path
        self.cj = http.cookiejar.MozillaCookieJar(cookie_path)
        https_handler = urllib.request.HTTPSHandler(context=SSL_CONTEXT)
        cookie_handler = urllib.request.HTTPCookieProcessor(self.cj)
        self.opener = urllib.request.build_opener(https_handler, cookie_handler)

    def _get_csrf_token(self) -> str:
        for cookie in self.cj:
            if cookie.name in ("csrftoken", "csrf_token"):
                return cookie.value
        return ""

    def call_api(self, endpoint: str, method: str = "GET", body: dict = None) -> dict:
        url = endpoint if endpoint.startswith("http") else (BASE_API + endpoint)
        m_upper = method.upper()
        headers = {
            "Accept": "application/json, text/plain, */*",
            "User-Agent": UA,
            "Origin": "https://mydot.one",
            "Referer": "https://mydot.one/",
        }
        csrf = self._get_csrf_token()
        if csrf:
            headers["X-CSRFToken"] = csrf

        data_bytes = None
        if m_upper in ("POST", "PATCH", "PUT"):
            headers["Content-Type"] = "application/json"
            data_bytes = json.dumps(body if body is not None else {}, ensure_ascii=False).encode("utf-8")

        req = urllib.request.Request(url, data=data_bytes, headers=headers, method=m_upper)
        try:
            with self.opener.open(req, timeout=30) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                try:
                    parsed = json.loads(raw)
                except Exception:
                    parsed = None
                return {"code": resp.getcode(), "data": parsed, "raw": raw}
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw)
            except Exception:
                parsed = None
            return {"code": e.code, "data": parsed, "raw": raw}
        except Exception as err:
            return {"code": 0, "data": None, "raw": str(err)}

    def login(self) -> bool:
        log_out("[AUTH] در حال ورود به مای‌دات...")
        res = self.call_api("/auth/login/", "POST", {
            "identifier": MY_USER,
            "password": MY_PASS,
        })
        if res["code"] == 200:
            log_out("[OK] ورود موفق انجام شد.")
            return True
        log_out(f"[ERR] خطا در ورود (کد {res['code']}): {(res.get('raw') or '')[:180]}")
        return False


def send_post(session: MyDotSession) -> dict:
    content = f"{TITLE}\n\n{BODY}" if TITLE else BODY
    payload = {
        "dot_type": "dot",
        "content": content,
        "reply_permission": "everyone",
    }
    return session.call_api("/dots/", "POST", payload)


def main() -> None:
    if not MY_USER or not MY_PASS:
        log_out("[ERR] متغیرهای MYDOT_USER و MYDOT_PASS در Secrets تنظیم نشده‌اند.")
        sys.exit(1)

    session = MyDotSession(COOKIE_FILE)
    if not session.login():
        sys.exit(1)

    start_time = time.time()
    sent = 0

    while True:
        if MAX_POSTS > 0 and sent >= MAX_POSTS:
            log_out(f"[DONE] تعداد هدف ({MAX_POSTS} پست) کامل شد.")
            break

        if (time.time() - start_time) >= MAX_RUN_SECONDS:
            log_out("[DONE] زمان مجاز این نوبت تمام شد؛ ادامه در نوبت بعدی.")
            break

        res = send_post(session)

        if res["code"] == 401:
            log_out("[AUTH] نشست منقضی شد؛ تلاش برای ورود مجدد...")
            if session.login():
                res = send_post(session)

        if is_throttled(res):
            wait_sec = extract_throttle_seconds(res)
            log_out(f"[THROTTLE] محدودیت نرخ سرور؛ مکث {wait_sec} ثانیه...")
            if (time.time() - start_time) + wait_sec >= MAX_RUN_SECONDS:
                log_out("[STOP] زمان مکث از سقف این نوبت بیشتر است؛ خروج تمیز.")
                break
            time.sleep(wait_sec)
            continue

        if res["code"] in (200, 201):
            sent += 1
            post_id = (res.get("data") or {}).get("id") or "-"
            log_out(f"[{sent}] ارسال موفق (ID: {post_id})")
        else:
            log_out(f"[ERR] خطا در ارسال (کد {res['code']}): {(res.get('raw') or '')[:180]}")

        if MAX_POSTS > 0 and sent >= MAX_POSTS:
            break

        time.sleep(INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
