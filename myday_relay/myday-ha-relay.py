#!/usr/bin/env python3
"""My Day <-> Home Assistant relay.

Runs on a computer at home next to Home Assistant. Every INTERVAL seconds it reads the thermostats from Home Assistant and sends
the latest readings to My Day. If someone asked My Day to change a thermostat, My Day's answer contains that request; the relay checks it
(50-90 F, a real climate entity, not older than 20 minutes; or a drink of 30-1500 mL for a Personal Hydration Manager profile), applies it in Home Assistant and reports the outcome. It then checks every 5
seconds for a minute so the change shows up quickly. It only ever makes OUTGOING requests: nothing on your router is opened, and My Day never reaches
into your house. Python 3 standard library only, nothing to install.

Settings come from environment variables or from the file  ~/.myday-relay.env  (lines like KEY=value, keep it private: chmod 600).
As a Home Assistant add-on (tools/ha-addon/myday_relay) it needs no token: Home Assistant hands add-ons their own (SUPERVISOR_TOKEN), and the add-on's
own options (My Day address, relay secret, interval) are read from /data/options.json.
  HA_URL        where Home Assistant answers from this computer          (default http://localhost:8080)
  HA_TOKEN      a long-lived access token made in Home Assistant          (required)
  MYDAY_URL     your My Day address                                       (default https://kfjdailydashboard.netlify.app)
  RELAY_SECRET  the same value as HOME_RELAY_SECRET in Netlify            (required)
  INTERVAL      seconds between updates                                   (default 900, minimum 20)

Usage:  myday-ha-relay.py            run forever (as an add-on, a line on its input wakes it at once)
        myday-ha-relay.py --once     read and send once, then stop
        myday-ha-relay.py --dry-run  read Home Assistant and print what would be sent (sends nothing, prints no secrets)
"""
import json, os, re, sys, threading, time, urllib.request, urllib.error

def load_env():
    cfg = {}
    path = os.path.expanduser("~/.myday-relay.env")
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1); cfg[k.strip()] = v.strip().strip('"').strip("'")
    opts = os.environ.get("HA_ADDON_OPTIONS", "/data/options.json")  # set by Home Assistant when this runs as an add-on
    if os.path.exists(opts):
        try:
            o = json.load(open(opts, encoding="utf-8"))
            for src, dst in (("myday_url", "MYDAY_URL"), ("relay_secret", "RELAY_SECRET"), ("interval", "INTERVAL")):
                if o.get(src) not in (None, ""): cfg[dst] = str(o[src])
        except (OSError, ValueError): pass
    for k in ("HA_URL", "HA_TOKEN", "MYDAY_URL", "RELAY_SECRET", "INTERVAL"):
        if os.environ.get(k): cfg[k] = os.environ[k]
    if not cfg.get("HA_TOKEN") and os.environ.get("SUPERVISOR_TOKEN"):  # add-on mode: talk to Home Assistant through its internal proxy
        cfg["HA_TOKEN"] = os.environ["SUPERVISOR_TOKEN"]; cfg["HA_URL"] = os.environ.get("HA_SUPERVISOR_URL", "http://supervisor/core")
    cfg.setdefault("HA_URL", "http://localhost:8080"); cfg.setdefault("MYDAY_URL", "https://kfjdailydashboard.netlify.app")
    try: cfg["INTERVAL"] = max(20, int(cfg.get("INTERVAL", "900")))
    except ValueError: cfg["INTERVAL"] = 900
    for k in ("HA_URL", "MYDAY_URL"): cfg[k] = cfg[k].rstrip("/")
    return cfg

def http(url, headers=None, data=None, timeout=15):
    req = urllib.request.Request(url, data=json.dumps(data).encode() if data is not None else None, headers=dict(headers or {}), method="POST" if data is not None else "GET")
    if data is not None: req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as r: return json.loads(r.read().decode() or "null")

def to_f(value, unit):
    try: v = float(value)
    except (TypeError, ValueError): return None
    return round(v * 9 / 5 + 32 if unit == "C" else v, 1)

def from_f(value, unit):
    return round((value - 32) * 5 / 9, 1) if unit == "C" else value

def ha_unit(cfg):
    h = {"Authorization": "Bearer " + cfg["HA_TOKEN"]}
    return "C" if "C" in str((http(cfg["HA_URL"] + "/api/config", h).get("unit_system") or {}).get("temperature", "F")) else "F"

def read_states(cfg):
    h = {"Authorization": "Bearer " + cfg["HA_TOKEN"]}; ha = cfg["HA_URL"]
    unit = "C" if "C" in str((http(ha + "/api/config", h).get("unit_system") or {}).get("temperature", "F")) else "F"
    return unit, http(ha + "/api/states", h)

def thermostats_from(unit, states):
    out = []
    for s in states:
        eid = s.get("entity_id", "")
        if not eid.startswith("climate."): continue
        a = s.get("attributes") or {}
        out.append({
            "id": eid, "name": a.get("friendly_name") or eid, "available": s.get("state") not in ("unavailable", "unknown"),
            "tempF": to_f(a.get("current_temperature"), unit), "setF": to_f(a.get("temperature"), unit),
            "heatF": to_f(a.get("target_temp_low"), unit), "coolF": to_f(a.get("target_temp_high"), unit),
            "humidity": a.get("current_humidity"), "mode": s.get("state") if s.get("state") not in ("unavailable", "unknown") else "",
            "action": a.get("hvac_action") or "", "preset": a.get("preset_mode") or "",
            "modes": [m for m in (a.get("hvac_modes") or []) if isinstance(m, str)], "minF": to_f(a.get("min_temp"), unit), "maxF": to_f(a.get("max_temp"), unit),
        })
    return out

# Personal Hydration Manager (one set of sensors per person): sensor.phm_<name>_consumed_today, _daily_target, _remaining, _progress, _hourly_pace, _manual_consumed (all mL)
PHM = re.compile(r"^sensor\.phm_(?P<slug>[a-z0-9_]+?)_(?P<kind>consumed_today|daily_target|remaining|progress|hourly_pace|manual_consumed)$")
PHM_FIELDS = {"consumed_today": "consumedMl", "daily_target": "targetMl", "remaining": "remainingMl", "progress": "progressPct", "hourly_pace": "paceMlH", "manual_consumed": "manualMl"}

def num(state):
    try: return round(float(state), 1)
    except (TypeError, ValueError): return None

def hydration_from(states):
    people = {}
    for s in states:
        m = PHM.match(s.get("entity_id", ""))
        if not m: continue
        p = people.setdefault(m.group("slug"), {"profile": m.group("slug")})
        p[PHM_FIELDS[m.group("kind")]] = num(s.get("state"))
        if m.group("kind") == "consumed_today":
            name = re.sub(r"\s*consumed today\s*$", "", str((s.get("attributes") or {}).get("friendly_name") or ""), flags=re.I).strip()
            p["name"] = name or m.group("slug").replace("_", " ").title(); p["available"] = s.get("state") not in ("unavailable", "unknown")
    out = [p for p in people.values() if "consumedMl" in p]
    for p in out: p.setdefault("name", p["profile"].replace("_", " ").title()); p.setdefault("available", True)
    return sorted(out, key=lambda p: p["name"].lower())

def read_thermostats(cfg):   # kept for callers that want only the thermostats
    unit, states = read_states(cfg); return thermostats_from(unit, states)

SAFE_MIN_F, SAFE_MAX_F, MAX_AGE = 50, 90, 1200

def apply_drink(cfg, cmd):
    """Log a drink (or correct today's total) for a Personal Hydration Manager profile."""
    cid = str(cmd.get("cid", "")); kind = cmd.get("kind")
    try:
        profile = str(cmd.get("profile", ""))
        if not re.fullmatch(r"[a-z0-9_]{1,40}", profile): return {"cid": cid, "ok": False, "error": "not a hydration profile"}
        if float(cmd.get("ageSec", 0)) > MAX_AGE: return {"cid": cid, "ok": False, "error": "the request was too old, so it was ignored"}
        ml = float(cmd.get("ml"))
        lo, hi = (30, 1500) if kind == "drink" else (0, 6000)
        if not (lo <= ml <= hi): return {"cid": cid, "ok": False, "error": "that amount is outside the allowed range (%d-%d mL)" % (lo, hi)}
        h = {"Authorization": "Bearer " + cfg["HA_TOKEN"]}
        http(cfg["HA_URL"] + "/api/services/personal_hydration_manager/" + ("log_drink" if kind == "drink" else "set_consumed"), h, {"profile": profile, "volume": round(ml), "unit": "mL"})
        print(time.strftime("%H:%M:%S"), ("logged %d mL for %s" if kind == "drink" else "set today's total to %d mL for %s") % (round(ml), profile), "(asked by %s)" % (cmd.get("by") or "someone"), flush=True)
        return {"cid": cid, "ok": True, "error": ""}
    except Exception as e:
        return {"cid": cid, "ok": False, "error": explain(e)[:140]}

def apply(cfg, cmd):
    """Apply one change asked for in My Day. Returns a result for My Day: {cid, ok, error}."""
    if cmd.get("kind") in ("drink", "setdrink"): return apply_drink(cfg, cmd)
    cid = str(cmd.get("cid", ""))
    try:
        eid = str(cmd.get("id", ""))
        if not eid.startswith("climate.") or " " in eid: return {"cid": cid, "ok": False, "error": "not a thermostat"}
        if float(cmd.get("ageSec", 0)) > MAX_AGE: return {"cid": cid, "ok": False, "error": "the request was too old, so it was ignored"}
        temps = {k: cmd[k] for k in ("setF", "heatF", "coolF") if cmd.get(k) is not None}
        for v in temps.values():
            if not (SAFE_MIN_F <= float(v) <= SAFE_MAX_F): return {"cid": cid, "ok": False, "error": "temperature out of the safe range"}
        h = {"Authorization": "Bearer " + cfg["HA_TOKEN"]}; ha = cfg["HA_URL"]; unit = ha_unit(cfg)
        if cmd.get("mode"):
            http(ha + "/api/services/climate/set_hvac_mode", h, {"entity_id": eid, "hvac_mode": str(cmd["mode"])})
        if "heatF" in temps and "coolF" in temps:
            http(ha + "/api/services/climate/set_temperature", h, {"entity_id": eid, "target_temp_low": from_f(float(temps["heatF"]), unit), "target_temp_high": from_f(float(temps["coolF"]), unit)})
        elif "setF" in temps:
            http(ha + "/api/services/climate/set_temperature", h, {"entity_id": eid, "temperature": from_f(float(temps["setF"]), unit)})
        print(time.strftime("%H:%M:%S"), "applied a change to", eid, "(asked by %s)" % (cmd.get("by") or "someone"), flush=True)
        return {"cid": cid, "ok": True, "error": ""}
    except Exception as e:
        return {"cid": cid, "ok": False, "error": explain(e)[:140]}

def cycle(cfg, send=True, results=None):
    """Read Home Assistant, tell My Day, and return the changes My Day asked for."""
    unit, states = read_states(cfg); items = thermostats_from(unit, states); water = hydration_from(states)
    if not send:
        print(json.dumps({"thermostats": items, "hydration": water}, indent=2)); return items, []
    r = http(cfg["MYDAY_URL"] + "/api/home/ingest", {"Authorization": "Bearer " + cfg["RELAY_SECRET"]}, {"thermostats": items, "hydration": water, "results": results or []})
    print(time.strftime("%H:%M:%S"), "sent", len(items), "thermostat(s), %d hydration profile(s); My Day stored" % len(water), r.get("stored"), flush=True)
    return items, (r.get("commands") or [])

def explain(e):
    if isinstance(e, urllib.error.HTTPError):
        return {401: "rejected the login (check HA_TOKEN or RELAY_SECRET)", 403: "refused (check the token)", 404: "address not found (check HA_URL / MYDAY_URL)", 503: "is not set up yet (add HOME_RELAY_SECRET in Netlify)"}.get(e.code, "answered HTTP %d" % e.code)
    if isinstance(e, urllib.error.URLError): return "could not connect: %s" % e.reason
    return str(e)

def start_wake_listener(wake):
    """Home Assistant can write a line to this add-on's input (the hassio.addon_stdin service). Any line means "check My Day now".
    The line's text is never used: a nudge can only make the relay look sooner, so it cannot be abused to change anything."""
    def listen():
        try:
            for _ in sys.stdin:
                wake.set()
        except Exception:
            pass
    if sys.stdin is not None and not sys.stdin.isatty():
        threading.Thread(target=listen, daemon=True).start()

def main(argv):
    cfg = load_env(); once = "--once" in argv; dry = "--dry-run" in argv
    if not cfg.get("HA_TOKEN") or (not dry and not cfg.get("RELAY_SECRET")):
        print("Missing HA_TOKEN%s. Put them in ~/.myday-relay.env (see the top of this file)." % ("" if dry else " or RELAY_SECRET"), file=sys.stderr); return 2
    results, fast = [], 0
    wake = threading.Event()
    if not once and not dry: start_wake_listener(wake)
    while True:
        failed = False
        try:
            _, cmds = cycle(cfg, send=not dry, results=results); results = []
            if cmds and not dry:
                results = [apply(cfg, c) for c in cmds]; fast = 12  # check every 5 s for a minute so the change shows up and the result is reported
                if once: cycle(cfg, results=results); results = []
        except Exception as e:
            failed = True; print(time.strftime("%H:%M:%S"), "problem:", explain(e), file=sys.stderr, flush=True)
        if once or dry: return 1 if failed else 0
        delay = 5 if fast and not failed else (min(cfg["INTERVAL"], 30) if failed else cfg["INTERVAL"])
        if wake.wait(delay):  # a nudge from My Day (through Home Assistant): look right now, then keep looking every 5 s for a minute
            wake.clear(); fast = 12; print(time.strftime("%H:%M:%S"), "woken by My Day", flush=True)
        else:
            fast = max(0, fast - 1)

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
