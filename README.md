# Routing files

Every Monday, and after every change to the files below, GitHub rebuilds the
routing and publishes it on the `release` branch.

| File | What it's for |
|---|---|
| `routing.json` | Which traffic goes where. Shared by every client. |
| `categories.txt` | Extra categories to add to, or remove from, the trimmed geofiles |
| `clients/happ/` | Happ's parts: template base, routing profile, panel response rule |
| `build.py` | Builds trimmed geofiles and Happ artifacts into `release/` |
| `.github/workflows/build.yml` | The schedule and steps GitHub runs |
| `panel/` | Weekly job for the panel box that makes Happ fetch the new files. Copied there by hand; GitHub never runs it. |

Published (`release` branch):

| File | Used by |
|---|---|
| `geosite.dat`, `geoip.dat` | Happ downloads them (link in the routing profile) |
| `happ/template.json` | Paste into the panel: Templates → Xray JSON → `RU Happ` |
| `happ/response-rule.json` | Paste into the panel: Response Rules |
| `contents.txt` | Kept categories and file sizes |
| `available.txt` | Every runetfreedom category you could add |

```
https://raw.githubusercontent.com/OWNER/REPO/release/geosite.dat
https://raw.githubusercontent.com/OWNER/REPO/release/geoip.dat
```

Local build test:

```sh
python3 -I build.py --url-base https://raw.githubusercontent.com/OWNER/REPO/release
```

Add `--xray /path/to/xray` to validate the generated Happ template with Xray itself.

Data: [runetfreedom/russia-v2ray-rules-dat](https://github.com/runetfreedom/russia-v2ray-rules-dat).
