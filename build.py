#!/usr/bin/env python3
"""
Build everything Happ needs from routing.json.

  1. Downloads runetfreedom's geosite.dat and geoip.dat and keeps only the
     categories in use: those in routing.json, plus/minus categories.txt.
  2. Writes the Happ template for the Remnawave panel (clients/happ/base.json
     with the routing added).
  3. Writes the Remnawave response rule whose "routing" header sends Happ to
     the trimmed files.
  4. With --xray, checks the template with the trimmed files using Xray itself.

Everything goes to release/, which the workflow publishes on the "release" branch.

  python3 build.py --url-base https://raw.githubusercontent.com/USER/REPO/release [--xray PATH]
"""
import argparse, base64, hashlib, json, os, subprocess, sys, tempfile, time, urllib.request

UPSTREAM = "https://raw.githubusercontent.com/runetfreedom/russia-v2ray-rules-dat/release/"
HERE = os.path.dirname(os.path.abspath(__file__))
KINDS = ("geosite", "geoip")


def die(msg):
    sys.exit(f"ERROR: {msg}")


def load_json(name):
    try:
        with open(os.path.join(HERE, name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        die(f"{name}: {e}")


def save(path, data):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    if isinstance(data, bytes):
        with open(path, "wb") as f:
            f.write(data)
    else:
        with open(path, "w", encoding="utf-8") as f:
            f.write(data)


# ---------- categories ----------

def category(entry):
    """'geosite:google@cn' -> ('geosite', 'google'), 'geoip:!ru' -> ('geoip', 'ru'), 'domain:ru' -> None"""
    if isinstance(entry, str):
        kind, sep, rest = entry.partition(":")
        if sep and kind in KINDS:
            cat = rest.lstrip("!").split("@")[0].lower()
            if cat:
                return kind, cat
    return None


def used(obj):
    """Every category mentioned anywhere in a JSON object."""
    if isinstance(obj, dict):
        return set().union(*map(used, obj.values()))
    if isinstance(obj, list):
        return set().union(*map(used, obj))
    c = category(obj)
    return {c} if c else set()


def read_overrides():
    add, drop = set(), set()
    path = os.path.join(HERE, "categories.txt")
    if not os.path.exists(path):
        return add, drop
    for n, line in enumerate(open(path, encoding="utf-8"), 1):
        line = line.split("#")[0].strip()
        if not line:
            continue
        c = category(line[1:].strip())
        if line[0] not in "+-" or not c:
            die(f"categories.txt line {n}: {line!r} should look like +geosite:NAME or -geoip:NAME")
        (add if line[0] == "+" else drop).add(c)
    if add & drop:
        die("categories.txt adds and removes the same category: " + names(add & drop))
    return add, drop


def remove(routing, drop):
    """Take dropped categories out of the rules. A rule whose list ends up empty
    can no longer match anything, so the whole rule goes."""
    rules = []
    for rule in routing["rules"]:
        rule, dead = dict(rule), False
        for key, value in rule.items():
            if isinstance(value, list) and value:
                rule[key] = [e for e in value if category(e) not in drop]
                dead = dead or not rule[key]
        if dead:
            print(f"  rule {rule.get('ruleTag', '(no ruleTag)')} removed: all its categories are excluded")
        else:
            rules.append(rule)
    return {**routing, "rules": rules}


def names(cats):
    return ", ".join(f"{k}:{c}" for k, c in sorted(cats))


# ---------- .dat files ----------

def fetch(url):
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=300) as r:
                return r.read()
        except OSError as e:
            if attempt == 2:
                die(f"download failed: {url}: {e}")
            time.sleep(20)


def download(source, name):
    """runetfreedom rebuilds every few hours; a download that races a rebuild fails the checksum, so retry."""
    for attempt in range(3):
        data = fetch(source + name)
        parts = fetch(source + name + ".sha256sum").split()
        if parts and hashlib.sha256(data).hexdigest() == parts[0].decode():
            return data
        time.sleep(30)
    die(f"{name}: checksum doesn't match runetfreedom's {name}.sha256sum")


def varint(b, i):
    n = shift = 0
    while True:
        byte = b[i]; i += 1
        n |= (byte & 0x7F) << shift; shift += 7
        if byte < 0x80:
            return n, i


def entries(data):
    """A .dat file is a list of categories; each starts with its name. Yields (name, raw bytes)."""
    i = 0
    while i < len(data):
        start = i
        if data[i] != 0x0A:
            die("unexpected .dat layout")
        size, i = varint(data, i + 1)
        body, i = data[i:i + size], i + size
        if body[:1] != b"\x0a":
            die("unexpected .dat layout")
        n, j = varint(body, 1)
        yield body[j:j + n].decode().lower(), data[start:i]


# ---------- main ----------

def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--url-base", required=True, help="where the release branch is served from")
    ap.add_argument("--xray", help="path to an xray binary; checks the template with the new files")
    ap.add_argument("--source", default=UPSTREAM, help="where to download runetfreedom's files from")
    ap.add_argument("--out", default=os.path.join(HERE, "release"))
    a = ap.parse_args()
    url_base = a.url_base.rstrip("/")

    routing = load_json("routing.json")
    routing = routing.get("routing", routing)          # accept {"routing": {...}} too
    if not isinstance(routing.get("rules"), list):
        die('routing.json has no "rules" list')
    base = load_json("clients/happ/base.json")
    add, drop = read_overrides()

    routing = remove(routing, drop)
    template = {**base, "routing": routing}
    outbounds = {o.get("tag") for o in template.get("outbounds", [])} | {"proxy"}   # Remnawave adds "proxy"
    unknown = sorted({r["outboundTag"] for r in routing["rules"] if r.get("outboundTag", "proxy") not in outbounds})
    if unknown:
        die(f"routing.json sends traffic to {', '.join(unknown)}, but clients/happ/base.json has no outbound with that tag")
    still = used(template) & drop
    if still:
        die(f"{names(still)} excluded in categories.txt but still used in clients/happ/base.json")
    in_template = used(template)
    keep = in_template | add

    sizes, kept_bytes, summary = {}, 0, []
    for kind in KINDS:
        name = kind + ".dat"
        full = download(a.source, name)
        out, found = bytearray(), {}
        for cat, raw in entries(full):
            sizes[kind, cat] = len(raw)
            if (kind, cat) in keep:
                out += raw
                found[cat] = len(raw)
        missing = {c for k, c in keep if k == kind} - set(found)
        if missing:
            die(f"not in runetfreedom's {name}: {', '.join(sorted(missing))} "
                "(a typo? available.txt on the release branch lists every category)")
        save(os.path.join(a.out, name), bytes(out))
        kept_bytes += len(out)
        print(f"{name}: {len(full) / 1e6:.1f} MB -> {len(out) / 1e6:.2f} MB")
        summary.append(f"{name}: {len(out) / 1e6:.2f} MB (full file {len(full) / 1e6:.1f} MB), "
                       f"sha256 {hashlib.sha256(out).hexdigest()}")
        summary += [f"  {kind}:{c:<32} {s / 1e6:7.3f} MB" + ("" if (kind, c) in in_template else "   (from categories.txt)")
                    for c, s in sorted(found.items())]

    # Happ: template for the panel, and the response rule with the routing link
    save(os.path.join(a.out, "happ/template.json"), json.dumps(template, indent=2, ensure_ascii=False) + "\n")
    profile = load_json("clients/happ/profile.json")
    profile.update(Geoipurl=f"{url_base}/geoip.dat", Geositeurl=f"{url_base}/geosite.dat",
                   LastUpdated=str(int(time.time())))
    link = "happ://routing/onadd/" + base64.b64encode(
        json.dumps(profile, separators=(",", ":"), ensure_ascii=False).encode()).decode()
    rule = load_json("clients/happ/response-rule.json")
    headers = rule.setdefault("responseModifications", {}).setdefault("headers", [])
    headers[:] = [h for h in headers if h.get("key", "").lower() != "routing"] + [{"key": "routing", "value": link}]
    save(os.path.join(a.out, "happ/response-rule.json"), json.dumps(rule, indent=2, ensure_ascii=False) + "\n")

    # What's inside, and what else could be
    stamp = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    save(os.path.join(a.out, "contents.txt"),
         f"Built {stamp}, {kept_bytes / 1e6:.2f} MB in total\n\n" + "\n".join(summary) + "\n")
    save(os.path.join(a.out, "available.txt"),
         f"Every category in runetfreedom's files on {stamp}. * = in the trimmed files.\n"
         "Add one with a +geosite:NAME or +geoip:NAME line in categories.txt.\n\n"
         + "\n".join(f"{'*' if (k, c) in keep else ' '} {k}:{c:<45} {s / 1e6:8.3f} MB"
                     for (k, c), s in sorted(sizes.items())) + "\n")

    if a.xray:
        xray_test(a.xray, template, a.out)
    print(f"Kept: {names(keep)}")


def xray_test(xray, template, assets):
    """Remnawave adds the real "proxy" outbound; a stand-in is enough for the check."""
    config = json.loads(json.dumps(template))
    if not any(o.get("tag") == "proxy" for o in config.get("outbounds", [])):
        config["outbounds"] = [{"tag": "proxy", "protocol": "freedom"}] + config.get("outbounds", [])
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "config.json")
        save(path, json.dumps(config))
        r = subprocess.run([xray, "run", "-test", "-c", path], capture_output=True, text=True,
                           env={**os.environ, "XRAY_LOCATION_ASSET": assets})
    out = r.stdout + r.stderr
    if r.returncode != 0 or "Configuration OK" not in out:
        die("Xray rejected the Happ template:\n" + out[-2000:])
    print("Xray check: Configuration OK")


if __name__ == "__main__":
    main()
