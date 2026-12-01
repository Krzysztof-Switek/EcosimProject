#!/usr/bin/env bash
# First installation of the Ecosim Results Explorer on a server (and safe to
# run again: every step checks what is already there). Run as root:
#
#   sudo bash install.sh
#
# Does what deploy/README.md describes, for Ubuntu/Debian (apt) or
# Rocky/Alma/RHEL (dnf, SELinux). Firewall: firewalld or ufw, only if active.
# Never touches: sshd, the TLS certificate and key, /etc/ecosim/ecosim.env once
# it exists, existing accounts or data. Never reloads the firewall (a reload
# would drop rules that were added without --permanent, e.g. for SSH).
set -euo pipefail

REPO=https://github.com/Krzysztof-Switek/EcosimProject.git
DOMAIN=ecosim.mir.gdynia.pl
TLS_CERT=/etc/pki/tls/certs/mir2026all.pem
TLS_KEY=/etc/pki/tls/certs/mir2026.pem
APP=/srv/ecosim/app
INSTALLER=${SUDO_USER:-}

say() { printf '\n== %s\n' "$*"; }
as_ecosim() { sudo -u ecosim -H bash -c "$1"; }
[ "$(id -u)" = 0 ] || { echo "Run as root: sudo bash $0"; exit 1; }

. /etc/os-release
case " ${ID} ${ID_LIKE:-} " in
  *" rhel "*|*" fedora "*|*" centos "*|*" rocky "*|*" almalinux "*) FAMILY=rhel ;;
  *" debian "*|*" ubuntu "*) FAMILY=debian ;;
  *) echo "Unsupported system: ${PRETTY_NAME}"; exit 1 ;;
esac
say "System: ${PRETTY_NAME} (${FAMILY})"

for f in "$TLS_CERT" "$TLS_KEY"; do
  [ -f "$f" ] || { echo "Missing $f (certificate from IT) -- nginx would not start."; exit 1; }
done

say "1. System packages"
node_ok() { command -v node >/dev/null && [ "$(node -p 'process.versions.node.split(".")[0]')" -ge 18 ]; }
if [ "$FAMILY" = rhel ]; then
  dnf install -y nginx git curl tar policycoreutils-python-utils
  if ! node_ok; then
    dnf module reset -y nodejs >/dev/null 2>&1 || true
    dnf module enable -y nodejs:20 >/dev/null 2>&1 || true   # RHEL 8/9; RHEL 10 has no modules
    dnf install -y nodejs npm
  fi
else
  # No questions (package config, service restarts); wait for unattended-upgrades.
  export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l
  APT="apt-get -y -o DPkg::Lock::Timeout=600"
  $APT update
  $APT install nginx git curl ca-certificates
  node_ok || $APT install nodejs npm     # Ubuntu 24.04: Node 18 (Vite 5 needs 18+)
fi
node_ok || { echo "Node.js 18+ is needed to build the frontend."; exit 1; }

say "2. User, folders, uv"
id ecosim >/dev/null 2>&1 || useradd --system --create-home --shell /bin/bash ecosim
mkdir -p /srv/ecosim/{app,data,profile,python,bin} /etc/ecosim
chown ecosim:ecosim /srv/ecosim /srv/ecosim/{app,profile,python,bin}
chmod 755 /srv/ecosim
chmod 750 /srv/ecosim/profile           # accounts, sessions, caches: service only
# data: uploaded by the installing account (WinSCP/rsync), read by the service
chown ecosim:ecosim /srv/ecosim/data && chmod 2775 /srv/ecosim/data
if [ -n "$INSTALLER" ] && [ "$INSTALLER" != root ]; then usermod -aG ecosim "$INSTALLER"; fi
if [ ! -x /srv/ecosim/bin/uv ]; then
  as_ecosim 'curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/srv/ecosim/bin UV_NO_MODIFY_PATH=1 sh'
fi

say "3. Code"
if [ -d "$APP/.git" ]; then
  echo "already cloned (deploy.sh pulls the latest)"
else
  as_ecosim "git clone $REPO $APP"
fi

say "4. Configuration"
[ -f /etc/ecosim/ecosim.env ] || install -m 644 "$APP/deploy/ecosim.env.example" /etc/ecosim/ecosim.env
install -m 644 "$APP/deploy/ecosim.service" /etc/systemd/system/ecosim.service
if [ "$FAMILY" = rhel ]; then
  install -m 644 "$APP/deploy/nginx-ecosim.conf" /etc/nginx/conf.d/ecosim.conf
else
  install -m 644 "$APP/deploy/nginx-ecosim.conf" /etc/nginx/sites-available/ecosim
  ln -sf ../sites-available/ecosim /etc/nginx/sites-enabled/ecosim
  rm -f /etc/nginx/sites-enabled/default    # only the link; the file stays in sites-available
fi
# sudoers: check a copy first -- a broken file in sudoers.d would break sudo.
tmp=$(mktemp)
echo 'ecosim ALL=(root) NOPASSWD: /usr/bin/systemctl restart ecosim' > "$tmp"
visudo -cf "$tmp" >/dev/null && install -m 440 -o root -g root "$tmp" /etc/sudoers.d/ecosim
rm -f "$tmp"
systemctl daemon-reload

if [ "$FAMILY" = rhel ] && [ "$(getenforce 2>/dev/null)" = Enforcing ]; then
  say "SELinux"
  setsebool -P httpd_can_network_connect 1
  semanage fcontext -l | grep -q '/srv/ecosim/app/frontend/dist' \
    || semanage fcontext -a -t httpd_sys_content_t "/srv/ecosim/app/frontend/dist(/.*)?"
fi

say "5. Build (Python env, frontend) and start"
as_ecosim "cd $APP && bash deploy/deploy.sh"   # also starts the service
if command -v restorecon >/dev/null; then restorecon -R "$APP/frontend/dist"; fi
systemctl enable ecosim
nginx -t
systemctl enable --now nginx
systemctl reload nginx

say "6. Firewall (ports 80, 443)"
if command -v firewall-cmd >/dev/null && firewall-cmd --state >/dev/null 2>&1; then
  # runtime + permanent, no --reload (keeps every rule that is there now)
  firewall-cmd --add-service=http --add-service=https
  firewall-cmd --permanent --add-service=http --add-service=https
elif command -v ufw >/dev/null && ufw status | grep -q 'Status: active'; then
  ufw allow 'Nginx Full'
else
  echo "no active firewall on this server"
fi

say "7. Check"
curl -fsS http://127.0.0.1:8000/health && echo "  <- API" || echo "  !! API not answering: journalctl -u ecosim -n 50"
curl -fsS --resolve "$DOMAIN:443:127.0.0.1" "https://$DOMAIN/api/auth/status" && echo "  <- through nginx (certificate OK)" \
  || echo "  !! nginx: journalctl -u nginx -n 50; /var/log/nginx/error.log"

ecosim_cli() {
  as_ecosim "set -a; . /etc/ecosim/ecosim.env; cd $APP && PYTHONPATH=backend .venv/bin/python -m ecosim.cli $*"
}
if ! ecosim_cli auth status | grep -q '(admin)'; then
  say "8. Administrator account"
  if [ -t 0 ]; then
    ecosim_cli auth set-user admin --role admin
  else
    echo "No administrator yet -- see deploy/README.md, step 6."
  fi
fi
ecosim_cli auth status

say "Done: https://$DOMAIN"
[ -n "$INSTALLER" ] && echo "($INSTALLER is now in group ecosim: log in again to upload into /srv/ecosim/data)"
true
