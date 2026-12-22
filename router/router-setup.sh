#!/bin/sh
# router-setup.sh — Idempotent OpenWrt 25.12.6 setup for xray-sub + nftables TPROXY + DoH.
#
# Modes:
#   lan-only         (default) Single dnsmasq on br-lan; no guest interface/zone
#   guest-plain-dns  br-guest (192.168.2.0/24) isolated -> wan; DHCP Option 6 external DNS
#   guest-doh        br-guest isolated -> wan; second isolated dnsmasq + DoH (no FakeDNS)
#
# Usage:
#   sh router-setup.sh [--mode MODE] [--guest-dns 1.1.1.3,1.0.0.3]
#                      [--repo-url URL] [--pubkey FILE] [--allow-insecure-http]
#                      [--sub-url URL] [--lists-url URL] [--auto-update 0|1]
#                      [--skip-packages]

set -eu

MODE="lan-only"
GUEST_DNS="1.1.1.3,1.0.0.3"
REPO_URL=""
PUBKEY_ARG=""
ALLOW_INSECURE_HTTP=0
SUB_URL=""
LISTS_URL=""
AUTO_UPDATE=""
SKIP_PACKAGES=0

SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
TMP=

log() { echo "router-setup: $*" >&2; }
die() { log "error: $*"; exit 1; }

while [ "$#" -gt 0 ]; do
	case "$1" in
	--mode) MODE=${2:?missing --mode value}; shift 2 ;;
	--guest-dns) GUEST_DNS=${2:?missing --guest-dns value}; shift 2 ;;
	--repo-url) REPO_URL=${2:?missing --repo-url value}; shift 2 ;;
	--pubkey) PUBKEY_ARG=${2:?missing --pubkey value}; shift 2 ;;
	--allow-insecure-http) ALLOW_INSECURE_HTTP=1; shift ;;
	--sub-url) SUB_URL=${2:?missing --sub-url value}; shift 2 ;;
	--lists-url) LISTS_URL=${2:?missing --lists-url value}; shift 2 ;;
	--auto-update) AUTO_UPDATE=${2:?missing --auto-update value}; shift 2 ;;
	--skip-packages) SKIP_PACKAGES=1; shift ;;
	-h|--help) sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
	*) die "unknown argument: $1" ;;
	esac
done

case "$MODE" in
lan-only|guest-plain-dns|guest-doh) ;;
*) die "invalid --mode '$MODE' (expected lan-only, guest-plain-dns, or guest-doh)" ;;
esac

[ "$(id -u)" -eq 0 ] || die "must be run as root"
[ -f /etc/openwrt_release ] || die "/etc/openwrt_release not found — refusing to run on non-OpenWrt host"

TMP=$(mktemp -d /tmp/router-setup.XXXXXX)
chmod 700 "$TMP"
trap 'rm -rf "$TMP"' EXIT

check_url_scheme() {
	url=$1
	case "$url" in
	https://*) return 0 ;;
	http://*)
		[ "$ALLOW_INSECURE_HTTP" = 1 ] && return 0
		die "refusing insecure http:// URL ($url); use https:// or pass --allow-insecure-http"
		;;
	*) die "unsupported URL scheme: $url" ;;
	esac
}

curl_fetch() {
	out=$1 url=$2
	check_url_scheme "$url"
	if [ "$ALLOW_INSECURE_HTTP" = 1 ]; then
		curl -fsSL --proto '=https,http' --connect-timeout 10 --max-time 60 -o "$out" "$url"
	else
		curl -fsSL --proto '=https' --tlsv1.2 --connect-timeout 10 --max-time 60 -o "$out" "$url"
	fi
}

verify_script_file() {
	fpath=$1 fname=$2
	[ -s "$fpath" ] || die "$fname is empty"
	case "$fname" in
	xray-sub|xray-sub.sh)
		head -n 1 "$fpath" | grep -qx '#!/bin/sh' || die "$fname missing #!/bin/sh shebang"
		grep -q '^# xray-sub ' "$fpath" || die "$fname missing # xray-sub header"
		;;
	*.init)
		head -n 1 "$fpath" | grep -qx '#!/bin/sh /etc/rc.common' || die "$fname missing #!/bin/sh /etc/rc.common shebang"
		;;
	esac
	sh -n "$fpath" || die "$fname failed sh -n syntax check"
}

atomic_install() {
	src=$1 dst=$2 mode=${3:-755}
	cp "$src" "$dst.new"
	chmod "$mode" "$dst.new"
	mv "$dst.new" "$dst"
}

if [ "$SKIP_PACKAGES" = 0 ]; then
	log "installing required packages via apk"
	apk update
	apk add curl jq xray-core kmod-nft-tproxy https-dns-proxy ca-bundle
fi

# 1. Stage & verify apk-safe scripts and init services before installing anything
LOCAL_SUB=""
[ -f "$SCRIPT_DIR/xray-sub.sh" ] && LOCAL_SUB="$SCRIPT_DIR/xray-sub.sh"
[ -z "$LOCAL_SUB" ] && [ -f "$SCRIPT_DIR/xray-sub" ] && LOCAL_SUB="$SCRIPT_DIR/xray-sub"

FETCH_URL=${REPO_URL:-}
if [ -z "$FETCH_URL" ]; then
	if [ -z "$LOCAL_SUB" ] || [ ! -f "$SCRIPT_DIR/xray-router.init" ] || [ ! -f "$SCRIPT_DIR/xray-nft.init" ]; then
		[ -n "$LISTS_URL" ] && FETCH_URL="$LISTS_URL"
	fi
fi

ACTIVE_PUBKEY=""
if [ -n "$PUBKEY_ARG" ]; then
	[ -s "$PUBKEY_ARG" ] || die "--pubkey file not found or empty: $PUBKEY_ARG"
	ACTIVE_PUBKEY="$PUBKEY_ARG"
elif [ -s /etc/xray-sub/usign.pub ]; then
	ACTIVE_PUBKEY=/etc/xray-sub/usign.pub
fi

if [ -n "$FETCH_URL" ]; then
	base=${FETCH_URL%/}
	check_url_scheme "$base/sha256sums.txt"
	log "fetching & verifying router scripts from $base"
	curl_fetch "$TMP/sha256sums.txt" "$base/sha256sums.txt" || die "failed to fetch $base/sha256sums.txt"
	[ -s "$TMP/sha256sums.txt" ] || die "empty sha256sums.txt from $base"
	awk '
		/^[[:space:]]*$/ { next }
		!/^[0-9a-f]{64}  [A-Za-z0-9._-]+$/ { exit 1 }
	' "$TMP/sha256sums.txt" || die "sha256sums.txt failed format check"

	if [ -n "$ACTIVE_PUBKEY" ]; then
		command -v usign >/dev/null 2>&1 || die "usign not found but pubkey verification requested"
		curl_fetch "$TMP/sha256sums.txt.sig" "$base/sha256sums.txt.sig" || die "failed to fetch $base/sha256sums.txt.sig"
		usign -V -q -p "$ACTIVE_PUBKEY" -m "$TMP/sha256sums.txt" -x "$TMP/sha256sums.txt.sig" \
			|| die "usign signature verification FAILED for sha256sums.txt"
		log "usign signature verified OK"
	fi

	for fname in xray-sub xray-router.init xray-nft.init; do
		want=$(awk -v f="$fname" '$2 == f { print $1; exit }' "$TMP/sha256sums.txt")
		[ -n "$want" ] || die "no checksum for $fname in sha256sums.txt"
		curl_fetch "$TMP/$fname" "$base/$fname" || die "failed to fetch $base/$fname"
		got=$(sha256sum "$TMP/$fname" | awk '{ print $1 }')
		[ "$got" = "$want" ] || die "SHA-256 mismatch for $fname (got $got, want $want)"
		verify_script_file "$TMP/$fname" "$fname"
	done

	STAGE_SUB="$TMP/xray-sub"
	STAGE_ROUTER_INIT="$TMP/xray-router.init"
	STAGE_NFT_INIT="$TMP/xray-nft.init"
else
	[ -n "$LOCAL_SUB" ] || die "xray-sub not found locally and no --repo-url/--lists-url provided"
	[ -f "$SCRIPT_DIR/xray-router.init" ] || die "xray-router.init not found locally and no --repo-url/--lists-url provided"
	[ -f "$SCRIPT_DIR/xray-nft.init" ] || die "xray-nft.init not found locally and no --repo-url/--lists-url provided"
	verify_script_file "$LOCAL_SUB" "xray-sub"
	verify_script_file "$SCRIPT_DIR/xray-router.init" "xray-router.init"
	verify_script_file "$SCRIPT_DIR/xray-nft.init" "xray-nft.init"
	STAGE_SUB="$LOCAL_SUB"
	STAGE_ROUTER_INIT="$SCRIPT_DIR/xray-router.init"
	STAGE_NFT_INIT="$SCRIPT_DIR/xray-nft.init"
fi

atomic_install "$STAGE_SUB" /usr/bin/xray-sub 755
atomic_install "$STAGE_ROUTER_INIT" /etc/init.d/xray-router 755
atomic_install "$STAGE_NFT_INIT" /etc/init.d/xray-nft 755

if [ -x /etc/init.d/xray ]; then
	/etc/init.d/xray stop 2>/dev/null || true
	/etc/init.d/xray disable 2>/dev/null || true
fi
/etc/init.d/xray-router enable
/etc/init.d/xray-nft enable

# 2. Directories & /etc/xray-sub/env (0600)
mkdir -p /etc/xray /etc/xray-sub/servers /etc/xray-sub/lists /etc/dnsmasq.d /etc/dnsmasq.guest.d
chmod 700 /etc/xray-sub /etc/xray-sub/servers
chmod 755 /etc/xray /etc/xray-sub/lists /etc/dnsmasq.d /etc/dnsmasq.guest.d

for f in /etc/xray-sub/env /etc/xray-sub/hwid /etc/xray-sub/selected /etc/xray-sub/servers.tsv /etc/xray-sub/servers/*.json; do
	[ -f "$f" ] && chmod 600 "$f"
done

if [ -n "$PUBKEY_ARG" ]; then
	atomic_install "$PUBKEY_ARG" /etc/xray-sub/usign.pub 644
fi

ENV_FILE=/etc/xray-sub/env
if [ ! -f "$ENV_FILE" ]; then
	cat >"$ENV_FILE" <<'EOF'
SUB_URL=
UA=xray-router
PROXY=192.168.1.1:3080
MARK=2
LISTS_BASE_URL=
AUTO_UPDATE=0
ALLOW_INSECURE_HTTP=0
LAN_IF=br-lan
TPROXY_PORT=1083
TPROXY_MARK=1
DNSMASQ_CONF=/etc/dnsmasq.d/xray-domains.conf
EOF
fi
chmod 600 "$ENV_FILE"

set_env_var() {
	key=$1 val=$2
	[ -n "$val" ] || return 0
	awk -v k="$key" -v v="$val" '
		BEGIN { done = 0 }
		$0 ~ "^" k "=" { print k "=" v; done = 1; next }
		{ print }
		END { if (!done) print k "=" v }
	' "$ENV_FILE" >"$ENV_FILE.new"
	chmod 600 "$ENV_FILE.new"
	mv "$ENV_FILE.new" "$ENV_FILE"
}

set_env_default() {
	key=$1 val=$2
	grep -q "^${key}=" "$ENV_FILE" && return 0
	printf '%s=%s\n' "$key" "$val" >>"$ENV_FILE"
	chmod 600 "$ENV_FILE"
}

set_env_default SUB_URL ""
set_env_default UA "xray-router"
set_env_default PROXY "192.168.1.1:3080"
set_env_default MARK "2"
set_env_default LISTS_BASE_URL ""
set_env_default AUTO_UPDATE "0"
set_env_default ALLOW_INSECURE_HTTP "0"
set_env_default LAN_IF "br-lan"
set_env_default TPROXY_PORT "1083"
set_env_default TPROXY_MARK "1"
set_env_default DNSMASQ_CONF "/etc/dnsmasq.d/xray-domains.conf"

# Migrate legacy SERVICE=/etc/init.d/xray -> /etc/init.d/xray-router
if grep -Eq "^SERVICE=['\"]?/etc/init\.d/xray['\"]?$" "$ENV_FILE"; then
	log "migrating SERVICE=/etc/init.d/xray -> /etc/init.d/xray-router in $ENV_FILE"
	set_env_var SERVICE /etc/init.d/xray-router
fi

cur_proxy=$(awk -F= '$1 == "PROXY" { sub(/^[^=]*=/, ""); gsub(/^["'\'']|["'\'']$/, ""); print; exit }' "$ENV_FILE")
if [ -z "$cur_proxy" ]; then
	set_env_var PROXY "192.168.1.1:3080"
elif [ "$cur_proxy" = "192.168.1.1:1080" ]; then
	log "warning: PROXY is set to 192.168.1.1:1080 in $ENV_FILE (current router-template.json uses 192.168.1.1:3080)"
fi

set_env_var SUB_URL "$SUB_URL"
set_env_var LISTS_BASE_URL "$LISTS_URL"
set_env_var AUTO_UPDATE "$AUTO_UPDATE"
if [ "$ALLOW_INSECURE_HTTP" = 1 ]; then
	case "$LISTS_URL" in
	http://*) set_env_var ALLOW_INSECURE_HTTP 1 ;;
	esac
fi
if [ -n "$PUBKEY_ARG" ]; then
	set_env_var USIGN_PUBKEY /etc/xray-sub/usign.pub
fi

# 3. Network: dual-stack TPROXY policy routing (table 100, mark 1)
remove_legacy_tproxy_routes() {
	r_idx=0
	while uci -q get "network.@route[$r_idx]" >/dev/null 2>&1; do
		r_tbl=$(uci -q get "network.@route[$r_idx].table" || true)
		r_tgt=$(uci -q get "network.@route[$r_idx].target" || true)
		r_typ=$(uci -q get "network.@route[$r_idx].type" || true)
		if [ "$r_tbl" = "100" ] && [ "$r_tgt" = "0.0.0.0/0" ] && [ "$r_typ" = "local" ]; then
			uci delete "network.@route[$r_idx]"
			continue
		fi
		r_idx=$((r_idx + 1))
	done

	r_idx=0
	while uci -q get "network.@rule[$r_idx]" >/dev/null 2>&1; do
		r_lkp=$(uci -q get "network.@rule[$r_idx].lookup" || true)
		r_mrk=$(uci -q get "network.@rule[$r_idx].mark" || true)
		if [ "$r_lkp" = "100" ] && [ "$r_mrk" = "1" ]; then
			uci delete "network.@rule[$r_idx]"
			continue
		fi
		r_idx=$((r_idx + 1))
	done

	r_idx=0
	while uci -q get "network.@route6[$r_idx]" >/dev/null 2>&1; do
		r_tbl=$(uci -q get "network.@route6[$r_idx].table" || true)
		r_tgt=$(uci -q get "network.@route6[$r_idx].target" || true)
		r_typ=$(uci -q get "network.@route6[$r_idx].type" || true)
		if [ "$r_tbl" = "100" ] && [ "$r_tgt" = "::/0" ] && [ "$r_typ" = "local" ]; then
			uci delete "network.@route6[$r_idx]"
			continue
		fi
		r_idx=$((r_idx + 1))
	done

	r_idx=0
	while uci -q get "network.@rule6[$r_idx]" >/dev/null 2>&1; do
		r_lkp=$(uci -q get "network.@rule6[$r_idx].lookup" || true)
		r_mrk=$(uci -q get "network.@rule6[$r_idx].mark" || true)
		if [ "$r_lkp" = "100" ] && [ "$r_mrk" = "1" ]; then
			uci delete "network.@rule6[$r_idx]"
			continue
		fi
		r_idx=$((r_idx + 1))
	done
}

remove_legacy_tproxy_routes

if ! uci -q get network.loopback.ip6addr >/dev/null 2>&1; then
	uci add_list network.loopback.ip6addr='::1/128'
fi

uci set network.xray_tproxy_v4=route
uci set network.xray_tproxy_v4.interface='loopback'
uci set network.xray_tproxy_v4.type='local'
uci set network.xray_tproxy_v4.target='0.0.0.0/0'
uci set network.xray_tproxy_v4.table='100'

uci set network.xray_tproxy_rule_v4=rule
uci set network.xray_tproxy_rule_v4.lookup='100'
uci set network.xray_tproxy_rule_v4.mark='1'

uci set network.xray_tproxy_v6=route6
uci set network.xray_tproxy_v6.interface='loopback'
uci set network.xray_tproxy_v6.type='local'
uci set network.xray_tproxy_v6.target='::/0'
uci set network.xray_tproxy_v6.table='100'

uci set network.xray_tproxy_rule_v6=rule6
uci set network.xray_tproxy_rule_v6.lookup='100'
uci set network.xray_tproxy_rule_v6.mark='1'

# 4. Firewall: flow_offloading + block WAN access to LAN SOCKS/HTTP
remove_legacy_wan_proxy_rules() {
	fw_idx=0
	while uci -q get "firewall.@rule[$fw_idx]" >/dev/null 2>&1; do
		fw_src=$(uci -q get "firewall.@rule[$fw_idx].src" || true)
		fw_tgt=$(uci -q get "firewall.@rule[$fw_idx].target" || true)
		fw_prt=$(uci -q get "firewall.@rule[$fw_idx].dest_port" || true)
		if [ "$fw_src" = "wan" ] && [ "$fw_tgt" = "REJECT" ]; then
			case "$fw_prt" in
			3080|3081)
				uci delete "firewall.@rule[$fw_idx]"
				continue
				;;
			esac
		fi
		fw_idx=$((fw_idx + 1))
	done
}

remove_legacy_wan_proxy_rules

uci set firewall.@defaults[0].flow_offloading='1'
uci set firewall.@defaults[0].flow_offloading_hw='0'

for p in 3080 3081; do
	uci set "firewall.block_wan_$p=rule"
	uci set "firewall.block_wan_$p.name=Block-WAN-Proxy-$p"
	uci set "firewall.block_wan_$p.src=wan"
	uci set "firewall.block_wan_$p.dest_port=$p"
	uci set "firewall.block_wan_$p.proto=tcp udp"
	uci set "firewall.block_wan_$p.target=REJECT"
done

# 5. https-dns-proxy (Cloudflare :5053, Google :5054, Quad9 :5055)
[ -x /etc/init.d/https-dns-proxy ] && /etc/init.d/https-dns-proxy stop 2>/dev/null || true

uci set https-dns-proxy.config=main
uci set https-dns-proxy.config.canary_domains_icloud='1'
uci set https-dns-proxy.config.canary_domains_mozilla='1'
uci set https-dns-proxy.config.dnsmasq_config_update='*'
uci set https-dns-proxy.config.force_dns='1'
uci set https-dns-proxy.config.notrack_dns='1'
uci -q delete https-dns-proxy.config.force_dns_port || true
uci add_list https-dns-proxy.config.force_dns_port='53'
uci add_list https-dns-proxy.config.force_dns_port='853'
uci set https-dns-proxy.config.listen_addr='127.0.0.1'
uci set https-dns-proxy.config.force_ip_family='auto'
uci -q delete https-dns-proxy.config.force_dns_src_interface || true
uci add_list https-dns-proxy.config.force_dns_src_interface='lan'

# Remove anonymous https-dns-proxy sections and define explicit named ones
while uci -q delete https-dns-proxy.@https-dns-proxy[0] >/dev/null 2>&1; do :; done

uci set https-dns-proxy.cloudflare=https-dns-proxy
uci set https-dns-proxy.cloudflare.bootstrap_dns='1.1.1.1,1.0.0.1,2606:4700:4700::1111,2606:4700:4700::1001'
uci set https-dns-proxy.cloudflare.resolver_url='https://cloudflare-dns.com/dns-query'
uci set https-dns-proxy.cloudflare.listen_port='5053'

uci set https-dns-proxy.google=https-dns-proxy
uci set https-dns-proxy.google.bootstrap_dns='8.8.8.8,8.8.4.4,2001:4860:4860::8888,2001:4860:4860::8844'
uci set https-dns-proxy.google.resolver_url='https://dns.google/dns-query'
uci set https-dns-proxy.google.listen_port='5054'

uci set https-dns-proxy.quad9=https-dns-proxy
uci set https-dns-proxy.quad9.bootstrap_dns='9.9.9.9,149.112.112.112'
uci set https-dns-proxy.quad9.resolver_url='https://dns.quad9.net/dns-query'
uci set https-dns-proxy.quad9.listen_port='5055'

# 6. Primary LAN dnsmasq cleanup & base settings
uci set dhcp.@dnsmasq[0].rebind_protection='1'
uci set dhcp.@dnsmasq[0].rebind_localhost='1'
uci set dhcp.@dnsmasq[0].noresolv='1'
uci set dhcp.@dnsmasq[0].confdir='/etc/dnsmasq.d'
uci set dhcp.@dnsmasq[0].localuse='1'
uci -q delete dhcp.@dnsmasq[0].serversfile || true
uci -q delete dhcp.@dnsmasq[0].rebind_domain || true
uci -q delete dhcp.@dnsmasq[0].interface || true
uci -q delete dhcp.@dnsmasq[0].notinterface || true
uci -q delete dhcp.@dnsmasq[0].server || true
uci -q delete dhcp.@dnsmasq[0].doh_server || true
uci -q delete dhcp.@dnsmasq[0].doh_backup_server || true
uci -q delete dhcp.@dnsmasq[0].doh_backup_noresolv || true
uci add_list dhcp.@dnsmasq[0].server='/mask.icloud.com/'
uci add_list dhcp.@dnsmasq[0].server='/mask-h2.icloud.com/'
uci add_list dhcp.@dnsmasq[0].server='/use-application-dns.net/'
uci add_list dhcp.@dnsmasq[0].server='1.1.1.1'
uci add_list dhcp.@dnsmasq[0].server='8.8.8.8'

# Helper to find/remove anonymous br-guest device
remove_br_guest_device() {
	uci -q delete network.br_guest || true
	d_idx=0
	while uci -q get "network.@device[$d_idx]" >/dev/null 2>&1; do
		d_name=$(uci -q get "network.@device[$d_idx].name" || true)
		if [ "$d_name" = "br-guest" ]; then
			uci delete "network.@device[$d_idx]"
			continue
		fi
		d_idx=$((d_idx + 1))
	done
}

# Helper to remove both anonymous and named guest firewall sections
remove_guest_firewall() {
	uci -q delete firewall.guest_zone || true
	uci -q delete firewall.guest_wan || true
	uci -q delete firewall.allow_dhcp_guest || true
	uci -q delete firewall.allow_dns_guest || true

	g_idx=0
	while uci -q get "firewall.@zone[$g_idx]" >/dev/null 2>&1; do
		g_name=$(uci -q get "firewall.@zone[$g_idx].name" || true)
		if [ "$g_name" = "guest" ]; then
			uci delete "firewall.@zone[$g_idx]"
			continue
		fi
		g_idx=$((g_idx + 1))
	done

	g_idx=0
	while uci -q get "firewall.@forwarding[$g_idx]" >/dev/null 2>&1; do
		g_src=$(uci -q get "firewall.@forwarding[$g_idx].src" || true)
		g_dst=$(uci -q get "firewall.@forwarding[$g_idx].dest" || true)
		if [ "$g_src" = "guest" ] && [ "$g_dst" = "wan" ]; then
			uci delete "firewall.@forwarding[$g_idx]"
			continue
		fi
		g_idx=$((g_idx + 1))
	done

	g_idx=0
	while uci -q get "firewall.@rule[$g_idx]" >/dev/null 2>&1; do
		g_src=$(uci -q get "firewall.@rule[$g_idx].src" || true)
		g_name=$(uci -q get "firewall.@rule[$g_idx].name" || true)
		if [ "$g_src" = "guest" ]; then
			case "$g_name" in
			Allow-DNS-Guest|Allow-DHCP-Guest)
				uci delete "firewall.@rule[$g_idx]"
				continue
				;;
			esac
		fi
		g_idx=$((g_idx + 1))
	done
}

ensure_guest_network() {
	remove_br_guest_device
	uci set network.br_guest=device
	uci set network.br_guest.name='br-guest'
	uci set network.br_guest.type='bridge'
	uci set network.br_guest.bridge_empty='1'

	uci set network.guest=interface
	uci set network.guest.device='br-guest'
	uci set network.guest.proto='static'
	uci set network.guest.ipaddr='192.168.2.1'
	uci set network.guest.netmask='255.255.255.0'
	uci -q delete network.guest.ip4table || true
	uci -q delete network.guest.ip6table || true

	remove_guest_firewall
	uci set firewall.guest_zone=zone
	uci set firewall.guest_zone.name='guest'
	uci set firewall.guest_zone.input='REJECT'
	uci set firewall.guest_zone.output='ACCEPT'
	uci set firewall.guest_zone.forward='REJECT'
	uci -q delete firewall.guest_zone.network || true
	uci add_list firewall.guest_zone.network='guest'

	uci set firewall.guest_wan=forwarding
	uci set firewall.guest_wan.src='guest'
	uci set firewall.guest_wan.dest='wan'

	uci set firewall.allow_dhcp_guest=rule
	uci set firewall.allow_dhcp_guest.name='Allow-DHCP-Guest'
	uci set firewall.allow_dhcp_guest.src='guest'
	uci set firewall.allow_dhcp_guest.proto='udp'
	uci set firewall.allow_dhcp_guest.dest_port='67'
	uci set firewall.allow_dhcp_guest.target='ACCEPT'
}

# 7. Apply selected mode
log "applying mode: $MODE"
case "$MODE" in
lan-only)
	uci -q delete network.guest || true
	remove_br_guest_device
	uci -q delete dhcp.guest || true
	uci -q delete dhcp.guest_dns || true
	uci -q delete dhcp.lan.instance || true
	remove_guest_firewall
	;;
guest-plain-dns)
	ensure_guest_network
	uci -q delete dhcp.guest_dns || true
	uci -q delete dhcp.lan.instance || true
	uci -q delete firewall.allow_dns_guest || true

	uci set dhcp.guest=dhcp
	uci set dhcp.guest.interface='guest'
	uci set dhcp.guest.start='100'
	uci set dhcp.guest.limit='150'
	uci set dhcp.guest.leasetime='12h'
	uci -q delete dhcp.guest.instance || true
	uci -q delete dhcp.guest.dhcp_option || true
	uci add_list dhcp.guest.dhcp_option="6,$GUEST_DNS"
	;;
guest-doh)
	ensure_guest_network
	uci add_list dhcp.@dnsmasq[0].notinterface='guest'

	uci set dhcp.guest_dns=dnsmasq
	uci set dhcp.guest_dns.domainneeded='1'
	uci set dhcp.guest_dns.boguspriv='1'
	uci set dhcp.guest_dns.rebind_protection='1'
	uci set dhcp.guest_dns.rebind_localhost='1'
	uci set dhcp.guest_dns.localservice='1'
	uci set dhcp.guest_dns.authoritative='1'
	uci set dhcp.guest_dns.nonwildcard='1'
	uci set dhcp.guest_dns.noresolv='1'
	uci set dhcp.guest_dns.localuse='0'
	uci set dhcp.guest_dns.confdir='/etc/dnsmasq.guest.d'
	uci set dhcp.guest_dns.leasefile='/tmp/dhcp.leases.guest'
	uci -q delete dhcp.guest_dns.interface || true
	uci add_list dhcp.guest_dns.interface='guest'
	uci -q delete dhcp.guest_dns.notinterface || true
	uci add_list dhcp.guest_dns.notinterface='loopback'
	uci -q delete dhcp.guest_dns.server || true
	uci -q delete dhcp.guest_dns.doh_server || true
	uci -q delete dhcp.guest_dns.doh_backup_server || true
	uci add_list dhcp.guest_dns.server='/mask.icloud.com/'
	uci add_list dhcp.guest_dns.server='/mask-h2.icloud.com/'
	uci add_list dhcp.guest_dns.server='/use-application-dns.net/'
	OLD_IFS=$IFS
	IFS=','
	for s in $GUEST_DNS; do
		[ -n "$s" ] && uci add_list dhcp.guest_dns.server="$s"
	done
	IFS=$OLD_IFS

	uci set dhcp.guest=dhcp
	uci set dhcp.guest.interface='guest'
	uci set dhcp.guest.instance='guest_dns'
	uci set dhcp.guest.start='100'
	uci set dhcp.guest.limit='150'
	uci set dhcp.guest.leasetime='12h'
	uci -q delete dhcp.guest.dhcp_option || true

	uci set firewall.allow_dns_guest=rule
	uci set firewall.allow_dns_guest.name='Allow-DNS-Guest'
	uci set firewall.allow_dns_guest.src='guest'
	uci set firewall.allow_dns_guest.dest_port='53'
	uci set firewall.allow_dns_guest.target='ACCEPT'

	uci add_list https-dns-proxy.config.force_dns_src_interface='guest'
	;;
esac

uci commit network
uci commit firewall
uci commit dhcp
uci commit https-dns-proxy

# 8. Legacy rc.local cleanup, sysupgrade.conf & cron persistence
if [ -f /etc/rc.local ] && grep -Eq 'nft[[:space:]].*xray' /etc/rc.local; then
	if [ ! -f /etc/xray-sub/rc.local.bak ]; then
		atomic_install /etc/rc.local /etc/xray-sub/rc.local.bak 600
	fi
	log "removing legacy nftables xray lines from /etc/rc.local (backup at /etc/xray-sub/rc.local.bak)"
	grep -Ev 'nft[[:space:]].*xray' /etc/rc.local >"$TMP/rc.local.new" || true
	atomic_install "$TMP/rc.local.new" /etc/rc.local 755
fi

SYSUP=/etc/sysupgrade.conf
touch "$SYSUP"
grep -Fxv -e '/etc/init.d/xray' -e '/etc/dnsmasq.servers' "$SYSUP" >"$TMP/sysupgrade.conf.new" || true
for p in /etc/xray/ /etc/xray-sub/ /etc/dnsmasq.d/ /etc/dnsmasq.guest.d/ /etc/init.d/xray-router /etc/init.d/xray-nft /usr/bin/xray-sub; do
	grep -Fqx "$p" "$TMP/sysupgrade.conf.new" || echo "$p" >>"$TMP/sysupgrade.conf.new"
done
atomic_install "$TMP/sysupgrade.conf.new" "$SYSUP" 644

CRON=/etc/crontabs/root
touch "$CRON"
if ! grep -Fq '/usr/bin/xray-sub sync' "$CRON"; then
	# Migrate old xray-sub update line if present, else add randomized 08:xx sync
	grep -Fv '/usr/bin/xray-sub update' "$CRON" >"$CRON.new" || true
	echo '0 8 * * * sleep $(awk "BEGIN{srand(); print int(rand()*3600)}"); /usr/bin/xray-sub sync' >>"$CRON.new"
	mv "$CRON.new" "$CRON"
fi

# 9. Restart services cleanly
/etc/init.d/network reload || /etc/init.d/network restart
/etc/init.d/firewall restart
/etc/init.d/dnsmasq restart
/etc/init.d/https-dns-proxy restart
nft delete table ip xray 2>/dev/null || true
/etc/init.d/xray-nft start
/etc/init.d/xray-router restart
/etc/init.d/cron enable
/etc/init.d/cron restart

log "setup complete (mode=$MODE)"
