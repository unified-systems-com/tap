#!/bin/sh
# tap-nginx entrypoint: validate the declared settings, mint this start's key and certificate,
# render nginx.conf, and exec nginx in the foreground (docker/nginx/Dockerfile;
# specs/spec-tap-deploy-aws.md § "The TLS Edge (`tap-nginx`)", req-tap-aws-tls-edge).
#
# POSIX sh (busybox): no templating dependency. Every setting is a REQUIRED environment variable
# with no default. A missing, empty or malformed one refuses the start and names the variable,
# because each is an operational number someone must choose (explicit over silent defaults; the
# "no arbitrary limits" rule). Every value is checked against a strict pattern BEFORE it is written
# into the configuration, so nothing but digits and an nginx unit suffix ever reaches it.
#
#   TAP_NGINX_TLS_MODE               the TLS mode. Phase 1 accepts exactly `tls-self-issued`
#                                    (the backend hop behind the Terraform ALB, req-tap-aws-tls-8);
#                                    any other value refuses the start, naming it.
#   TAP_NGINX_CERT_VALIDITY_DAYS     validity of the self-issued certificate, whole days (spec D7:
#                                    an operational number). The certificate is re-minted at every
#                                    start, so this bounds only how long one start may run.
#   TAP_NGINX_CLIENT_HEADER_TIMEOUT  nginx client_header_timeout: how long a client may take to send
#                                    the request headers (req-tap-aws-tls-edge-3).
#   TAP_NGINX_CLIENT_BODY_TIMEOUT    nginx client_body_timeout: the longest gap between two reads of
#                                    the request body (req-tap-aws-tls-edge-3).
#   TAP_NGINX_CLIENT_MAX_BODY_SIZE   nginx client_max_body_size: the largest request body accepted;
#                                    0 (nginx's "no limit") is refused.
#   TAP_NGINX_UPSTREAM_READ_TIMEOUT  nginx proxy_read_timeout: how long nginx waits on gunicorn. Must
#                                    exceed gunicorn's worker timeout (tap/serving.py
#                                    worker_timeout(), 60s at the default statement bound) or nginx
#                                    answers 504 to a request gunicorn still permits.
#   TAP_NGINX_HSTS_MAX_AGE           Strict-Transport-Security max-age, seconds; 0 (which tells a
#                                    browser to forget HSTS) is refused.
#
# Times take nginx's syntax (digits, optional ms|s|m|h|d suffix); sizes digits with an optional
# k|m|g suffix.
set -eu

CONF_DIR=/run/tap-nginx
CONF="$CONF_DIR/nginx.conf"
TLS_DIR=/var/lib/tap-nginx/tls
KEY="$TLS_DIR/key.pem"
CERT="$TLS_DIR/cert.pem"
NL='
'

refuse() {
  echo "tap-nginx: refusing to start: $*" >&2
  exit 1
}

# require NAME PATTERN DESCRIPTION — the variable must be set, non-empty, and match PATTERN whole.
require() {
  eval "value=\${$1-}"
  # shellcheck disable=SC2154  # assigned by the eval above
  [ -n "$value" ] || refuse "$1 is required and has no default ($3)"
  # grep matches line by line, so a value carrying a newline could pass on its first line alone.
  case "$value" in *"$NL"*) refuse "$1 contains a line break; it must be $3" ;; esac
  printf '%s' "$value" | grep -Eqx "$2" || refuse "$1='$value' is not $3"
}

# --- 1. Validate every setting before touching anything --------------------------------------

[ -n "${TAP_NGINX_TLS_MODE-}" ] || refuse "TAP_NGINX_TLS_MODE is required and has no default (the only mode this image supports is tls-self-issued)"
case "$TAP_NGINX_TLS_MODE" in
  tls-self-issued) ;;
  *) refuse "TLS mode '$TAP_NGINX_TLS_MODE' is not supported by this image; the only mode it supports is tls-self-issued (req-tap-aws-tls-8)" ;;
esac

TIME='[1-9][0-9]*(ms|s|m|h|d)?'
SIZE='[1-9][0-9]*[kKmMgG]?'
require TAP_NGINX_CERT_VALIDITY_DAYS '[1-9][0-9]*' 'a whole number of days, at least 1'
require TAP_NGINX_CLIENT_HEADER_TIMEOUT "$TIME" 'an nginx time above zero (e.g. 30s)'
require TAP_NGINX_CLIENT_BODY_TIMEOUT "$TIME" 'an nginx time above zero (e.g. 30s)'
require TAP_NGINX_CLIENT_MAX_BODY_SIZE "$SIZE" 'an nginx size above zero (e.g. 100m)'
require TAP_NGINX_UPSTREAM_READ_TIMEOUT "$TIME" 'an nginx time above zero (e.g. 90s)'
require TAP_NGINX_HSTS_MAX_AGE '[1-9][0-9]*' 'a whole number of seconds, at least 1'

# --- 2. Mint this start's key and certificate (req-tap-aws-tls-8) ----------------------------
# A new P-384 key and a self-issued certificate at EVERY start: nothing is reused, so nothing needs
# renewing or trusting (the ALB does not validate its targets' certificates). The image's own
# `openssl`, so in FIPS mode the FIPS provider generates the key and signs. The key is root-owned
# and 0600: only the nginx master (root) reads it, at start; the workers never need it. Written to
# temporary names in the same directory and renamed, so a failed mint never leaves a key and
# certificate that do not belong together.

mkdir -p "$TLS_DIR"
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
chown root:root "$TLS_DIR/key.pem.new" "$TLS_DIR/cert.pem.new"
chmod 0600 "$TLS_DIR/key.pem.new"
chmod 0644 "$TLS_DIR/cert.pem.new"
mv -f "$TLS_DIR/key.pem.new" "$KEY"
mv -f "$TLS_DIR/cert.pem.new" "$CERT"
umask 022
echo "tap-nginx: minted a self-issued P-384 certificate, valid ${TAP_NGINX_CERT_VALIDITY_DAYS} days," \
  "$(openssl x509 -in "$CERT" -noout -fingerprint -sha256)" >&2

# --- 3. Render nginx.conf --------------------------------------------------------------------

mkdir -p "$CONF_DIR"
cat > "$CONF.new" <<EOF
# Rendered by tap-nginx-entrypoint at every start, from the environment (docker/nginx/entrypoint.sh).
# Not a file to edit: change the TAP_NGINX_* variables and restart.

daemon off;
user nginx nginx;
# One worker per CPU, read from the hardware rather than chosen.
worker_processes auto;
pid /run/tap-nginx/nginx.pid;
error_log stderr notice;

events {
}

http {
    access_log /dev/stdout;
    server_tokens off;

    # Request limits (req-tap-aws-tls-edge-3): a slow or oversized client is held, and cut off, here.
    client_header_timeout ${TAP_NGINX_CLIENT_HEADER_TIMEOUT};
    client_body_timeout ${TAP_NGINX_CLIENT_BODY_TIMEOUT};
    client_max_body_size ${TAP_NGINX_CLIENT_MAX_BODY_SIZE};

    # gunicorn's bind: docker/gunicorn.conf.py \`bind = "0.0.0.0:8000"\`, in the compose service \`web\`.
    upstream tap_web {
        server web:8000;
    }

    # Plain HTTP only redirects (req-tap-aws-tls-edge-4).
    server {
        listen 8080 default_server;
        server_name _;
        add_header Strict-Transport-Security "max-age=${TAP_NGINX_HSTS_MAX_AGE}" always;
        location / {
            return 301 https://\$host\$request_uri;
        }
    }

    server {
        listen 8443 ssl default_server;
        server_name _;

        ssl_certificate ${CERT};
        ssl_certificate_key ${KEY};
        # TLS 1.2 and 1.3 only (req-tap-aws-tls-edge).
        ssl_protocols TLSv1.2 TLSv1.3;
        # nginx always sets a TLS 1.2 cipher list (its default is HIGH:!aNULL:!MD5), which would
        # override the system policy's CipherString. This is that CipherString, copied from Wolfi's
        # stock /etc/ssl/openssl.cnf [crypto_policy] (RFC 9325's ECDHE AEAD suites). TLS 1.3 suites
        # and the key-exchange groups are left to the system policy, which the FIPS activation
        # edits. In FIPS mode the provider refuses whatever here it does not implement (ChaCha20).
        ssl_ciphers TLS_ECDHE_ECDSA_WITH_AES_256_GCM_SHA384:TLS_ECDHE_RSA_WITH_AES_256_GCM_SHA384:TLS_ECDHE_ECDSA_WITH_CHACHA20_POLY1305_SHA256:TLS_ECDHE_RSA_WITH_CHACHA20_POLY1305_SHA256:TLS_ECDHE_ECDSA_WITH_AES_128_GCM_SHA256:TLS_ECDHE_RSA_WITH_AES_128_GCM_SHA256:@SECLEVEL=2;
        ssl_prefer_server_ciphers on;
        ssl_session_tickets off;

        # HSTS on every response (req-tap-aws-tls-edge-4); the edge is its one source, so gunicorn's
        # own header, if it ever sends one, is dropped rather than duplicated.
        add_header Strict-Transport-Security "max-age=${TAP_NGINX_HSTS_MAX_AGE}" always;
        proxy_hide_header Strict-Transport-Security;

        # Plain HTTP sent to the TLS port is redirected rather than answered 400.
        error_page 497 =301 https://\$host\$request_uri;

        # The ALB health check (req-tap-aws-tls-9): answered here, never proxied, says nothing about TAP.
        location = /.tap-nginx/alive {
            default_type text/plain;
            return 200 "alive\n";
        }

        location / {
            proxy_pass http://tap_web;
            # Buffer the whole request before gunicorn sees it, and the whole response before the
            # client reads it, so a slow client never holds a sync worker (req-tap-aws-tls-edge-3).
            proxy_request_buffering on;
            proxy_buffering on;
            proxy_read_timeout ${TAP_NGINX_UPSTREAM_READ_TIMEOUT};
            proxy_set_header Host \$host;
            proxy_set_header X-Forwarded-Proto \$scheme;
            proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
            proxy_set_header X-Forwarded-Host \$host;
        }
    }
}
EOF
mv -f "$CONF.new" "$CONF"

# --- 4. Check, then run in the foreground ----------------------------------------------------

nginx -t -q -c "$CONF" || refuse "the rendered configuration failed nginx -t ($CONF)"
exec nginx -c "$CONF"
