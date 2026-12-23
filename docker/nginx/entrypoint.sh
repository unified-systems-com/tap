#!/bin/sh
# tap-nginx entrypoint: validate the declared settings, mint this start's key and certificate,
# render nginx.conf, and exec nginx in the foreground (docker/nginx/Dockerfile;
# specs/spec-tap-deploy-aws-core.md § "The TLS Edge (`tap-nginx`)", req-tap-aws-tls-edge).
#
# Runs entirely as the image's unprivileged user (uid 101, `USER` in the Dockerfile): nothing here
# or in nginx runs as root, so the key it mints is that user's, and the TLS directory and
# /run/tap-nginx must be writable by it.
#
# POSIX sh (busybox): no templating dependency. Every setting is a REQUIRED environment variable
# with no default. A missing, empty or malformed one refuses the start and names the variable,
# because each is an operational choice someone must make (explicit over silent defaults; the "no
# arbitrary limits" rule). Every value is checked against a strict pattern BEFORE it is written into
# the configuration, so nothing but the declared shape ever reaches it.
#
#   TAP_NGINX_TLS_MODE                 the TLS mode. Phase 1 accepts exactly `tls-self-issued` (the
#                                      backend hop behind the Terraform ALB, req-tap-aws-tls-8); any
#                                      other value refuses the start, naming it.
#   TAP_NGINX_SERVER_NAME              the hostname users reach. Only a request for it is served; any
#                                      other Host gets 444 (connection closed), except the health path.
#   TAP_NGINX_UPSTREAM                 gunicorn's address, IPv4:port. An address, not a name: the
#                                      deployment pins `web` at a fixed address (aws-box Q87), so nginx
#                                      needs no resolver and cannot be pointed elsewhere by DNS.
#   TAP_NGINX_TRUSTED_PROXY_CIDRS      comma-separated IPv4 CIDRs whose X-Forwarded-For nginx believes
#                                      (the ALB's subnets); the client address is taken from it.
#   TAP_NGINX_CERT_VALIDITY_DAYS       validity of the self-issued certificate, whole days (spec D7).
#                                      Re-minted at every start, so this bounds only one start's life.
#   TAP_NGINX_CLIENT_HEADER_TIMEOUT    client_header_timeout (req-tap-aws-tls-edge-3); deploy: 10s.
#   TAP_NGINX_CLIENT_BODY_TIMEOUT      client_body_timeout, the longest gap between two body reads
#                                      (req-tap-aws-tls-edge-3); deploy: 10s.
#   TAP_NGINX_SEND_TIMEOUT             send_timeout, the longest gap between two writes to a client
#                                      that is reading slowly; deploy: 10s.
#   TAP_NGINX_UPSTREAM_CONNECT_TIMEOUT proxy_connect_timeout to gunicorn; deploy: 5s.
#   TAP_NGINX_UPSTREAM_READ_TIMEOUT    proxy_read_timeout, how long nginx waits on gunicorn; deploy:
#                                      65s. Must be below TAP_NGINX_KEEPALIVE_TIMEOUT (refused
#                                      otherwise); see the timeout chain below.
#   TAP_NGINX_KEEPALIVE_TIMEOUT        keepalive_timeout for the ALB's connections; deploy: 75s. Must
#                                      exceed the ALB's idle timeout (70s), so the ALB, not nginx,
#                                      closes an idle connection and never reuses one nginx dropped.
#   TAP_NGINX_CLIENT_MAX_BODY_SIZE     client_max_body_size, bytes or k|m|g; 0 ("no limit") is refused.
#                                      Deploy: 2621440, Django's DATA_UPLOAD_MAX_MEMORY_SIZE (no TAP
#                                      route accepts uploads).
#   TAP_NGINX_MAX_HEADERS              max_headers, the most request header fields; deploy: 100, equal
#                                      to gunicorn's limit_request_fields (docker/gunicorn.conf.py).
#   TAP_NGINX_HSTS_MAX_AGE             Strict-Transport-Security max-age, seconds; 0 is refused.
#
# The timeout chain, each link shorter than the next so the inner party always gives up first:
#   gunicorn worker timeout 60s (tap/serving.py worker_timeout() at the default statement bound)
#   < TAP_NGINX_UPSTREAM_READ_TIMEOUT 65s < ALB idle timeout 70s < TAP_NGINX_KEEPALIVE_TIMEOUT 75s.
# Only the last comparison is checked here (both sides are nginx's); the other two are the
# deployment's to hold.
#
# Times take nginx's syntax (digits, optional ms|s|m|h|d suffix); sizes digits with an optional
# k|m|g suffix.
#
# Usage: tap-nginx-entrypoint                  validate, mint, render, run nginx
#        tap-nginx-entrypoint --render-config  validate and print the configuration only; mints
#                                              nothing, writes nothing, starts nothing
set -eu

CONF_DIR=/run/tap-nginx
CONF="$CONF_DIR/nginx.conf"
TMP_DIR="$CONF_DIR/tmp"
TLS_DIR=/var/lib/tap-nginx/tls
KEY="$TLS_DIR/key.pem"
CERT="$TLS_DIR/cert.pem"
ERRORS_DIR=/usr/share/tap-nginx/errors
NL='
'

refuse() {
  echo "tap-nginx: refusing to start: $*" >&2
  exit 1
}

case "$#:${1-}" in
  0:) MODE=run ;;
  1:--render-config) MODE=render ;;
  *) refuse "unexpected arguments '$*' (the only one accepted is --render-config)" ;;
esac

# require NAME PATTERN DESCRIPTION — the variable must be set, non-empty, and match PATTERN whole.
require() {
  eval "value=\${$1-}"
  # shellcheck disable=SC2154  # assigned by the eval above
  [ -n "$value" ] || refuse "$1 is required and has no default ($3)"
  # grep matches line by line, so a value carrying a newline could pass on its first line alone.
  case "$value" in *"$NL"*) refuse "$1 contains a line break; it must be $3" ;; esac
  printf '%s' "$value" | grep -Eqx "$2" || refuse "$1='$value' is not $3"
}

# to_ms TIME — an nginx time (already pattern-checked) in milliseconds, for ordering two of them.
to_ms() {
  case "$1" in
    *ms) echo $(( ${1%ms} )) ;;
    *s) echo $(( ${1%s} * 1000 )) ;;
    *m) echo $(( ${1%m} * 60000 )) ;;
    *h) echo $(( ${1%h} * 3600000 )) ;;
    *d) echo $(( ${1%d} * 86400000 )) ;;
    *) echo $(( $1 * 1000 )) ;;
  esac
}

# --- 1. Validate every setting before touching anything --------------------------------------

[ -n "${TAP_NGINX_TLS_MODE-}" ] || refuse "TAP_NGINX_TLS_MODE is required and has no default (the only mode this image supports is tls-self-issued)"
case "$TAP_NGINX_TLS_MODE" in
  tls-self-issued) ;;
  *) refuse "TLS mode '$TAP_NGINX_TLS_MODE' is not supported by this image; the only mode it supports is tls-self-issued (req-tap-aws-tls-8)" ;;
esac

TIME='[1-9][0-9]*(ms|s|m|h|d)?'
SIZE='[1-9][0-9]*[kKmMgG]?'
COUNT='[1-9][0-9]*'
OCTET='(25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])'
IPV4="$OCTET\\.$OCTET\\.$OCTET\\.$OCTET"
CIDR="$IPV4/(3[0-2]|[12][0-9]|[0-9])"
# RFC 1035/1123 labels: letters, digits and inner hyphens, at most 63 characters each.
LABEL='[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?'

require TAP_NGINX_SERVER_NAME "($LABEL\\.)*$LABEL" 'a hostname (e.g. tap.example.internal)'
require TAP_NGINX_UPSTREAM "$IPV4:[1-9][0-9]{0,4}" 'an IPv4 address and port (e.g. 172.30.0.10:8000)'
[ "${TAP_NGINX_UPSTREAM##*:}" -le 65535 ] || refuse "TAP_NGINX_UPSTREAM='$TAP_NGINX_UPSTREAM' has a port above 65535"
require TAP_NGINX_TRUSTED_PROXY_CIDRS "$CIDR(,$CIDR)*" 'comma-separated IPv4 CIDRs (e.g. 10.0.1.0/24,10.0.2.0/24)'
require TAP_NGINX_CERT_VALIDITY_DAYS "$COUNT" 'a whole number of days, at least 1'
require TAP_NGINX_CLIENT_HEADER_TIMEOUT "$TIME" 'an nginx time above zero (e.g. 10s)'
require TAP_NGINX_CLIENT_BODY_TIMEOUT "$TIME" 'an nginx time above zero (e.g. 10s)'
require TAP_NGINX_SEND_TIMEOUT "$TIME" 'an nginx time above zero (e.g. 10s)'
require TAP_NGINX_UPSTREAM_CONNECT_TIMEOUT "$TIME" 'an nginx time above zero (e.g. 5s)'
require TAP_NGINX_UPSTREAM_READ_TIMEOUT "$TIME" 'an nginx time above zero (e.g. 65s)'
require TAP_NGINX_KEEPALIVE_TIMEOUT "$TIME" 'an nginx time above zero (e.g. 75s)'
require TAP_NGINX_CLIENT_MAX_BODY_SIZE "$SIZE" 'an nginx size above zero (e.g. 2621440)'
require TAP_NGINX_MAX_HEADERS "$COUNT" 'a whole number of header fields, at least 1 (e.g. 100)'
require TAP_NGINX_HSTS_MAX_AGE "$COUNT" 'a whole number of seconds, at least 1'

if [ "$(to_ms "$TAP_NGINX_UPSTREAM_READ_TIMEOUT")" -ge "$(to_ms "$TAP_NGINX_KEEPALIVE_TIMEOUT")" ]; then
  refuse "TAP_NGINX_UPSTREAM_READ_TIMEOUT ($TAP_NGINX_UPSTREAM_READ_TIMEOUT) must be below TAP_NGINX_KEEPALIVE_TIMEOUT ($TAP_NGINX_KEEPALIVE_TIMEOUT): gunicorn < upstream read < ALB idle < keepalive"
fi

REAL_IP_FROM=""
OLD_IFS=$IFS
IFS=,
for cidr in $TAP_NGINX_TRUSTED_PROXY_CIDRS; do
  REAL_IP_FROM="${REAL_IP_FROM}    set_real_ip_from ${cidr};${NL}"
done
IFS=$OLD_IFS

# --- 2. Render nginx.conf --------------------------------------------------------------------
# The error pages and the 497 redirect, repeated in every server: error_page and its location do
# not inherit across servers. 497 is plain HTTP sent to the TLS port.
error_pages() {
  cat <<EOF
        # Minimal static pages, no server name or version (docker/nginx/errors/). 502/503/504 are the
        # maintenance page shown while web is down for an update. proxy_intercept_errors stays off,
        # so these never replace an error page TAP itself returns.
        error_page 400 /.tap-nginx/errors/400.html;
        error_page 403 /.tap-nginx/errors/403.html;
        error_page 404 /.tap-nginx/errors/404.html;
        error_page 405 /.tap-nginx/errors/405.html;
        error_page 408 /.tap-nginx/errors/408.html;
        error_page 413 /.tap-nginx/errors/413.html;
        error_page 414 /.tap-nginx/errors/414.html;
        error_page 500 /.tap-nginx/errors/500.html;
        error_page 502 503 504 /.tap-nginx/errors/maintenance.html;
        location ^~ /.tap-nginx/errors/ {
            internal;
            default_type text/html;
            alias ${ERRORS_DIR}/;
        }
EOF
}

render() {
  cat <<EOF
# Rendered by tap-nginx-entrypoint at every start, from the environment (docker/nginx/entrypoint.sh).
# Not a file to edit: change the TAP_NGINX_* variables and restart.

daemon off;
# One worker per CPU, read from the hardware rather than chosen. No \`user\` directive: the whole
# container runs as an unprivileged user (Dockerfile USER), so there is nothing to drop.
worker_processes auto;
pid ${CONF_DIR}/nginx.pid;
# Accepted residual (PR 1637 review): nginx's own error lines for an upstream failure carry the
# request line, query string included, so a backend outage can put a query parameter (e.g. an
# OIDC code, single-use and short-lived) into the container log even though the access log omits
# it. Raising the level would drop the upstream errors the operator needs; the log stays on the box.
error_log stderr notice;

events {
}

http {
    server_tokens off;
    default_type text/plain;

    # One JSON line per request. The path without its query string (\$uri, never \$request or
    # \$args), and no referer, cookie or authorization header. \$ssl_curve is the evidence for which
    # key-exchange group (e.g. the PQC hybrid) each connection negotiated.
    log_format tap_json escape=json '{"time":"\$time_iso8601","request_id":"\$request_id",'
        '"remote_addr":"\$remote_addr","realip_remote_addr":"\$realip_remote_addr",'
        '"host":"\$host","method":"\$request_method","uri":"\$uri","status":\$status,'
        '"request_length":\$request_length,"bytes_sent":\$bytes_sent,"request_time":\$request_time,'
        '"upstream_addr":"\$upstream_addr","upstream_status":"\$upstream_status",'
        '"upstream_response_time":"\$upstream_response_time",'
        '"ssl_protocol":"\$ssl_protocol","ssl_curve":"\$ssl_curve","user_agent":"\$http_user_agent"}';
    access_log /dev/stdout tap_json;

    # Request limits (req-tap-aws-tls-edge-3): a slow or oversized client is held, and cut off, here.
    client_header_timeout ${TAP_NGINX_CLIENT_HEADER_TIMEOUT};
    client_body_timeout ${TAP_NGINX_CLIENT_BODY_TIMEOUT};
    send_timeout ${TAP_NGINX_SEND_TIMEOUT};
    # Must exceed the ALB idle timeout (70s): the chain is gunicorn 60s < upstream read 65s < ALB idle
    # 70s < keepalive 75s (entrypoint header).
    keepalive_timeout ${TAP_NGINX_KEEPALIVE_TIMEOUT};
    reset_timedout_connection on;
    client_max_body_size ${TAP_NGINX_CLIENT_MAX_BODY_SIZE};
    # Equal to gunicorn's limit_request_fields (docker/gunicorn.conf.py), so nginx refuses what
    # gunicorn would.
    max_headers ${TAP_NGINX_MAX_HEADERS};

    # Every temp path under /run/tap-nginx, the one writable tree (the deployment runs the container
    # read-only with a size-capped tmpfs there). The fastcgi/uwsgi/scgi paths are unused, but nginx
    # creates its compiled-in defaults at start unless they are moved.
    #
    # proxy_max_temp_file_size is deliberately left at nginx's default (1024m) and NOT tied to the
    # request-body ceiling: that would couple response size to request size, and every response
    # over it would stream synchronously, holding a gunicorn sync worker on a slow client. The hard
    # disk bound is the tmpfs size the deployment gives /run/tap-nginx. Past memory buffers plus the
    # temp file (or a full tmpfs), a slow client can still backpressure gunicorn; that tmpfs size is
    # the bound accepted (PR# 1637 - tap review).
    client_body_temp_path ${TMP_DIR}/client_body;
    proxy_temp_path ${TMP_DIR}/proxy;
    fastcgi_temp_path ${TMP_DIR}/fastcgi;
    uwsgi_temp_path ${TMP_DIR}/uwsgi;
    scgi_temp_path ${TMP_DIR}/scgi;

    # The client address is the ALB's X-Forwarded-For entry, believed only from the ALB's subnets.
${REAL_IP_FROM}    real_ip_header X-Forwarded-For;
    real_ip_recursive on;

    # TLS, shared by both TLS servers (req-tap-aws-tls-edge). TLS 1.2 and 1.3; 1.3-only waits on the
    # ALB listener policy (tap#1492).
    ssl_certificate ${CERT};
    ssl_certificate_key ${KEY};
    ssl_protocols TLSv1.2 TLSv1.3;
    # The commercial profile, every entry FIPS-approved: ECDSA (the key is P-384) with AES-GCM only.
    ssl_ciphers ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-ECDSA-AES128-GCM-SHA256;
    ssl_conf_command Ciphersuites TLS_AES_256_GCM_SHA384:TLS_AES_128_GCM_SHA256;
    # The commercial profile. CNSA 2.0 would be SecP384r1MLKEM1024:secp384r1 (deferred to tap#1492).
    ssl_ecdh_curve X25519MLKEM768:SecP384r1MLKEM1024:secp384r1:prime256v1;
    ssl_prefer_server_ciphers on;
    ssl_session_tickets off;
    ssl_early_data off;
    # No OCSP stapling: a self-issued certificate has no responder.

    upstream tap_web {
        # An address, not a name (aws-box Q87): no resolver, nothing for DNS to redirect.
        server ${TAP_NGINX_UPSTREAM};
    }

    # Plain HTTP only redirects, to the declared name (req-tap-aws-tls-edge-4); never to the
    # client's Host.
    server {
        listen 8080 default_server;
        server_name ${TAP_NGINX_SERVER_NAME};
        location / {
            return 301 https://\$server_name\$request_uri;
        }
$(error_pages)
    }

    # The catch-all: any Host but the declared name. It answers the ALB health check, which sends
    # the target's IP as Host, and closes everything else without a response (444).
    server {
        listen 8443 ssl default_server;
        server_name _;

        # The ALB health check (req-tap-aws-tls-9): answered here, never proxied, says nothing about TAP.
        location = /.tap-nginx/alive {
            return 200 "alive\n";
        }
        location / {
            return 444;
        }
        error_page 497 @drop;
        location @drop {
            return 444;
        }
$(error_pages)
    }

    # TAP, for the declared name only.
    server {
        listen 8443 ssl;
        server_name ${TAP_NGINX_SERVER_NAME};

        # HSTS on every response (req-tap-aws-tls-edge-4); the edge is its one source, so gunicorn's
        # own header, if it ever sends one, is dropped rather than duplicated. No includeSubDomains,
        # no preload: those would bind the customer's other names. No content security headers
        # here: Django owns them.
        add_header Strict-Transport-Security "max-age=${TAP_NGINX_HSTS_MAX_AGE}" always;
        proxy_hide_header Strict-Transport-Security;
        proxy_hide_header X-Powered-By;

        error_page 497 =301 https://\$server_name\$request_uri;

        location = /.tap-nginx/alive {
            return 200 "alive\n";
        }

        location / {
            # The methods TAP and its plugins may use; anything else (TRACE, CONNECT, WebDAV, ...) is
            # refused here. GET admits HEAD.
            limit_except GET HEAD POST PUT PATCH DELETE OPTIONS {
                deny all;
            }
            proxy_pass http://tap_web;
            # gunicorn's sync worker serves one request per connection and closes it, so no upstream
            # keepalive (and nginx 1.29.7 changed the default to keep connections): HTTP/1.1, closed.
            proxy_http_version 1.1;
            proxy_set_header Connection close;
            proxy_connect_timeout ${TAP_NGINX_UPSTREAM_CONNECT_TIMEOUT};
            proxy_read_timeout ${TAP_NGINX_UPSTREAM_READ_TIMEOUT};
            # Buffer the whole request before gunicorn sees it, and the whole response before the
            # client reads it, so a slow client never holds a sync worker (req-tap-aws-tls-edge-3).
            proxy_request_buffering on;
            proxy_buffering on;
            # The upstream cannot switch response buffering off for itself.
            proxy_ignore_headers X-Accel-Buffering;
            # What gunicorn is told, every value set here and none passed through from the client.
            proxy_set_header Host \$server_name;
            proxy_set_header X-Forwarded-Host \$server_name;
            proxy_set_header X-Forwarded-Proto https;
            proxy_set_header X-Forwarded-For \$remote_addr;
            proxy_set_header X-Request-ID \$request_id;
            # Other scheme and address headers a framework might believe, cleared.
            proxy_set_header X-Forwarded-Ssl "";
            proxy_set_header X-Forwarded-Protocol "";
            proxy_set_header Forwarded "";
            proxy_set_header X-Real-IP "";
        }
$(error_pages)
    }
}
EOF
}

if [ "$MODE" = render ]; then
  render
  exit 0
fi

# --- 3. Mint this start's key and certificate (req-tap-aws-tls-8) ----------------------------
# A new P-384 key and a self-issued certificate at EVERY start: nothing is reused, so nothing needs
# renewing or trusting (the ALB does not validate its targets' certificates). The image's own
# `openssl`, so in FIPS mode the FIPS provider generates the key and signs. The key is 0600 and
# owned by the container's user, the only process that runs here. Written to temporary names in the
# same directory and renamed, so a failed mint never leaves a key and certificate that do not
# belong together.

[ -d "$TLS_DIR" ] && [ -w "$TLS_DIR" ] \
  || refuse "$TLS_DIR is not a directory writable by uid $(id -u); the deployment must give it to this uid"
[ -d "$CONF_DIR" ] && [ -w "$CONF_DIR" ] \
  || refuse "$CONF_DIR is not a directory writable by uid $(id -u)"
umask 077
rm -f "$TLS_DIR/key.pem.new" "$TLS_DIR/cert.pem.new"
openssl req -x509 -new \
  -newkey ec -pkeyopt ec_paramgen_curve:P-384 -noenc \
  -sha384 -days "$TAP_NGINX_CERT_VALIDITY_DAYS" \
  -subj "/CN=tap-nginx" \
  -addext "basicConstraints=critical,CA:FALSE" \
  -addext "keyUsage=critical,digitalSignature" \
  -addext "extendedKeyUsage=serverAuth" \
  -keyout "$TLS_DIR/key.pem.new" -out "$TLS_DIR/cert.pem.new" 2>/dev/null \
  || refuse "minting the self-issued P-384 key and certificate failed"
chmod 0600 "$TLS_DIR/key.pem.new"
chmod 0644 "$TLS_DIR/cert.pem.new"
mv -f "$TLS_DIR/key.pem.new" "$KEY"
mv -f "$TLS_DIR/cert.pem.new" "$CERT"
echo "tap-nginx: minted a self-issued P-384 certificate, valid ${TAP_NGINX_CERT_VALIDITY_DAYS} days," \
  "$(openssl x509 -in "$CERT" -noout -fingerprint -sha256)" >&2

# --- 4. Write, check, and run in the foreground ----------------------------------------------

mkdir -p "$TMP_DIR"
render > "$CONF.new"
mv -f "$CONF.new" "$CONF"
umask 022
# -e stderr: nginx opens its compiled-in error log before it reads the configuration.
nginx -e stderr -t -q -c "$CONF" || refuse "the rendered configuration failed nginx -t ($CONF)"
exec nginx -e stderr -c "$CONF"
