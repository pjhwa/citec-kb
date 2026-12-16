#!/usr/bin/env bash
# 자체 서명 인증서 생성 (시험/임시용). 운영은 사내 CA 발급 인증서를 certs/tls.crt, certs/tls.key 로 둔다.
# 사용: scripts/make_tls_cert.sh <호스트명 또는 IP> [추가 SAN ...] [--days N]
#   예: scripts/make_tls_cert.sh kb.citec.local 70.222.78.8
set -euo pipefail
DAYS=397
SANS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --days) DAYS="$2"; shift 2;;
    -h|--help) sed -n '2,5p' "$0"; exit 0;;
    *) SANS+=("$1"); shift;;
  esac
done
[ ${#SANS[@]} -ge 1 ] || { echo "호스트명 또는 IP를 1개 이상 지정하세요." >&2; exit 2; }
OUT="$(cd "$(dirname "$0")/.." && pwd)/certs"
mkdir -p "$OUT"
if [ -e "$OUT/tls.key" ] || [ -e "$OUT/tls.crt" ]; then
  echo "이미 $OUT/tls.crt|tls.key 가 있습니다. 덮어쓰지 않습니다(필요하면 직접 지우세요)." >&2; exit 1
fi
san_list=""
for s in "${SANS[@]}"; do
  if [[ "$s" =~ ^[0-9.]+$ || "$s" == *:* ]]; then t="IP:$s"; else t="DNS:$s"; fi
  san_list="${san_list:+$san_list,}$t"
done
umask 077
openssl req -x509 -newkey rsa:2048 -nodes -sha256 -days "$DAYS" \
  -keyout "$OUT/tls.key" -out "$OUT/tls.crt" \
  -subj "/CN=${SANS[0]}" -addext "subjectAltName=$san_list"
chmod 644 "$OUT/tls.crt"; chmod 640 "$OUT/tls.key"
echo "생성: $OUT/tls.crt (SAN: $san_list, ${DAYS}일)"
echo "자체 서명이므로 클라이언트는 이 crt를 신뢰해야 합니다(NODE_EXTRA_CA_CERTS 등)."
