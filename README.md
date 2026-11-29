# Routing files

Every Monday, and after every change to the files below, GitHub rebuilds the
routing and publishes it on the `release` branch.

| File | What it's for |
|---|---|
| `routing.json` | Which traffic goes where. Shared by every client. |
| `categories.txt` | Extra categories to add to, or remove from, the trimmed geofiles |
| `clients/happ/` | Happ's parts: template base, routing profile, panel response rule |
| `build.py` | Builds everything into `release/` |
| `.github/workflows/build.yml` | The schedule and steps GitHub runs |

Published (`release` branch):

| File | Used by |
|---|---|
| `geosite.dat`, `geoip.dat` | Happ downloads them (link in the routing profile) |
| `happ/template.json` | Paste into the panel: Templates → Xray JSON → `RU Happ` |
| `happ/response-rule.json` | Paste into the panel: Response Rules |
| `contents.txt` | Categories in the trimmed files, with sizes |
| `available.txt` | Every runetfreedom category you could add |

```
https://raw.githubusercontent.com/OWNER/REPO/release/geosite.dat
https://raw.githubusercontent.com/OWNER/REPO/release/geoip.dat
```

Data: [runetfreedom/russia-v2ray-rules-dat](https://github.com/runetfreedom/russia-v2ray-rules-dat).
