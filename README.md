# Routing files

On schedule, and after every change to the files below, GitHub rebuilds the
routing and publishes it on the `release` branch.

| File | What it's for |
|---|---|
| `routing.json` | Which traffic goes where. |
| `categories.txt` | Extra categories to add to, or remove from, the trimmed geofiles |
| `clients/happ/` | Happ's parts: template base, routing profile, response rule |
| `build.py` | Builds everything into `release/` |
| `.github/workflows/build.yml` | The schedule and steps GitHub runs |

Published (`release` branch):

| File | Used by |
|---|---|
| `geosite.dat`, `geoip.dat` | Happ downloads them (link in the routing profile) |
| `happ/template.json` | Paste into the panel: Templates |
| `happ/response-rule.json` | Paste into the panel: Response Rules |
| `contents.txt` | Categories in the trimmed files, with sizes |
| `available.txt` | Every runetfreedom category you could add |

```
https://raw.githubusercontent.com/nihao179/networking-lists/release/geosite.dat
https://raw.githubusercontent.com/nihao179/networking-lists/release/geoip.dat
```

Data: [runetfreedom/russia-v2ray-rules-dat](https://github.com/runetfreedom/russia-v2ray-rules-dat).
