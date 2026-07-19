"""
Feature suite for the admin 'Delete Client' capability.

Runs the REAL chatbot_server code against a throwaway DATA_DIR so it never
touches live clients/ or accounts/ data. Covers:

  1. delete_client removes BOTH the on-disk folder AND the accounts.json pointer,
     and purges in-memory caches + sessions for the bid
  2. The protected first-party bot ('atlyz') can never be deleted
  3. A failed deletion (atomic rename fails) corrupts nothing — the target is
     left fully intact AND sibling clients are untouched
  4. A partial failure (trash cleanup fails) still fully deletes the client and
     leaves siblings safe; any orphaned trash dir is invisible to the app
  5. HTTP DELETE /admin/clients/<bid> — confirm-guard (400), unknown (404),
     protected (403), and the success path
  6. Auth — with an admin key configured, a keyless call is 401 and the client
     survives; the correct key succeeds
  7. The admin-panel HTML renders and shows a delete control for deletable
     clients but not for protected ones
"""
import os, sys, json, tempfile, shutil
from unittest import mock

# ---- isolate: temp DATA_DIR + neutralise the background auto-scrape ----
TMP = tempfile.mkdtemp(prefix="atlyz-delete-test-")
os.environ["DATA_DIR"]       = TMP        # read at import (chatbot_server:43)
os.environ["DEV_MODE"]       = "true"
os.environ["SECRET_KEY"]     = "test-secret"
os.environ["OPENAI_API_KEY"] = ""

# Pre-seed the first-party bot's knowledge so the import-time auto-scrape thread
# returns immediately (no OpenAI call, no network, no shutdown race).
_atlyz_cfg = os.path.join(TMP, "clients", "atlyz", "config")
os.makedirs(_atlyz_cfg, exist_ok=True)
with open(os.path.join(_atlyz_cfg, "knowledge.txt"), "w") as _f:
    _f.write("IDENTITY\n" + "Atlyz first-party test knowledge. " * 40)

APP_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, APP_DIR)

import chatbot_server as cs

client  = cs.app.test_client()
results = []


def check(name, cond, detail=""):
    results.append((bool(cond), name, "" if cond else f"  → got: {detail!r}"))


def make_business(bid, plan="growth", owner="owner@example.com"):
    """Create a full client tree: config + data (knowledge, leads, stats,
    conversations, uploads) — everything a real client owns."""
    cfgdir  = os.path.join(TMP, "clients", bid, "config")
    datadir = os.path.join(TMP, "clients", bid, "data")
    convdir = os.path.join(datadir, "conversations")
    updir   = os.path.join(cfgdir, "uploads")
    for d in (cfgdir, datadir, convdir, updir):
        os.makedirs(d, exist_ok=True)
    with open(os.path.join(cfgdir, "business_config.txt"), "w") as f:
        f.write(f"business_name = {bid} Co\nowner_email = {owner}\nwebsite = https://{bid}.com\n"
                f"plan = {plan}\nplan_status = active\n")
    with open(os.path.join(cfgdir, "chatbot_config.json"), "w") as f:
        json.dump({"business_name": f"{bid} Co", "greeting": "hi"}, f)
    with open(os.path.join(cfgdir, "owner_info.txt"), "w") as f:
        f.write(f"Owner Name: Bob\nEmail: {owner}\nCompany: {bid} Co\n")
    open(os.path.join(cfgdir, "knowledge.txt"), "w").write("secret knowledge for " + bid)
    open(os.path.join(datadir, "leads.csv"), "w").write("name,email\nBob,bob@x.com\n")
    open(os.path.join(datadir, "stats.json"), "w").write('{"total_chats": 42}')
    open(os.path.join(convdir, "conv1.json"), "w").write('{"history": []}')
    open(os.path.join(updir, "doc.txt"), "w").write("uploaded file contents")


def link_account(email, bids):
    accounts = cs.load_accounts()
    accounts[email] = {"name": "Bob", "businesses": list(bids)}
    cs.save_accounts(accounts)


def acct_businesses(email):
    return cs.load_accounts().get(email, {}).get("businesses", [])


def folder(bid):
    return os.path.join(TMP, "clients", bid)


def trash_names(prefix):
    return [d for d in os.listdir(os.path.join(TMP, "clients")) if d.startswith(".trash-" + prefix)]


# ══════════════════════════════════════════════════════════════════════════
# 1. delete_client removes folder + account pointer + caches + sessions
# ══════════════════════════════════════════════════════════════════════════
make_business("acme")
link_account("owner@example.com", ["acme"])
cs.knowledge_cache["acme"] = "cached"
cs.sections_cache["acme"]  = ["s"]
cs.sessions["sess-acme"]   = {"business_id": "acme", "history": []}

check("pre: acme exists",                    cs.business_exists("acme"))
check("pre: account links acme",             "acme" in acct_businesses("owner@example.com"))

res = cs.delete_client("acme")
check("delete_client ok, no warnings",       res["ok"] and not res["warnings"], res)
check("folder gone from disk",               not os.path.exists(folder("acme")))
check("business_exists now False",           not cs.business_exists("acme"))
check("dropped from list_all_bids",          "acme" not in cs.list_all_bids())
check("account pointer removed",             "acme" not in acct_businesses("owner@example.com"))
check("knowledge_cache purged",              "acme" not in cs.knowledge_cache)
check("sections_cache purged",               "acme" not in cs.sections_cache)
check("sessions purged",                     "sess-acme" not in cs.sessions)
check("no leftover .trash-acme dir",         trash_names("acme") == [])

# ══════════════════════════════════════════════════════════════════════════
# 2. Protected 'atlyz' can never be deleted
# ══════════════════════════════════════════════════════════════════════════
make_business("atlyz")
res = cs.delete_client("atlyz")
check("atlyz delete refused",                not res["ok"])
check("error says protected",                "protected" in res.get("error", ""), res)
check("atlyz folder intact",                 os.path.isdir(folder("atlyz")))
check("atlyz still exists",                  cs.business_exists("atlyz"))

# ══════════════════════════════════════════════════════════════════════════
# 3. Failed deletion (rename fails) — target + siblings uncorrupted
# ══════════════════════════════════════════════════════════════════════════
make_business("victim")
make_business("bystander")
link_account("multi@example.com", ["victim", "bystander"])

_orig_rename = os.rename
def _boom_rename(src, dst, *a, **k):
    if os.path.basename(str(src)) == "victim":
        raise OSError("simulated rename failure")
    return _orig_rename(src, dst, *a, **k)

with mock.patch("chatbot_server.os.rename", side_effect=_boom_rename):
    res = cs.delete_client("victim")

check("delete_client reported failure",      not res["ok"], res)
check("victim folder fully intact",          os.path.isdir(folder("victim")))
check("victim knowledge preserved",
      open(os.path.join(folder("victim"), "config", "knowledge.txt")).read() == "secret knowledge for victim")
check("victim account pointer preserved",    "victim" in acct_businesses("multi@example.com"))
check("bystander folder untouched",          os.path.isdir(folder("bystander")))
check("bystander leads intact",
      open(os.path.join(folder("bystander"), "data", "leads.csv")).read().startswith("name,email"))
check("bystander pointer intact",            "bystander" in acct_businesses("multi@example.com"))
check("no orphaned .trash-victim dir",       trash_names("victim") == [])

# ══════════════════════════════════════════════════════════════════════════
# 4. Partial failure (trash rmtree fails) — client still deleted, siblings safe
# ══════════════════════════════════════════════════════════════════════════
make_business("halfgone")
make_business("safe_sibling")
with mock.patch("chatbot_server.shutil.rmtree", side_effect=OSError("simulated rmtree failure")):
    res = cs.delete_client("halfgone")

check("delete ok, warns trash_cleanup_failed",
      res["ok"] and "trash_cleanup_failed" in res["warnings"], res)
check("halfgone no longer a live business",  not cs.business_exists("halfgone"))
check("halfgone gone from list_all_bids",    "halfgone" not in cs.list_all_bids())
check("orphaned trash invisible to app",     all(not cs.valid_business_id(d) for d in trash_names("halfgone")))
check("safe_sibling intact",                 cs.business_exists("safe_sibling"))
for d in trash_names("halfgone"):
    shutil.rmtree(os.path.join(TMP, "clients", d), ignore_errors=True)

# ══════════════════════════════════════════════════════════════════════════
# 5. HTTP DELETE route — confirm guard, unknown, protected, success
# ══════════════════════════════════════════════════════════════════════════
make_business("routetest")
link_account("route@example.com", ["routetest"])

r = client.delete("/admin/clients/routetest", json={})
check("no confirm → 400",                    r.status_code == 400, r.status_code)
check("survives missing confirm",            cs.business_exists("routetest"))
r = client.delete("/admin/clients/routetest", json={"confirm": "wrong"})
check("wrong confirm → 400",                 r.status_code == 400, r.status_code)
check("survives wrong confirm",              cs.business_exists("routetest"))

r = client.delete("/admin/clients/nope_not_real", json={"confirm": "nope_not_real"})
check("unknown bid → 404",                   r.status_code == 404, r.status_code)

r = client.delete("/admin/clients/atlyz", json={"confirm": "atlyz"})
check("protected via route → 403",           r.status_code == 403, r.status_code)
check("atlyz survives route attempt",        cs.business_exists("atlyz"))

r = client.delete("/admin/clients/routetest", json={"confirm": "routetest"})
d = r.get_json()
check("correct confirm → 200 success",       r.status_code == 200 and d.get("success"), d)
check("route removed folder",                not cs.business_exists("routetest"))
check("route removed account pointer",       "routetest" not in acct_businesses("route@example.com"))

# ══════════════════════════════════════════════════════════════════════════
# 6. Auth — admin key enforced when configured
# ══════════════════════════════════════════════════════════════════════════
with mock.patch.dict(os.environ, {"ATLYZ_ADMIN_KEY": "sekret"}):
    make_business("authtest")
    r = client.delete("/admin/clients/authtest", json={"confirm": "authtest"})
    check("no admin key → 401",              r.status_code == 401, r.status_code)
    check("authtest survives unauthorized",  cs.business_exists("authtest"))
    r = client.delete("/admin/clients/authtest", json={"confirm": "authtest"},
                      headers={"X-Admin-Key": "sekret"})
    check("valid admin key → 200",           r.status_code == 200, r.status_code)
    check("authtest deleted with key",       not cs.business_exists("authtest"))

# ══════════════════════════════════════════════════════════════════════════
# 7. Admin-panel HTML renders with the delete UI (present/absent correctly)
# ══════════════════════════════════════════════════════════════════════════
make_business("panelclient")
r = client.get("/admin-panel")
html = r.get_data(as_text=True)
check("panel renders 200",                   r.status_code == 200, r.status_code)
check("delete modal markup present",         'id="del-overlay"' in html and "confirmDelete()" in html)
check("toast element present",               'id="toast"' in html)
check("deletable client has delete button",  "openDeleteModal('panelclient')" in html)
check("protected atlyz has NO delete button","openDeleteModal('atlyz')" not in html)

# ══════════════════════════════════════════════════════════════════════════
# Report
# ══════════════════════════════════════════════════════════════════════════
shutil.rmtree(TMP, ignore_errors=True)

passed = sum(1 for ok, *_ in results if ok)
total  = len(results)
print("\n" + "=" * 70)
print(f"  ATLYZ DELETE-CLIENT SUITE   —   {passed}/{total} checks passed")
print("=" * 70)
for ok, name, detail in results:
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}{detail}")
print("=" * 70)
sys.exit(0 if passed == total else 1)
