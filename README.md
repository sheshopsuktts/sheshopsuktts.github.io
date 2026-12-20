# She Shops Drafts

Private site and robot for the She Shops UK TikTok account.

- `*.html` — public pages (home, terms, privacy, TikTok login callback)
- `queue/` — daily lists of photos and captions to send
- `media/` — photos, served at https://sheshopsuktts.github.io/media/
- `tiktok.py` — sends photos to the TikTok drafts inbox
- `.github/workflows/` — **Authorise TikTok** (run once) and **Send drafts** (runs on every push and hourly)

Secret needed in Settings → Secrets and variables → Actions: `TIKTOK_CLIENT_SECRET` (the sandbox client secret from TikTok for Developers).
