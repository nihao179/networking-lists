#!/usr/bin/env python3
"""
Make phones download the current geofiles.

Raises LastUpdated in the Happ routing profile that one Remnawave response rule
sends in its "routing" header. Nothing else changes. Talks only to the panel
on this machine.

  happ-bump.py                  bump (what the weekly timer runs)
  happ-bump.py --dry-run        show what would change, write nothing
  happ-bump.py --restore FILE   put a saved copy of the response rules back

Settings (environment variables, all optional):
  PANEL_URL   default http://127.0.0.1:3000
  RULE_NAME   default "Happ RU"
  TOKEN_FILE  default $CREDENTIALS_DIRECTORY/token under systemd, else /etc/happ-bump/token
  BACKUP_DIR  default $STATE_DIRECTORY under systemd, else /var/lib/happ-bump
  KEEP        default 10 (backups to keep)
"""
import argparse, base64, copy, glob, json, os, sys, time, urllib.error, urllib.request

PANEL = os.environ.get("PANEL_URL", "http://127.0.0.1:3000").rstrip("/")
RULE = os.environ.get("RULE_NAME", "Happ RU")
TOKEN_FILE = os.environ.get("TOKEN_FILE") or os.path.join(
    os.environ.get("CREDENTIALS_DIRECTORY", "/etc/happ-bump"), "token")
BACKUP_DIR = os.environ.get("BACKUP_DIR") or os.environ.get("STATE_DIRECTORY") or "/var/lib/happ-bump"
KEEP = int(os.environ.get("KEEP", "10"))
ENDPOINT = "/api/subscription-settings/"   # as in Remnawave's API contract


def die(msg):
    sys.exit(f"ERROR: {msg}")


def api(method, body=None):
    """GET or PATCH the panel's subscription settings; returns the "response" object."""
    try:
        token = open(TOKEN_FILE).read().strip()
    except OSError as e:
        die(f"can't read the API token: {e}")
    req = urllib.request.Request(
        PANEL + ENDPOINT, method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                 "X-Forwarded-For": "127.0.0.1", "X-Forwarded-Proto": "https"})
    no_proxy = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # always straight to the panel
    for attempt in range(5):
        try:
            with no_proxy.open(req, timeout=30) as r:
                return json.load(r)["response"]
        except urllib.error.HTTPError as e:
            die(f"the panel answered {e.code} to {method} {ENDPOINT}: {e.read()[:300].decode(errors='replace')}")
        except (urllib.error.URLError, OSError) as e:
            if attempt == 4:
                die(f"can't reach the panel at {PANEL}: {e}")
            time.sleep(5)
        except (ValueError, KeyError, TypeError):
            die(f"unexpected answer from the panel to {method} {ENDPOINT}")


def routing_header(rules_cfg):
    """The "routing" header of the one rule named RULE (the dict itself, so it can be edited)."""
    if not isinstance(rules_cfg, dict) or not isinstance(rules_cfg.get("rules"), list):
        die("the panel has no response rules")
    rules = [r for r in rules_cfg["rules"] if r.get("name") == RULE]
    if len(rules) != 1:
        die(f'expected exactly one response rule named "{RULE}", found {len(rules)}')
    headers = [h for h in (rules[0].get("responseModifications") or {}).get("headers") or []
               if str(h.get("key", "")).lower() == "routing"]
    if len(headers) != 1:
        die(f'rule "{RULE}" should have exactly one "routing" header, found {len(headers)}')
    return headers[0]


def decode(value):
    """'happ://routing/onadd/<base64>' -> ('happ://routing/onadd/', profile dict)"""
    prefix, _, b64 = str(value).rpartition("/")
    if not prefix.startswith("happ://routing/"):
        die('the "routing" header is not a happ://routing/... link')
    try:
        profile = json.loads(base64.b64decode(b64 + "=" * (-len(b64) % 4), validate=True))
    except ValueError:
        die('can\'t decode the profile in the "routing" header')
    if not isinstance(profile, dict):
        die('the "routing" header doesn\'t hold a Happ profile')
    return prefix + "/", profile


def encode(prefix, profile):
    return prefix + base64.b64encode(
        json.dumps(profile, separators=(",", ":"), ensure_ascii=False).encode()).decode()


def stamp(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def when(ts):
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ts)) if ts else "never"


def _resolve_backup_dir():
    """Avoid creating a plain root-owned /var/lib/happ-bump before systemd sets up StateDirectory."""
    if (
        not os.environ.get("BACKUP_DIR")
        and not os.environ.get("STATE_DIRECTORY")
        and os.geteuid() == 0
        and os.path.isdir("/var/lib/private/happ-bump")
    ):
        return "/var/lib/private/happ-bump"
    return BACKUP_DIR


def backup(rules_cfg, prune=True):
    bdir = _resolve_backup_dir()
    os.makedirs(bdir, mode=0o700, exist_ok=True)
    path = os.path.join(bdir, time.strftime("rules-%Y%m%d-%H%M%S.json", time.gmtime()))
    with open(path, "w", encoding="utf-8") as f:
        json.dump(rules_cfg, f, indent=2, ensure_ascii=False)
    if prune:
        files = sorted(glob.glob(os.path.join(bdir, "rules-*.json")))
        stale = files[:-KEEP] if KEEP > 0 else files
        for old in stale:
            os.remove(old)
    return path


def bump(dry_run):
    settings = api("GET")
    rules_cfg = settings.get("responseRules")
    prefix, profile = decode(routing_header(rules_cfg)["value"])
    old = stamp(profile.get("LastUpdated"))
    new = max(int(time.time()), old + 1)
    print(f'Rule "{RULE}": LastUpdated {old} ({when(old)}) -> {new} ({when(new)})')
    print(f"Geofiles: {profile.get('Geositeurl')}, {profile.get('Geoipurl')}")
    if dry_run:
        print("Dry run: nothing written.")
        return
    if not settings.get("uuid"):
        die("the panel's subscription settings have no uuid")

    new_cfg = copy.deepcopy(rules_cfg)
    profile["LastUpdated"] = str(new)
    routing_header(new_cfg)["value"] = encode(prefix, profile)
    print("Backup:", backup(rules_cfg))
    api("PATCH", {"uuid": settings["uuid"], "responseRules": new_cfg})

    kept = decode(routing_header(api("GET").get("responseRules"))["value"])[1]
    if stamp(kept.get("LastUpdated")) != new:
        die("the panel didn't keep the new value; restore the backup above if anything looks wrong")
    print("Done: phones download the current geofiles on their next subscription update.")


def restore(path):
    try:
        with open(path) as f:
            rules_cfg = json.load(f)
    except (OSError, ValueError) as e:
        die(f"can't read {path}: {e}")
    if not isinstance(rules_cfg, dict) or not isinstance(rules_cfg.get("rules"), list):
        die(f"{path} is not a saved response rules config")
    settings = api("GET")
    if not settings.get("uuid"):
        die("the panel's subscription settings have no uuid")
    if settings.get("responseRules"):
        print("Backup of the current rules:", backup(settings["responseRules"], prune=False))
    api("PATCH", {"uuid": settings["uuid"], "responseRules": rules_cfg})
    after = api("GET").get("responseRules") or {}
    if len(after.get("rules") or []) != len(rules_cfg["rules"]):
        die("the panel didn't keep the restored response rules; check the panel and backup above")
    print(f"Restored {len(rules_cfg['rules'])} response rules from {path}")


def main():
    ap = argparse.ArgumentParser(description="Make Happ download the current geofiles.")
    ap.add_argument("--dry-run", action="store_true", help="show what would change, write nothing")
    ap.add_argument("--restore", metavar="FILE", help="put a saved copy of the response rules back")
    a = ap.parse_args()
    if a.restore:
        restore(a.restore)
    else:
        bump(a.dry_run)


if __name__ == "__main__":
    main()
