#!/usr/bin/env bash
#
# Install the system packages StreamLens needs on Ubuntu 22.04 or 24.04, before
# deploy/install.sh. Safe to re-run: anything already present at a usable version is kept.
#
#   sudo deploy/prereqs-ubuntu.sh                 # Python 3.12+, Node 22, nginx 1.30.7, ffmpeg, ...
#   sudo deploy/prereqs-ubuntu.sh --with-bento4   # also mp4decrypt, for cbcs DRM channels
#
# Python: 24.04 ships 3.12 and is used as it is. 22.04 ships 3.10, which is too old, so
# 3.12 comes from the deadsnakes PPA and install.sh picks it up as python3.12.
# nginx: exactly NGINX_VERSION (1.30.7), from nginx.org's own repository, pinned and held so
# apt never moves it. An nginx at any other version is replaced by it, keeping /etc/nginx as it
# is (other sites on this machine keep working) after a backup to /var/backups.
# Node: Ubuntu's own nodejs is 12 (22.04) or 18 (24.04); the frontend build needs 20+, so
# Node 22 comes from NodeSource.
# Chromium's libraries for PDF export are installed by install.sh, through Playwright.
set -euo pipefail

WITH_BENTO4=0
BENTO4_VERSION="${BENTO4_VERSION:-1-6-0-641}"
NGINX_VERSION="${NGINX_VERSION:-1.30.7}"
for arg in "$@"; do
  case "$arg" in
    --with-bento4) WITH_BENTO4=1 ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

log() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
fail() { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || fail "Run this as root (sudo)."
# shellcheck disable=SC1091
. /etc/os-release
[ "${ID:-}" = "ubuntu" ] || echo "note: written for Ubuntu; this is ${PRETTY_NAME:-unknown}."

export DEBIAN_FRONTEND=noninteractive

log "Base packages"
apt-get update -q
apt-get install -y -q ca-certificates curl gnupg git rsync iproute2 unzip \
  build-essential ffmpeg mysql-client

# --- Python 3.12+ -----------------------------------------------------------
python_ok() { "$1" -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null; }

if command -v python3 >/dev/null && python_ok python3; then
  log "Python $(python3 -V 2>&1 | cut -d' ' -f2) is new enough"
  apt-get install -y -q python3-venv python3-dev
else
  log "Python 3.12 from the deadsnakes PPA (this release ships $(python3 -V 2>&1 || echo none))"
  apt-get install -y -q software-properties-common
  add-apt-repository -y ppa:deadsnakes/ppa
  apt-get update -q
  apt-get install -y -q python3.12 python3.12-venv python3.12-dev
fi

# --- nginx, exactly NGINX_VERSION -----------------------------------------------
# Ubuntu's own nginx is 1.18 (22.04) or 1.24 (24.04). nginx.org publishes every stable release
# per Ubuntu codename; its package includes conf.d/*.conf and carries auth_request.
nginx_version() { nginx -v 2>&1 | sed -nE 's|.*nginx/([0-9.]+).*|\1|p'; }

CODENAME="${VERSION_CODENAME:-$(lsb_release -cs 2>/dev/null || true)}"
[ -n "$CODENAME" ] || fail "Cannot tell this Ubuntu release's codename (VERSION_CODENAME)."
NGINX_PACKAGE="nginx=${NGINX_VERSION}-1~${CODENAME}"

backup=""
current="$(command -v nginx >/dev/null && nginx_version || true)"
if [ "$current" = "$NGINX_VERSION" ]; then
  log "nginx $NGINX_VERSION already installed"
  apt-mark hold nginx >/dev/null 2>&1 || true
else
  if [ -n "$current" ] && ! dpkg -S "$(command -v nginx)" >/dev/null 2>&1; then
    fail "nginx $current at $(command -v nginx) is not managed by apt (built from source?). Remove it, or set NGINX_VERSION=$current to keep it, then re-run."
  fi
  log "nginx $NGINX_VERSION from nginx.org (installed: ${current:-none})"
  install -d -m 755 /usr/share/keyrings
  curl -fsSL https://nginx.org/keys/nginx_signing.key |
    gpg --dearmor --yes -o /usr/share/keyrings/nginx-archive-keyring.gpg
  echo "deb [signed-by=/usr/share/keyrings/nginx-archive-keyring.gpg] https://nginx.org/packages/ubuntu ${CODENAME} nginx" \
    > /etc/apt/sources.list.d/nginx.list
  printf 'Package: *\nPin: origin nginx.org\nPin: release o=nginx\nPin-Priority: 900\n' \
    > /etc/apt/preferences.d/99nginx
  apt-get update -q
  apt-cache show "$NGINX_PACKAGE" >/dev/null 2>&1 ||
    fail "nginx.org has no $NGINX_PACKAGE. Check that this machine reaches https://nginx.org/packages/."
  if [ -d /etc/nginx ]; then
    backup="/var/backups/nginx-$(date +%Y%m%d-%H%M%S).tar.gz"
    mkdir -p /var/backups
    tar -czf "$backup" -C /etc nginx
    log "Backed up /etc/nginx to $backup"
  fi
  apt-mark unhold nginx >/dev/null 2>&1 || true
  # --force-confold keeps the nginx.conf and sites this machine already has.
  apt-get install -y -q --allow-downgrades -o Dpkg::Options::=--force-confold "$NGINX_PACKAGE"
  apt-mark hold nginx >/dev/null
  if [ -n "$backup" ]; then
    # nginx.org's package writes its own nginx.conf over Ubuntu's (a different package owned
    # it, so --force-confold does not apply), and that one has no sites-enabled include: every
    # other site on this machine would go dark. The configuration this machine had is put back.
    tar -xzf "$backup" -C /etc
    tar -tzf "$backup" | grep -qx 'nginx/conf.d/default.conf' || rm -f /etc/nginx/conf.d/default.conf
    # Ubuntu's dynamic modules left with its packages; a link to one stops nginx from starting.
    for link in /etc/nginx/modules-enabled/*.conf; do
      [ -e "$link" ] || { [ -L "$link" ] && echo "note: removing $link, its module left with Ubuntu's nginx" && rm -f "$link"; }
    done
    log "Restored this machine's nginx configuration over the package's"
  fi
fi
installed="$(nginx_version)"
[ "$installed" = "$NGINX_VERSION" ] || fail "nginx reports ${installed:-nothing} after the install, not $NGINX_VERSION."
mkdir -p /etc/nginx/snippets /etc/nginx/conf.d
if ! nginx -t; then
  fail "nginx $NGINX_VERSION is installed but rejects the existing configuration (above). A common cause is an Ubuntu modules-enabled entry for a module nginx.org does not ship. ${backup:+The previous /etc/nginx is in $backup.}"
fi
systemctl enable nginx >/dev/null 2>&1 || true
# A replaced binary only serves once the service restarts; an unchanged one is left running.
if [ "$current" != "$NGINX_VERSION" ]; then systemctl restart nginx; fi
log "nginx $(nginx_version), held at that version (apt-mark showhold)"

# --- Node 20+ ---------------------------------------------------------------
node_major() { node --version 2>/dev/null | sed -E 's/^v([0-9]+).*/\1/'; }

if [ "$(node_major || echo 0)" -ge 20 ] 2>/dev/null; then
  log "Node $(node --version) is new enough"
else
  log "Node 22 from NodeSource"
  curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
  apt-get install -y -q nodejs
fi

# --- Bento4 mp4decrypt (optional) ---------------------------------------------
# Not packaged by Ubuntu. Only cbcs-protected channels need it; cenc is decrypted in process.
if [ "$WITH_BENTO4" -eq 1 ]; then
  if command -v mp4decrypt >/dev/null; then
    log "mp4decrypt is already installed"
  else
    log "Bento4 $BENTO4_VERSION"
    workdir="$(mktemp -d)"
    curl -fsSL -o "$workdir/bento4.zip" \
      "https://www.bok.net/Bento4/binaries/Bento4-SDK-${BENTO4_VERSION}.x86_64-unknown-linux.zip"
    unzip -q "$workdir/bento4.zip" -d "$workdir"
    install -m 755 "$workdir"/Bento4-SDK-*/bin/mp4decrypt /usr/local/bin/mp4decrypt
    rm -rf "$workdir"
  fi
fi

log "Done"
for tool in python3 python3.12 node npm nginx ffmpeg rsync mysql mp4decrypt; do
  if command -v "$tool" >/dev/null; then
    printf '  %-11s %s\n' "$tool" "$(command -v "$tool")"
  fi
done
echo "Next: sudo deploy/install.sh"
