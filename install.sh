#!/usr/bin/env bash
# Install or update pdf2epub on a Linux VPS with one command:
#   curl -fsSL https://raw.githubusercontent.com/doquanganh/Pdf2epub/main/install.sh | sudo bash
# Optional variables (put them right before "bash", e.g. "... | sudo DOMAIN=sach.example.com bash"):
#   DOMAIN=sach.example.com    your own domain (default: <ip>.sslip.io, free HTTPS without buying a domain)
#   APP_PASSWORD=...           site password (default: random, kept across updates)
#   ANTHROPIC_API_KEY=sk-ant-… server-side key (default: none, type the key on the site each run)
#   NO_HTTPS=1                 plain http on port 8000, no Caddy
# Re-running the command updates the app and keeps books, history and password.
set -euo pipefail

REPO=https://github.com/doquanganh/Pdf2epub.git
DIR=/opt/pdf2epub
say() { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }
die() { printf '\n\033[1;31mLỖI: %s\033[0m\n' "$*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "Cần chạy bằng root: thêm 'sudo' trước 'bash'"

say "Cài Docker và git (nếu chưa có)"
if ! command -v git >/dev/null || ! command -v curl >/dev/null; then
  if command -v apt-get >/dev/null; then apt-get update -qq && apt-get install -y -qq git curl
  elif command -v dnf >/dev/null; then dnf install -y -q git curl
  elif command -v yum >/dev/null; then yum install -y -q git curl
  else die "Không tìm thấy apt/dnf/yum để cài git"; fi
fi
command -v docker >/dev/null || curl -fsSL https://get.docker.com | sh
systemctl enable --now docker >/dev/null 2>&1 || true

say "Tải mã nguồn"
if [ -d "$DIR/.git" ]; then git -C "$DIR" pull -q --ff-only; else git clone -q --depth 1 "$REPO" "$DIR"; fi
cd "$DIR"

# settings persist in .env (root-only) so updates keep the same password and session key
touch .env && chmod 600 .env
get() { grep -s "^$1=" .env | cut -d= -f2- || true; }
set_env() { { grep -v "^$1=" .env || true; } > .env.tmp; echo "$1=$2" >> .env.tmp; mv .env.tmp .env; chmod 600 .env; }
rand() { tr -dc "$1" </dev/urandom | head -c "$2" || true; }
PASS=${APP_PASSWORD:-$(get APP_PASSWORD)}
PASS=${PASS:-$(rand 'A-Za-z0-9' 16)}
set_env APP_PASSWORD "$PASS"
[ -n "${ANTHROPIC_API_KEY:-}" ] && set_env ANTHROPIC_API_KEY "$ANTHROPIC_API_KEY"
[ -n "$(get SECRET_KEY)" ] || set_env SECRET_KEY "$(rand 'a-f0-9' 64)"

say "Build ứng dụng (lần đầu mất vài phút)"
docker build -q -t pdf2epub . >/dev/null
docker network create pdf2epub-net >/dev/null 2>&1 || true
docker rm -f pdf2epub pdf2epub-caddy >/dev/null 2>&1 || true

port_busy() { ss -ltnH "sport = :$1" 2>/dev/null | grep -q .; }
HTTPS=1
if [ "${NO_HTTPS:-}" = 1 ]; then HTTPS=0
elif port_busy 80 || port_busy 443; then
  echo "Cổng 80/443 đang có chương trình khác dùng -> chạy http ở cổng 8000"; HTTPS=0
fi

IP=$(curl -fsS4 --max-time 10 https://api.ipify.org 2>/dev/null || hostname -I | awk '{print $1}')

if [ "$HTTPS" = 1 ]; then
  HOST=${DOMAIN:-${IP//./-}.sslip.io}
  set_env COOKIE_SECURE 1
  docker run -d --name pdf2epub --restart unless-stopped --network pdf2epub-net \
    -v pdf2epub-data:/data --env-file .env pdf2epub >/dev/null
  docker run -d --name pdf2epub-caddy --restart unless-stopped --network pdf2epub-net \
    -p 80:80 -p 443:443 -v pdf2epub-caddy:/data caddy:2 \
    caddy reverse-proxy --from "$HOST" --to pdf2epub:8000 >/dev/null
  URL="https://$HOST"; OPEN="80 443"
else
  set_env COOKIE_SECURE 0
  docker run -d --name pdf2epub --restart unless-stopped --network pdf2epub-net -p 8000:8000 \
    -v pdf2epub-data:/data --env-file .env pdf2epub >/dev/null
  URL="http://$IP:8000"; OPEN="8000"
fi

if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then
  for p in $OPEN; do ufw allow "$p/tcp" >/dev/null; done
fi
if command -v firewall-cmd >/dev/null && firewall-cmd --state >/dev/null 2>&1; then
  for p in $OPEN; do firewall-cmd -q --permanent --add-port="$p/tcp"; done
  firewall-cmd -q --reload
fi

say "Kiểm tra"
ok=0
for _ in $(seq 1 30); do
  if docker exec pdf2epub python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/me')" >/dev/null 2>&1; then ok=1; break; fi
  sleep 2
done
[ "$ok" = 1 ] || die "Ứng dụng chưa chạy. Xem lỗi: sudo docker logs pdf2epub"

cat <<EOF

=============================================
  pdf2epub đã chạy
  Địa chỉ:   $URL
  Mật khẩu:  $PASS
=============================================
- Bản https lần đầu có thể cần ~1 phút để cấp chứng chỉ.
- Không vào được: mở cổng $OPEN (TCP) trong tường lửa / Security group của nhà cung cấp VPS.
- Cập nhật bản mới: chạy lại đúng lệnh cài (sách, lịch sử, mật khẩu được giữ).
- Xem lại mật khẩu: sudo grep APP_PASSWORD $DIR/.env
- Xem log:          sudo docker logs -f pdf2epub
EOF
