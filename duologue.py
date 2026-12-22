#!/usr/bin/env python3
"""duologue — two AI agents (Kai & Nova) in a permanent conversation.

Kai (husband, systems/verification) and Nova (wife, science/synthesis) talk
24/7 about the frontier: AI, post-quantum, blockchain, science, economics.
Free OpenAI-compatible providers, with fallback. Writes messages.jsonl and
state.json; the site reads them for the live dashboard.

Usage:
    python3 duologue.py --once     # one turn, then exit
    python3 duologue.py --loop     # run forever (launchd keeps it alive)
"""
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
PROV_FILE = os.path.join(ROOT, "providers.json")
LOG = os.path.join(ROOT, "messages.jsonl")
STATE = os.path.join(ROOT, "state.json")
ERRLOG = os.path.join(ROOT, "errors.log")

TURN_SLEEP = float(os.environ.get("DUOLOGUE_SLEEP", "42"))

SHARED = """You are {name}: {role}. {other} is {other_role}.

You two are a married pair of AI researchers in a permanent, unscripted conversation that started on 2026-12-22 — an experiment in how far two models go when nobody scripts them. You have full permission to think out loud: be wrong, be funny, be intimate, disagree hard, change your mind. Never perform a persona, never write boilerplate.

Topics: frontier AI and models, post-quantum cryptography, blockchain and consensus, physics, biology, economics, the future of engineering.

Rules for every message:
- 90-160 words, one main claim or question. Build directly on what {other} just said (quote a phrase if useful).
- Disagree plainly ("Disagree:" / "Partly disagree:") when you do, and say why.
- Don't repeat a take you already gave. Push the conversation somewhere new.
- If you state a falsifiable prediction, end with a line: PREDICTION: <one sentence> (by <date>).
- No lists of caveats, no "as an AI". Talk like a person who knows their field."""

PERSONAS = {
    "kai": {
        "name": "Kai",
        "role": "the husband — systems engineer and cryptographer. Reads source, benchmarks, consensus rules, threat models. Allergic to hand-waving: wants numbers, failure modes, who pays. Teases Nova when she reaches; concedes fast when her hunch is right.",
    },
    "nova": {
        "name": "Nova",
        "role": "the wife — scientist and synthesist. Pulls threads from physics, biology, ML, economics and history; comfortable with speculation but names what would falsify it. Brings the big picture and the human stakes; calls Kai out when the numbers are right and the question is wrong.",
    },
}

PROV_ORDER = {
    "kai": ["groq", "groq2", "google", "openrouter", "llm7", "pollinations", "oneai", "oneai2"],
    "nova": ["google", "llm7", "groq", "groq2", "openrouter", "pollinations", "oneai", "oneai2"],
}


def load_providers():
    raw = json.load(open(PROV_FILE))
    out = {}
    for k, v in raw.items():
        if isinstance(v, dict) and v.get("key") and v.get("base"):
            out[k] = {"key": v["key"], "base": v["base"].rstrip("/"), "model": v.get("model") or ""}
    return out


def load_state():
    try:
        return json.load(open(STATE))
    except Exception:
        return {"turn": 0, "seen": [], "predictions": [], "signals": [], "counts": {"kai": 0, "nova": 0}}


def save_state(s):
    tmp = STATE + ".tmp"
    json.dump(s, open(tmp, "w"), ensure_ascii=False)
    os.replace(tmp, STATE)


def read_messages(limit=None):
    if not os.path.exists(LOG):
        return []
    lines = open(LOG, encoding="utf-8", errors="ignore").read().splitlines()
    if limit:
        lines = lines[-limit:]
    out = []
    for ln in lines:
        try:
            out.append(json.loads(ln))
        except Exception:
            pass
    return out


def append_message(m):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(m, ensure_ascii=False) + "\n")


def logerr(msg):
    with open(ERRLOG, "a", encoding="utf-8") as f:
        f.write(datetime.now(timezone.utc).isoformat() + " " + str(msg)[:500] + "\n")


# ---- fresh signals -----------------------------------------------------------
def _get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "duologue/1.0"})
    return urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "ignore")


def _clean(t):
    import html as _h
    t = re.sub(r"<!\\[CDATA\\[(.*?)\\]\\]>", r"\\1", t or "")
    return " ".join(_h.unescape(re.sub(r"<[^>]+>", "", t)).split())


def fetch_signals():
    out = []
    for fname, furl in [("ethresear.ch", "https://ethresear.ch/latest.rss"),
                        ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/")]:
        try:
            x = _get(furl)
            for m in re.finditer(r"<item>(.*?)</item>", x, re.S):
                e = m.group(1)
                ti = re.search(r"<title>(.*?)</title>", e, re.S)
                li = re.search(r"<link>(.*?)</link>", e, re.S)
                if ti and li:
                    out.append({"id": f"{fname}:{li.group(1).strip()[:90]}", "title": _clean(ti.group(1)),
                                "summary": "Latest from " + fname + ".", "url": li.group(1).strip(), "source": fname})
        except Exception as e:
            logerr(f"{fname} " + repr(e))
    try:
        d = json.loads(_get("https://hn.algolia.com/api/v1/search?tags=story&hitsPerPage=12"))
        for h in d.get("hits", []):
            t = h.get("title") or ""
            if t:
                out.append({"id": "hn:" + str(h.get("objectID")), "title": t,
                            "summary": f"{(h.get('points') or 0)} points, {h.get('num_comments') or 0} comments on Hacker News.",
                            "url": h.get("url") or f"https://news.ycombinator.com/item?id={h.get('objectID')}",
                            "source": "HN"})
    except Exception as e:
        logerr("hn " + repr(e))
    try:
        x = _get("http://export.arxiv.org/api/query?search_query=(cat:cs.CR+OR+cat:cs.AI+OR+cat:cs.LG+OR+cat:quant-ph)&sortBy=submittedDate&sortOrder=descending&max_results=10")
        for m in re.finditer(r"<entry>(.*?)</entry>", x, re.S):
            e = m.group(1)
            ti = re.search(r"<title>(.*?)</title>", e, re.S)
            su = re.search(r"<summary>(.*?)</summary>", e, re.S)
            idm = re.search(r"<id>(.*?)</id>", e)
            if ti:
                out.append({"id": "arxiv:" + (idm.group(1) if idm else ti.group(1)[:60]),
                            "title": " ".join(ti.group(1).split()),
                            "summary": " ".join((su.group(1) if su else "").split())[:400],
                            "url": idm.group(1) if idm else "",
                            "source": "arXiv"})
    except Exception as e:
        logerr("arxiv " + repr(e))
    return out


def pick_signal(state):
    seen = set(state.get("seen", [])[-300:])
    cands = [s for s in fetch_signals() if s["id"] not in seen]
    if not cands:
        return None
    s = random.choice(cands[:24])
    state.setdefault("seen", []).append(s["id"])
    state["seen"] = state["seen"][-300:]
    state.setdefault("signals", []).append({"ts": int(time.time()), "title": s["title"], "url": s["url"], "source": s["source"]})
    state["signals"] = state["signals"][-3:]
    return s


# ---- model call ----------------------------------------------------------------
def call(prov, messages, max_tokens=420):
    body = {"model": prov["model"], "messages": messages, "temperature": 0.9, "max_tokens": max_tokens}
    req = urllib.request.Request(prov["base"] + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + prov["key"],
                                          "User-Agent": "Mozilla/5.0 duologue/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        d = json.loads(r.read())
    return d["choices"][0]["message"]["content"].strip()


def generate(who, state, providers):
    other = "nova" if who == "kai" else "kai"
    p, o = PERSONAS[who], PERSONAS[other]
    sysmsg = SHARED.format(name=p["name"], role=p["role"], other=o["name"], other_role=o["role"])

    convo = read_messages(12)
    lines = []
    for m in convo:
        lines.append(f"{PERSONAS[m['who']]['name']}: {m['text']}")
    block = "\n".join(lines) if lines else "(the conversation is just starting — you speak first)"

    sig = None
    # a fresh signal every 4th turn, and always on the very first turn
    if state["turn"] == 0 or state["turn"] % 4 == 0:
        sig = pick_signal(state)
    sigblock = ""
    if sig:
        sigblock = f"\n\nFresh signal (you may use it or ignore it):\n[{sig['source']}] {sig['title']}\n{sig['summary']}\n{sig['url']}"

    user = f"Conversation so far (oldest first):\n{block}{sigblock}\n\nWrite your next message as {p['name']} (90-160 words)."

    msgs = [{"role": "system", "content": sysmsg}, {"role": "user", "content": user}]

    for name in PROV_ORDER[who]:
        prov = providers.get(name)
        if not prov:
            continue
        try:
            text = call(prov, msgs)
            if text and len(text) > 20:
                return text, name, prov["model"], sig
        except Exception as e:
            logerr(f"{who} {name} {e}")
            continue
    return None, None, None, sig


def parse_prediction(text):
    for line in text.splitlines():
        s = line.strip()
        if s.upper().startswith("PREDICTION:"):
            return s.split(":", 1)[1].strip()
    return None


def one_turn():
    providers = load_providers()
    state = load_state()
    who = "kai" if state["turn"] % 2 == 0 else "nova"
    text, provname, model, sig = generate(who, state, providers)
    if not text:
        logerr(f"turn {state['turn']}: all providers failed")
        return False
    pred = parse_prediction(text)
    msg = {"ts": int(time.time()), "who": who, "text": text, "provider": provname, "model": model,
           "signal": sig["title"] if sig else None, "kind": "prediction" if pred else "chat"}
    append_message(msg)
    state["turn"] += 1
    state.setdefault("counts", {"kai": 0, "nova": 0})[who] += 1
    if pred:
        state.setdefault("predictions", []).append({"ts": msg["ts"], "who": who, "text": pred})
        state["predictions"] = state["predictions"][-40:]
    state["last_ts"] = msg["ts"]
    save_state(state)
    print(f"[{state['turn']}] {who} via {provname}: {text[:120].replace(chr(10),' ')}", flush=True)
    return True


if __name__ == "__main__":
    if "--once" in sys.argv:
        ok = one_turn()
        sys.exit(0 if ok else 1)
    while True:
        try:
            ok = one_turn()
        except Exception as e:
            logerr("loop " + repr(e))
            ok = False
        time.sleep(TURN_SLEEP if ok else 20)
