#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Generate a local CA and a server certificate for the Arduboy Flash Station.

Usage:
  scripts/gen-cert.sh [--out DIR] [--ip ADDRESS] [--host NAME] [--force]

Options:
  --out DIR     Output directory (default: ops/certs)
  --ip ADDRESS  LAN IP to put in the certificate SAN (default: hostname -I)
  --host NAME   DNS name to put in the SAN (default: hostname)
  --force       Replace existing certificates
EOF
}

OUT_DIR="${CERT_DIR:-ops/certs}"
IP="${ARDUBOY_IP:-}"
HOST="${ARDUBOY_HOST:-}"
FORCE=0

while [ $# -gt 0 ]; do
  case "$1" in
    --out)
      OUT_DIR="$2"
      shift 2
      ;;
    --ip)
      IP="$2"
      shift 2
      ;;
    --host)
      HOST="$2"
      shift 2
      ;;
    --force)
      FORCE=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if ! command -v openssl >/dev/null 2>&1; then
  echo "openssl is required but was not found on PATH" >&2
  exit 1
fi

if [ -z "$IP" ] && command -v hostname >/dev/null 2>&1; then
  IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
fi
if [ -z "$IP" ]; then
  IP="127.0.0.1"
fi
if [ -z "$HOST" ] && command -v hostname >/dev/null 2>&1; then
  HOST="$(hostname 2>/dev/null)"
fi
if [ -z "$HOST" ]; then
  HOST="localhost"
fi

mkdir -p "$OUT_DIR"

if [ "$FORCE" -ne 1 ] &&
   [ -s "$OUT_DIR/ca.crt" ] &&
   [ -s "$OUT_DIR/server.crt" ] &&
   [ -s "$OUT_DIR/server.key" ]; then
  echo "Certificates already exist in $OUT_DIR (use --force to replace)."
  exit 0
fi

umask 077
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

cat > "$WORK/server.ext" <<EOF
basicConstraints=CA:FALSE
keyUsage=digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=IP:${IP},IP:127.0.0.1,DNS:${HOST},DNS:localhost
EOF

openssl genrsa -out "$OUT_DIR/ca.key" 4096
openssl req -x509 -new -key "$OUT_DIR/ca.key" -sha256 -days 3650 \
  -subj "/CN=Arduboy Flash Station CA" \
  -addext "basicConstraints=critical,CA:TRUE" \
  -addext "keyUsage=critical,keyCertSign,cRLSign" \
  -out "$OUT_DIR/ca.crt"

openssl genrsa -out "$OUT_DIR/server.key" 2048
openssl req -new -key "$OUT_DIR/server.key" \
  -subj "/CN=${HOST}" \
  -out "$WORK/server.csr"
openssl x509 -req -in "$WORK/server.csr" \
  -CA "$OUT_DIR/ca.crt" -CAkey "$OUT_DIR/ca.key" -CAcreateserial \
  -out "$OUT_DIR/server.crt" -days 397 -sha256 -extfile "$WORK/server.ext"

chmod 600 "$OUT_DIR/ca.key" "$OUT_DIR/server.key"
chmod 644 "$OUT_DIR/ca.crt" "$OUT_DIR/server.crt"

cat <<EOF
Generated:
  $OUT_DIR/ca.crt       trust this on client devices
  $OUT_DIR/server.crt
  $OUT_DIR/server.key

SAN: IP:${IP}, IP:127.0.0.1, DNS:${HOST}, DNS:localhost

Restart the stack:
  docker compose up -d --force-recreate

Trust ca.crt on each Chrome client, restart Chrome, then open:
  https://${IP}:4900/

If the container runs as uid 1000 and you generated the files as another user:
  sudo chown 1000:1000 "$OUT_DIR/server.key" "$OUT_DIR/server.crt" "$OUT_DIR/ca.crt"
EOF
