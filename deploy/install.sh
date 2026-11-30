#!/usr/bin/env bash
# First installation of the Ecosim Results Explorer on a server (and safe to
# run again: every step checks what is already there). Run as root:
#
#   sudo bash install.sh
#
# Does what deploy/README.md describes, for Rocky/Alma/RHEL (dnf, SELinux,
# firewalld) or Ubuntu/Debian (apt, ufw). Never overwrites /etc/ecosim/ecosim.env
# once it exists, and never touches existing accounts or data.
set -euo pipefail

REPO=https://github.com/Krzysztof-Switek/EcosimProject.git
DOMAIN=ecosim.mir.gdynia.pl
TLS_KEY=/etc/pki/tls/certs/mir2026.pem
APP=/srv/ecosim/app
INSTALLER=${SUDO_USER:-}

say() { printf '\n== %s\n' "$*"; }
[ "$(id -u)" = 0 ] || { echo "Run as root: sudo bash $0"; exit 1; }

. /etc/os-release
case " ${ID} ${ID_LIKE:-} " in
  *" rhel "*|*" fedora "*|*" centos "*|*" rocky "*|*" almalinux "*) FAMILY=rhel ;;
  *" debian "*|*" ubuntu "*) FAMILY=debian ;;
  *) echo "Unsupported system: ${PRETTY_NAME}"; exit 1 ;;
esac
say "System: ${PRETTY_NAME} (${FAMILY})"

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
  apt-get update
  apt-get install -y nginx git curl
  node_ok || apt-get install -y nodejs npm
fi
node_ok || { echo "Node.js 18+ is needed to build the frontend."; exit 1; }

say "2. User, folders, uv"
id ecosim >/dev/null 2>&1 || useradd --system --create-home --shell /bin/bash ecosim
mkdir -p /srv/ecosim/{app,data,profile,python,bin} /etc/ecosim
chown ecosim:ecosim /srv/ecosim /srv/ecosim/{app,profile,python,bin}
# data: uploaded by the installing account (WinSCP/rsync), read by the service
chown ecosim:ecosim /srv/ecosim/data && chmod 2775 /srv/ecosim/data
[ -n "$INSTALLER" ] && [ "$INSTALLER" != root ] && usermod -aG ecosim "$INSTALLER"
if [ ! -x /srv/ecosim/bin/uv ]; then
  sudo -u ecosim bash -c 'curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/srv/ecosim/bin UV_NO_MODIFY_PATH=1 sh'
fi

say "3. Code"
if [ -d "$APP/.git" ]; then
  echo "already cloned (deploy.sh pulls the latest)"
else
  sudo -u ecosim git clone "$REPO" "$APP"
fi

say "4. Configuration"
[ -f /etc/ecosim/ecosim.env ] || cp "$APP/deploy/ecosim.env.example" /etc/ecosim/ecosim.env
cp "$APP/deploy/ecosim.service" /etc/systemd/system/ecosim.service
if [ "$FAMILY" = rhel ]; then
  cp "$APP/deploy/nginx-ecosim.conf" /etc/nginx/conf.d/ecosim.conf
else
  cp "$APP/deploy/nginx-ecosim.conf" /etc/nginx/sites-available/ecosim
  ln -sf ../sites-available/ecosim /etc/nginx/sites-enabled/ecosim
  rm -f /etc/nginx/sites-enabled/default
fi
[ -f "$TLS_KEY" ] && chmod 600 "$TLS_KEY"
echo 'ecosim ALL=(root) NOPASSWD: /usr/bin/systemctl restart ecosim' > /etc/sudoers.d/ecosim
chmod 440 /etc/sudoers.d/ecosim
visudo -cf /etc/sudoers.d/ecosim >/dev/null
systemctl daemon-reload

if [ "$FAMILY" = rhel ] && [ "$(getenforce 2>/dev/null)" = Enforcing ]; then
  say "SELinux"
  setsebool -P httpd_can_network_connect 1
  semanage fcontext -l | grep -q '/srv/ecosim/app/frontend/dist' \
    || semanage fcontext -a -t httpd_sys_content_t "/srv/ecosim/app/frontend/dist(/.*)?"
fi

say "5. Build (Python env, frontend) and start"
sudo -u ecosim bash -c "cd $APP && bash deploy/deploy.sh" || true   # its restart needs the unit enabled below
command -v restorecon >/dev/null && restorecon -R "$APP/frontend/dist" || true
systemctl enable --now ecosim
systemctl restart ecosim
nginx -t
systemctl enable --now nginx
systemctl reload nginx

say "6. Firewall"
if command -v firewall-cmd >/dev/null && firewall-cmd --state >/dev/null 2>&1; then
  firewall-cmd --permanent --add-service=http --add-service=https && firewall-cmd --reload
elif command -v ufw >/dev/null && ufw status | grep -q active; then
  ufw allow 'Nginx Full'
else
  echo "no active firewall on this server"
fi

say "7. Check"
for _ in $(seq 1 30); do curl -fsS http://127.0.0.1:8000/health >/dev/null 2>&1 && break; sleep 1; done
curl -fsS http://127.0.0.1:8000/health && echo "  <- API"
curl -fsSk "https://127.0.0.1/api/auth/status" -H "Host: $DOMAIN" && echo "  <- through nginx"

ecosim_cli() {
  sudo -u ecosim bash -c "set -a; . /etc/ecosim/ecosim.env; cd $APP && PYTHONPATH=backend .venv/bin/python -m ecosim.cli $*"
}
if ! ecosim_cli auth status | grep -q '(admin)'; then
  say "8. Administrator account"
  if [ -t 0 ]; then
    ecosim_cli auth set-user admin --role admin
  else
    echo "No administrator yet -- run: sudo -u ecosim ... ecosim.cli auth set-user admin --role admin (deploy/README.md, step 6)"
  fi
fi
ecosim_cli auth status

say "Done: https://$DOMAIN"
