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
import argparse, base64, hashlib, ipaddress, json, os, re, shutil, subprocess, sys, tempfile, time, urllib.request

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


# ---------- router lists ----------

DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
ASN_RE = re.compile(r"^AS(\d+)$", re.IGNORECASE)

RESERVED_V4 = tuple(ipaddress.IPv4Network(c) for c in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
    "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24",
    "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24",
    "224.0.0.0/4", "240.0.0.0/4",
))

RESERVED_V6 = tuple(ipaddress.IPv6Network(c) for c in (
    "::/128", "::1/128", "::ffff:0:0/96", "64:ff9b::/96", "100::/64",
    "2001:db8::/32", "fc00::/7", "fe80::/10", "ff00::/8",
))


def read_domains(path):
    """Parse and strictly validate router/domains.txt."""
    if not os.path.exists(path):
        return []
    domains = set()
    with open(path, encoding="utf-8") as f:
        for n, raw in enumerate(f, 1):
            line = raw.split("#", 1)[0].strip().lower()
            if not line:
                continue
            if not DOMAIN_RE.match(line) or len(line) > 253:
                die(f"{path}:{n}: invalid domain {line!r}")
            domains.add(line)
    return sorted(domains)


def fetch_asn_prefixes(asn_num, asn_cache, source_label):
    """Fetch announced prefixes for AS<N> from RIPEstat, with per-ASN JSON cache fallback."""
    url = f"https://stat.ripe.net/data/announced-prefixes/data.json?resource=AS{asn_num}"
    cache_path = os.path.join(asn_cache, f"AS{asn_num}.json")
    data = None
    last_err = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "routing-repo-build/1.0"})
            with urllib.request.urlopen(req, timeout=30) as r:
                payload = json.loads(r.read().decode("utf-8"))
            prefixes = payload.get("data", {}).get("prefixes")
            if isinstance(prefixes, list) and prefixes:
                data = payload
                save(cache_path, json.dumps(payload, indent=2) + "\n")
                break
            last_err = "empty prefixes list in RIPEstat response"
        except (OSError, ValueError) as e:
            last_err = str(e)
        if attempt < 2:
            time.sleep(2 * (attempt + 1))

    if data is None:
        if os.path.exists(cache_path):
            print(f"WARNING: {source_label}: RIPEstat failed for AS{asn_num} ({last_err}); using cached {cache_path}",
                  file=sys.stderr)
            with open(cache_path, encoding="utf-8") as f:
                data = json.load(f)
        else:
            die(f"{source_label}: RIPEstat failed for AS{asn_num} ({last_err}) and no cache at {cache_path}")

    nets = []
    for item in data.get("data", {}).get("prefixes", []):
        p = item.get("prefix")
        if not p:
            continue
        try:
            nets.append(ipaddress.ip_network(p, strict=True))
        except ValueError as e:
            die(f"{source_label}: AS{asn_num} returned invalid prefix {p!r}: {e}")
    return nets


def check_prefix_sane(net, label):
    """Refuse broken / overly broad prefixes (0.0.0.0/0, ::/0, < /8 v4, < /16 v6)."""
    if net.version == 4 and net.prefixlen < 8:
        die(f"{label}: prefix {net} is too broad (IPv4 prefixlen < 8)")
    if net.version == 6 and net.prefixlen < 16:
        die(f"{label}: prefix {net} is too broad (IPv6 prefixlen < 16)")


def strip_reserved(nets, reserved):
    """Exclude reserved/private/multicast/FakeDNS ranges from a list of IPv4 or IPv6 networks."""
    current = list(nets)
    for bad in reserved:
        nxt = []
        for net in current:
            if not net.overlaps(bad):
                nxt.append(net)
            elif bad.supernet_of(net) or net == bad:
                continue
            else:
                nxt.extend(net.address_exclude(bad))
        current = nxt
    return current


def parse_ip_list(path, asn_cache, strip_private=True):
    """Parse ips.txt or exclude.txt (IP, CIDR, start-end range, ASN) into collapsed (v4, v6) lists."""
    if not os.path.exists(path):
        return [], [], {}
    v4, v6, asn_counts = [], [], {}
    with open(path, encoding="utf-8") as f:
        for n, raw in enumerate(f, 1):
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            label = f"{path}:{n}"
            m = ASN_RE.match(line)
            if m:
                asn_num = int(m.group(1))
                if not (1 <= asn_num <= 4294967295):
                    die(f"{label}: ASN out of range: {line!r}")
                nets = fetch_asn_prefixes(asn_num, asn_cache, label)
                asn_counts[f"AS{asn_num}"] = len(nets)
                for net in nets:
                    check_prefix_sane(net, f"{label} (AS{asn_num})")
                    (v4 if net.version == 4 else v6).append(net)
                continue
            if "-" in line:
                parts = [p.strip() for p in line.split("-")]
                if len(parts) != 2 or not parts[0] or not parts[1]:
                    die(f"{label}: invalid IP range {line!r}")
                try:
                    start = ipaddress.ip_address(parts[0])
                    end = ipaddress.ip_address(parts[1])
                except ValueError as e:
                    die(f"{label}: invalid IP range {line!r}: {e}")
                if start.version != end.version:
                    die(f"{label}: mixed IPv4/IPv6 range {line!r}")
                if start > end:
                    die(f"{label}: reversed IP range {line!r}")
                for net in ipaddress.summarize_address_range(start, end):
                    check_prefix_sane(net, label)
                    (v4 if net.version == 4 else v6).append(net)
                continue
            if "/" in line:
                try:
                    net = ipaddress.ip_network(line, strict=True)
                except ValueError as e:
                    die(f"{label}: invalid CIDR {line!r}: {e}")
                check_prefix_sane(net, label)
                (v4 if net.version == 4 else v6).append(net)
                continue
            try:
                addr = ipaddress.ip_address(line)
            except ValueError as e:
                die(f"{label}: invalid IP/CIDR/range/ASN {line!r}: {e}")
            net = ipaddress.ip_network(addr)
            (v4 if net.version == 4 else v6).append(net)

    if strip_private:
        v4 = strip_reserved(v4, RESERVED_V4)
        v6 = strip_reserved(v6, RESERVED_V6)
    v4 = list(ipaddress.collapse_addresses(v4))
    v6 = list(ipaddress.collapse_addresses(v6))
    return v4, v6, asn_counts


ROUTER_SCRIPTS = (
    ("router-setup.sh", "#!/bin/sh"),
    ("xray-sub", "#!/bin/sh"),
    ("xray-router.init", "#!/bin/sh /etc/rc.common"),
    ("xray-nft.init", "#!/bin/sh /etc/rc.common"),
)


def verify_shell_script(path, expected_shebang):
    """Fail-closed check: non-empty, expected shebang, and passes `sh -n`."""
    try:
        with open(path, encoding="utf-8") as f:
            content = f.read()
    except OSError as e:
        die(f"{path}: {e}")
    if not content.strip():
        die(f"{path}: script is empty")
    first_line = content.splitlines()[0].strip()
    if first_line != expected_shebang:
        die(f"{path}: expected shebang {expected_shebang!r}, got {first_line!r}")
    r = subprocess.run(["sh", "-n", path], capture_output=True, text=True)
    if r.returncode != 0:
        die(f"{path}: sh -n syntax check failed:\n{(r.stdout + r.stderr).strip()}")


def build_router(out_dir, asn_cache, router_dns):
    """Compile router/ source lists into release/router/ ready-to-go files + sha256sums.txt."""
    router_src = os.path.join(HERE, "router")
    router_out = os.path.join(out_dir, "router")
    os.makedirs(router_out, exist_ok=True)

    domains = read_domains(os.path.join(router_src, "domains.txt"))
    conf_lines = ["# Generated by build.py — do not edit on router\n"]
    for d in domains:
        conf_lines.append(f"server=/{d}/{router_dns}\n")
        conf_lines.append(f"rebind-domain-ok=/{d}/\n")
    save(os.path.join(router_out, "xray-domains.conf"), "".join(conf_lines))

    tun_v4, tun_v6, tun_asns = parse_ip_list(os.path.join(router_src, "ips.txt"), asn_cache, strip_private=True)
    exc_v4, exc_v6, exc_asns = parse_ip_list(os.path.join(router_src, "exclude.txt"), asn_cache, strip_private=False)

    save(os.path.join(router_out, "tunnel-v4.txt"), "".join(f"{n}\n" for n in tun_v4))
    save(os.path.join(router_out, "tunnel-v6.txt"), "".join(f"{n}\n" for n in tun_v6))
    save(os.path.join(router_out, "exclude-v4.txt"), "".join(f"{n}\n" for n in exc_v4))
    save(os.path.join(router_out, "exclude-v6.txt"), "".join(f"{n}\n" for n in exc_v6))

    scripts_published = 0
    for script_name, shebang in ROUTER_SCRIPTS:
        src = os.path.join(router_src, script_name)
        if os.path.exists(src):
            verify_shell_script(src, shebang)
            dst = os.path.join(router_out, script_name)
            shutil.copy2(src, dst)
            os.chmod(dst, 0o755)
            scripts_published += 1

    sums = []
    for fname in sorted(os.listdir(router_out)):
        if fname in ("sha256sums.txt", "sha256sums.txt.sig", "contents.txt"):
            continue
        fpath = os.path.join(router_out, fname)
        if not os.path.isfile(fpath):
            continue
        with open(fpath, "rb") as f:
            digest = hashlib.sha256(f.read()).hexdigest()
        sums.append(f"{digest}  {fname}\n")
    save(os.path.join(router_out, "sha256sums.txt"), "".join(sums))

    asn_note = ""
    all_asns = {**tun_asns, **exc_asns}
    if all_asns:
        asn_note = " (ASNs: " + ", ".join(f"{k}={v}" for k, v in sorted(all_asns.items())) + ")"
    summary = (
        f"router: {len(domains)} domains, "
        f"tunnel {len(tun_v4)} v4 / {len(tun_v6)} v6, "
        f"exclude {len(exc_v4)} v4 / {len(exc_v6)} v6, "
        f"{scripts_published} scripts{asn_note}"
    )
    print(summary)
    return summary


# ---------- main ----------

def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--url-base", required=True, help="where the release branch is served from")
    ap.add_argument("--xray", help="path to an xray binary; checks the template with the new files")
    ap.add_argument("--source", default=UPSTREAM, help="where to download runetfreedom's files from")
    ap.add_argument("--out", default=os.path.join(HERE, "release"))
    ap.add_argument("--asn-cache", default=os.path.join(HERE, ".asn-cache"),
                    help="directory for cached RIPEstat ASN JSON responses")
    ap.add_argument("--router-dns", default="127.0.0.1#5353",
                    help="dnsmasq upstream target for router/domains.txt")
    ap.add_argument("--router-only", action="store_true",
                    help="only build release/router/ lists (skip geoip/geosite .dat downloads)")
    a = ap.parse_args()
    url_base = a.url_base.rstrip("/")

    router_summary = build_router(a.out, a.asn_cache, a.router_dns)
    if a.router_only:
        stamp = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
        save(os.path.join(a.out, "router/contents.txt"), f"Built {stamp}\n{router_summary}\n")
        return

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
         f"Built {stamp}, {kept_bytes / 1e6:.2f} MB in total\n\n" + "\n".join(summary) + "\n\n" + router_summary + "\n")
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
