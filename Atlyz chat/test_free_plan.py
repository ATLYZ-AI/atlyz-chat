"""
Regression + feature suite for the new Free plan tier.

Runs the REAL chatbot_server / plans code against a throwaway DATA_DIR so it
never touches the live clients/ or accounts/ data. Covers:

  1. plans.py — Free plan has the exact requested caps
  2. Regression — Starter / Growth / Pro are byte-for-byte unchanged
  3. Signup — Free activates immediately (plan_status=active, no Paddle)
  4. Regression — paid plan (Starter) still starts 'pending' (Paddle-gated)
  5. Enforcement — chat cap 100 / re-scrape cap 2 / upload cap 0.5MB on Free
  6. Chat-count regression — over-limit flips chat_enabled off at the cap
  7. Atomic-write regression — round-trip + no leftover temp files
"""
import os, sys, json, tempfile, shutil

# ---- isolate: temp DATA_DIR + neutralise the background auto-scrape ----
TMP = tempfile.mkdtemp(prefix="atlyz-freeplan-test-")
os.environ["DATA_DIR"]       = TMP        # read at import (chatbot_server:42)
os.environ["DEV_MODE"]       = "true"
os.environ["SECRET_KEY"]     = "test-secret"
os.environ["OPENAI_API_KEY"] = ""         # background AIS thread no-ops, no billed call

# Pre-seed the first-party bot's knowledge so the import-time background
# auto-scrape thread returns immediately (see auto_scrape_atlyz_website): no
# OpenAI call, no network, no daemon-thread race at interpreter shutdown.
_atlyz_cfg = os.path.join(TMP, "clients", "atlyz", "config")
os.makedirs(_atlyz_cfg, exist_ok=True)
with open(os.path.join(_atlyz_cfg, "knowledge.txt"), "w") as _f:
    _f.write("IDENTITY\n" + "Atlyz first-party test knowledge. " * 40)

APP_DIR = os.path.dirname(os.path.abspath(__file__))   # this file lives in Atlyz chat/
sys.path.insert(0, APP_DIR)

import plans
import chatbot_server as cs
from atomic_io import atomic_write, atomic_write_json

MB = plans.MB
results = []


def check(name, cond, detail=""):
    results.append((bool(cond), name, "" if cond else f"  → got: {detail!r}"))


# ══════════════════════════════════════════════════════════════════════════
# 1. plans.py — Free plan values
# ══════════════════════════════════════════════════════════════════════════
free = plans.PLANS["free"]
check("free.label == 'Free'",                     free["label"] == "Free", free.get("label"))
check("free.monthly_chats == 100",                free["monthly_chats"] == 100, free.get("monthly_chats"))
check("free.rescrapes_per_month == 2",            free["rescrapes_per_month"] == 2, free.get("rescrapes_per_month"))
check("free.upload_bytes_limit == 0.5MB",         free["upload_bytes_limit"] == int(0.5 * MB), free.get("upload_bytes_limit"))
check("free.lead_capture is False",               free["lead_capture"] is False, free.get("lead_capture"))
check("free.analytics is False",                  free["analytics"] is False, free.get("analytics"))
check("free.white_label is False",                free["white_label"] is False, free.get("white_label"))
check("free.max_websites == 1",                   free["max_websites"] == 1, free.get("max_websites"))
check("free.scrape_pages == 25 (== starter)",     free["scrape_pages"] == 25 == plans.PLANS["starter"]["scrape_pages"], free.get("scrape_pages"))

# ══════════════════════════════════════════════════════════════════════════
# 2. Regression — Starter / Growth / Pro must be UNCHANGED
# ══════════════════════════════════════════════════════════════════════════
EXPECTED = {
    "starter": {"label": "Starter", "max_websites": 1, "monthly_chats": 500,  "rescrapes_per_month": 4,
                "upload_bytes_limit": int(1.5 * MB), "lead_capture": False, "analytics": False,
                "white_label": False, "custom_logo": True, "auto_color": True, "scrape_pages": 25},
    "growth":  {"label": "Growth",  "max_websites": 1, "monthly_chats": 1000, "rescrapes_per_month": 6,
                "upload_bytes_limit": 3 * MB, "lead_capture": True, "analytics": True,
                "white_label": False, "custom_logo": True, "auto_color": True, "scrape_pages": 50},
    "pro":     {"label": "Pro",     "max_websites": 1, "monthly_chats": 3000, "rescrapes_per_month": 10,
                "upload_bytes_limit": 6 * MB, "lead_capture": True, "analytics": True,
                "white_label": True, "custom_logo": True, "auto_color": True, "scrape_pages": 50},
}
for name, exp in EXPECTED.items():
    check(f"{name} plan unchanged", plans.PLANS[name] == exp, plans.PLANS[name])

check("DEFAULT_PLAN still 'starter'",             plans.DEFAULT_PLAN == "starter", plans.DEFAULT_PLAN)
check("normalize_plan('free') == 'free'",         plans.normalize_plan("free") == "free", plans.normalize_plan("free"))
check("normalize_plan('FREE ') == 'free'",        plans.normalize_plan("FREE ") == "free", plans.normalize_plan("FREE "))
check("normalize_plan('bogus') -> starter",       plans.normalize_plan("bogus") == "starter", plans.normalize_plan("bogus"))

# ══════════════════════════════════════════════════════════════════════════
# 3 + 4. Signup flow via the real Flask routes
# ══════════════════════════════════════════════════════════════════════════
cs.run_scrape        = lambda bid, url, **kw: {"status": "ok", "pages_scraped": 3, "content": "stub", "brand_color": ""}
cs.send_welcome_email = lambda *a, **k: None
cs._ais_ready         = True
client = cs.app.test_client()

r = client.post("/auth/signup", json={"name": "Test", "email": "free-tester@example.com", "password": "password123"})
token = r.get_json()["token"]

# --- Free plan signup ---
r = client.post("/setup/create", json={
    "business_name": "Free Test Biz", "website_url": "https://example.com",
    "plan": "free", "owner_email": "free-tester@example.com", "account_token": token})
d = r.get_json()
check("free signup returns success",               d.get("success") is True, d)
check("free signup echoes plan=free",              d.get("plan") == "free", d.get("plan"))
free_bid = d.get("business_id")

cfg = cs.load_business_config(free_bid)
check("free plan_status == 'active' (no Paddle)",  cfg.get("plan_status") == "active", cfg.get("plan_status"))
check("free plan_is_active() True immediately",    cs.plan_is_active(free_bid) is True)

# --- Paid plan (Starter) regression: still Paddle-gated ---
r = client.post("/setup/create", json={
    "business_name": "Paid Test Biz", "website_url": "https://example.com",
    "plan": "starter", "owner_email": "free-tester@example.com", "account_token": token})
paid_bid = r.get_json().get("business_id")
cfg2 = cs.load_business_config(paid_bid)
check("starter plan_status == 'pending'",          cfg2.get("plan_status") == "pending", cfg2.get("plan_status"))
check("starter NOT active before payment",         cs.plan_is_active(paid_bid) is False)

# ══════════════════════════════════════════════════════════════════════════
# 5. Limit helpers read the Free caps straight from plans.py (no special-casing)
# ══════════════════════════════════════════════════════════════════════════
feats = cs.plan_features(free_bid)
check("free plan_features monthly_chats == 100",   feats["monthly_chats"] == 100, feats.get("monthly_chats"))
check("free rescrape_limit() == 2",                cs.rescrape_limit(free_bid) == 2, cs.rescrape_limit(free_bid))
check("free upload_bytes_limit() == 0.5MB",        cs.upload_bytes_limit(free_bid) == int(0.5 * MB), cs.upload_bytes_limit(free_bid))
check("free rescrapes_remaining() starts at 2",    cs.rescrapes_remaining(free_bid) == 2, cs.rescrapes_remaining(free_bid))
cs.bump_stats(free_bid, rescrapes=2)
check("free rescrapes_remaining() == 0 after 2",   cs.rescrapes_remaining(free_bid) == 0, cs.rescrapes_remaining(free_bid))

# ══════════════════════════════════════════════════════════════════════════
# 6. Chat-count regression — cap flips chat_enabled off at 100 on Free plan
# ══════════════════════════════════════════════════════════════════════════
cs.bump_stats(free_bid, chats=99)
check("used=99 -> monthly_chats_used == 99",       cs.monthly_chats_used(free_bid) == 99, cs.monthly_chats_used(free_bid))
r = client.post("/chat/start", json={"business_id": free_bid})
check("free chat ENABLED at 99/100",               r.get_json().get("chat_enabled") is True, r.get_json())

cs.bump_stats(free_bid, chats=1)   # now exactly 100
check("used=100 -> monthly_chats_used == 100",     cs.monthly_chats_used(free_bid) == 100, cs.monthly_chats_used(free_bid))
r = client.post("/chat/start", json={"business_id": free_bid})
check("free chat DISABLED at 100/100 cap",         r.get_json().get("chat_enabled") is False, r.get_json())

# ══════════════════════════════════════════════════════════════════════════
# 7. Atomic-write regression
# ══════════════════════════════════════════════════════════════════════════
p = os.path.join(TMP, "atomic_test.txt")
atomic_write(p, "hello-atomic")
check("atomic_write round-trip",                   open(p).read() == "hello-atomic")
atomic_write(p, "second-write")
check("atomic_write overwrite is clean",           open(p).read() == "second-write")
pj = os.path.join(TMP, "atomic_test.json")
atomic_write_json(pj, {"a": 1, "b": [2, 3]})
check("atomic_write_json round-trip",              json.load(open(pj)) == {"a": 1, "b": [2, 3]})
leftovers = [f for f in os.listdir(TMP) if f.startswith(".tmp.")]
check("no leftover .tmp.*.swap files",             leftovers == [], leftovers)

# ══════════════════════════════════════════════════════════════════════════
# Report
# ══════════════════════════════════════════════════════════════════════════
shutil.rmtree(TMP, ignore_errors=True)

passed = sum(1 for ok, *_ in results if ok)
total  = len(results)
print("\n" + "=" * 70)
print(f"  ATLYZ FREE-PLAN REGRESSION SUITE   —   {passed}/{total} checks passed")
print("=" * 70)
for ok, name, detail in results:
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}{detail}")
print("=" * 70)
sys.exit(0 if passed == total else 1)
