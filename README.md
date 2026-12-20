# Routing files

Every Monday, and after every change to the files below, GitHub rebuilds the
routing and publishes it on the `release` branch.

| File | What it's for |
|---|---|
| `routing.json` | Which traffic goes where. Shared by every client. |
| `categories.txt` | Extra categories to add to, or remove from, the trimmed geofiles |
| `clients/happ/` | Happ's parts: template base, routing profile, panel response rule |
| `build.py` | Builds Happ + OpenWrt router artifacts into `release/` |
| `.github/workflows/build.yml` | The schedule and steps GitHub runs |
| `router/` | OpenWrt router inputs: `domains.txt`, `ips.txt` (IPs/CIDRs/ranges/ASNs), `exclude.txt`, `router-setup.sh`, `xray-sub`, `xray-router.init`, `xray-nft.init` |
| `panel/` | Weekly job for the panel box that makes Happ fetch the new files. Copied there by hand; GitHub never runs it. |

Published (`release` branch):

| File | Used by |
|---|---|
| `geosite.dat`, `geoip.dat` | Happ downloads them (link in the routing profile) |
| `happ/template.json` | Paste into the panel: Templates → Xray JSON → `RU Happ` |
| `happ/response-rule.json` | Paste into the panel: Response Rules |
| `router/xray-domains.conf` | OpenWrt `dnsmasq` (`conf-dir` drop-in with `server=` + `rebind-domain-ok=`) |
| `router/tunnel-v4.txt`, `router/tunnel-v6.txt` | OpenWrt `table inet xray` `@tunnel_v4` / `@tunnel_v6` sets (ASNs expanded via RIPEstat) |
| `router/exclude-v4.txt`, `router/exclude-v6.txt` | OpenWrt `table inet xray` `@exclude_v4` / `@exclude_v6` sets |
| `router/router-setup.sh`, `router/xray-sub`, `router/xray-router.init`, `router/xray-nft.init` | OpenWrt installer, manager & `apk`-safe init scripts (validated with `sh -n` + shebang check at build time) |
| `router/sha256sums.txt` (+ optional `sha256sums.txt.sig`) | SHA-256 checksums for all `release/router/` files (signed when `ROUTER_SIGN_KEY` secret is set) |
| `contents.txt` | Categories and router list counts |
| `available.txt` | Every runetfreedom category you could add |

```
https://raw.githubusercontent.com/OWNER/REPO/release/geosite.dat
https://raw.githubusercontent.com/OWNER/REPO/release/geoip.dat
https://raw.githubusercontent.com/OWNER/REPO/release/router/sha256sums.txt
```

Local router-only build test: `python3 -I build.py --router-only --url-base https://example.invalid/release`.

Safe OpenWrt install (never `curl | sh`): download `sha256sums.txt` and `router-setup.sh` to `/tmp/xray-install`, verify with `sha256sum -c` (and optional `usign -V`), run `sh -n router-setup.sh`, then execute `sh /tmp/xray-install/router-setup.sh --repo-url https://raw.githubusercontent.com/OWNER/REPO/release/router --lists-url https://raw.githubusercontent.com/OWNER/REPO/release/router`.

Data: [runetfreedom/russia-v2ray-rules-dat](https://github.com/runetfreedom/russia-v2ray-rules-dat).
