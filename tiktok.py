#!/usr/bin/env python3
"""She Shops Drafts robot.

Commands:
  authorize  exchange the one-time code from callback.html for tokens
  ingest     download photos listed in queue/*.json into media/
  send       send photos that are live on the site to the TikTok drafts inbox

Queue files (queue/*.json) hold a list of items:
  {"id": "2026-12-20-01", "image_url": "https://...", "caption": "...",
   "title": "...", "product": "Product name to link in the app"}
"""
import base64
import glob
import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG = json.load(open(os.path.join(ROOT, "config.json")))
STATUS_PATH = os.path.join(ROOT, "state", "status.json")
TOKEN_PATH = os.path.join(ROOT, "state", "token.enc")
TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
PHOTO_URL = "https://open.tiktokapis.com/v2/post/publish/content/init/"


def log(*a):
    print(*a, flush=True)


def http_json(url, data=None, headers=None, form=False):
    headers = dict(headers or {})
    body = None
    if data is not None:
        if form:
            body = urllib.parse.urlencode(data).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            body = json.dumps(data).encode()
            headers["Content-Type"] = "application/json; charset=UTF-8"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST" if body else "GET")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        txt = e.read().decode(errors="replace")
        try:
            return json.loads(txt)
        except Exception:
            return {"error": {"code": "http_%d" % e.code, "message": txt[:500]}}


def secret():
    s = os.environ.get("CLIENT_SECRET", "")
    if not s:
        sys.exit("TIKTOK_CLIENT_SECRET is not set in the repository secrets.")
    return s


def save_token(tok):
    payload = json.dumps({"refresh_token": tok["refresh_token"], "open_id": tok.get("open_id")}).encode()
    out = subprocess.run(
        ["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-salt", "-a", "-A", "-pass", "env:CLIENT_SECRET"],
        input=payload, capture_output=True, check=True, env=os.environ,
    ).stdout
    os.makedirs(os.path.dirname(TOKEN_PATH), exist_ok=True)
    open(TOKEN_PATH, "wb").write(out)


def load_token():
    if not os.path.exists(TOKEN_PATH):
        sys.exit("TikTok is not authorised yet. Run the 'Authorise TikTok' workflow first.")
    out = subprocess.run(
        ["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-a", "-A", "-pass", "env:CLIENT_SECRET"],
        input=open(TOKEN_PATH, "rb").read(), capture_output=True, check=True, env=os.environ,
    ).stdout
    return json.loads(out)


def token_request(fields):
    data = {"client_key": CONFIG["client_key"], "client_secret": secret()}
    data.update(fields)
    res = http_json(TOKEN_URL, data, form=True)
    if "access_token" not in res:
        sys.exit("TikTok token request failed: %s" % json.dumps(res)[:500])
    return res


def cmd_authorize():
    code = urllib.parse.unquote(os.environ.get("CODE", "").strip())
    if not code:
        sys.exit("No code given.")
    tok = token_request({
        "code": code,
        "grant_type": "authorization_code",
        "redirect_uri": CONFIG["site_url"] + "callback.html",
    })
    save_token(tok)
    log("Authorised. Scopes:", tok.get("scope"))


def access_token():
    stored = load_token()
    tok = token_request({"grant_type": "refresh_token", "refresh_token": stored["refresh_token"]})
    if tok.get("refresh_token") and tok["refresh_token"] != stored["refresh_token"]:
        tok.setdefault("open_id", stored.get("open_id"))
        save_token(tok)
    return tok["access_token"]


def load_status():
    if os.path.exists(STATUS_PATH):
        return json.load(open(STATUS_PATH))
    return {}


def save_status(st):
    os.makedirs(os.path.dirname(STATUS_PATH), exist_ok=True)
    json.dump(st, open(STATUS_PATH, "w"), indent=1, sort_keys=True)


def queue_items():
    items = []
    for path in sorted(glob.glob(os.path.join(ROOT, "queue", "*.json"))):
        try:
            data = json.load(open(path))
        except Exception as e:
            log("Skipping unreadable", path, e)
            continue
        for it in data if isinstance(data, list) else data.get("items", []):
            if it.get("id"):
                items.append(it)
    return items


def cmd_ingest():
    from PIL import Image
    import io
    st = load_status()
    for it in queue_items():
        iid = it["id"]
        dest = os.path.join(ROOT, "media", iid + ".jpg")
        if os.path.exists(dest) or st.get(iid, {}).get("state") in ("sent", "failed"):
            continue
        url = it.get("image_url")
        if not url:
            continue
        try:
            raw = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=60).read()
            im = Image.open(io.BytesIO(raw)).convert("RGB")
            if im.height > 1920:
                im = im.resize((round(im.width * 1920 / im.height), 1920), Image.LANCZOS)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            im.save(dest, "JPEG", quality=92)
            st.setdefault(iid, {})["state"] = "ready"
            log("Saved", iid)
        except Exception as e:
            st.setdefault(iid, {}).update({"state": "download_error", "error": str(e)[:300]})
            log("Download failed", iid, e)
    save_status(st)


def wait_live(url, tries=30):
    for _ in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=20) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(10)
    return False


def cmd_send():
    st = load_status()
    pending = [it for it in queue_items() if st.get(it["id"], {}).get("state") == "ready"]
    if not pending:
        log("Nothing to send.")
        return
    limit = int(CONFIG.get("max_per_run", 5))
    token = access_token()
    sent = 0
    for it in pending:
        if sent >= limit:
            break
        iid = it["id"]
        photo = CONFIG["site_url"] + "media/" + iid + ".jpg"
        if not wait_live(photo):
            log("Photo not live yet, will retry:", photo)
            break
        body = {
            "post_info": {
                "title": (it.get("title") or "")[:90],
                "description": (it.get("caption") or "")[:4000],
            },
            "source_info": {"source": "PULL_FROM_URL", "photo_cover_index": 0, "photo_images": [photo]},
            "post_mode": "MEDIA_UPLOAD",
            "media_type": "PHOTO",
        }
        res = http_json(PHOTO_URL, body, headers={"Authorization": "Bearer " + token})
        err = (res.get("error") or {})
        if err.get("code") in (None, "", "ok"):
            st[iid] = {"state": "sent", "publish_id": (res.get("data") or {}).get("publish_id"), "at": int(time.time())}
            sent += 1
            log("Sent to drafts:", iid)
        else:
            code = err.get("code")
            log("TikTok refused", iid, code, err.get("message"))
            st.setdefault(iid, {})["last_error"] = "%s: %s" % (code, (err.get("message") or "")[:200])
            if "spam" in str(code) or "rate_limit" in str(code) or "too_many" in str(code):
                log("Inbox or rate limit reached; will try again next hour.")
                break
            if code in ("url_ownership_unverified", "scope_not_authorized", "access_token_invalid", "unaudited_client_can_only_post_to_private_accounts"):
                break
            st[iid]["state"] = "failed"
    save_status(st)
    log("Sent %d draft(s) this run." % sent)


def cmd_check():
    st = load_status()
    token = access_token()
    info = http_json("https://open.tiktokapis.com/v2/user/info/?fields=open_id,display_name,username",
                     headers={"Authorization": "Bearer " + token})
    log("Connected account:", json.dumps((info.get("data") or {}).get("user"), ensure_ascii=False), (info.get("error") or {}).get("code"))
    for iid, s in sorted(st.items()):
        pid = s.get("publish_id")
        if not pid:
            log(iid, s.get("state"), s.get("last_error", ""))
            continue
        res = http_json("https://open.tiktokapis.com/v2/post/publish/status/fetch/", {"publish_id": pid},
                        headers={"Authorization": "Bearer " + token})
        log(iid, "->", json.dumps(res, ensure_ascii=False)[:600])


if __name__ == "__main__":
    {"authorize": cmd_authorize, "ingest": cmd_ingest, "send": cmd_send, "check": cmd_check}[sys.argv[1]]()
