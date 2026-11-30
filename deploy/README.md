# Wdrożenie na serwer `ecosim.mir.gdynia.pl` (nginx, systemd)

Aplikacja na serwerze: nginx serwuje zbudowany frontend (`frontend/dist`) i przekazuje
`/api/` do backendu, który słucha tylko na `127.0.0.1:8000`. Dostęp wyłącznie po
zalogowaniu (`backend/ecosim/core/auth.py`), dwie role:

- **admin** — wszystko, w tym źródła danych, przeglądanie folderów serwera, paczki obszarów;
- **tester** — przeglądanie, liczenie, eksport, zapisywanie obszarów; bez zmian w źródłach
  danych i paczkach (kafelki wyszarzone, API odpowiada 403).

Serwer MIR: IP 153.19.105.85, SSH spoza sieci MIR tylko przez VPN. Certyfikat od IT:
`/etc/pki/tls/certs/mir2026all.pem`, klucz `/etc/pki/tls/certs/mir2026.pem` (już wpisane w
`nginx-ecosim.conf` — certbot niepotrzebny).

| Plik | Gdzie na serwerze |
|---|---|
| `ecosim.env.example` | `/etc/ecosim/ecosim.env` |
| `ecosim.service` | `/etc/systemd/system/ecosim.service` |
| `nginx-ecosim.conf` | RHEL/Rocky/Alma: `/etc/nginx/conf.d/ecosim.conf`; Ubuntu: `/etc/nginx/sites-available/ecosim` (+ link w `sites-enabled`) |
| `deploy.sh` | uruchamiany z `/srv/ecosim/app` przy każdej aktualizacji |

## Najszybciej: jeden skrypt z tego komputera

`install.sh` robi kroki 1–8 poniżej (rozpoznaje RHEL/Rocky/Alma albo Ubuntu, można go
uruchamiać ponownie). Z Windows, przy skrócie `ecosim-mir` w `~/.ssh/config` (klucz
`id_ed25519_ecosim_mir`; spoza sieci MIR najpierw VPN):

```powershell
scp deploy\install.sh ecosim-mir:~/
ssh -t ecosim-mir "sudo bash ~/install.sh"     # hasło do sudo; na końcu zapyta o hasło konta admin
```

Jednorazowe dodanie klucza na serwer (wpisuje się wtedy hasło do konta na serwerze):

```powershell
type $HOME\.ssh\id_ed25519_ecosim_mir.pub | ssh kswitek@153.19.105.85 "umask 077; mkdir -p ~/.ssh; cat >> ~/.ssh/authorized_keys"
```

## 0. Rozpoznanie serwera (najpierw)

```bash
cat /etc/os-release | head -3; getenforce 2>/dev/null; nproc; free -h | head -2
df -h / /srv 2>/dev/null; sudo -n true && echo "sudo OK"
ls -l /etc/pki/tls/certs/mir2026*.pem; nginx -v 2>&1; node -v 2>&1; git --version
sudo firewall-cmd --list-services 2>/dev/null || sudo ufw status 2>/dev/null
```

## 1. Pakiety systemowe

```bash
# Rocky / Alma / RHEL 9
sudo dnf install -y nginx git curl tar policycoreutils-python-utils
sudo dnf module install -y nodejs:20      # Node tylko do zbudowania frontendu

# Ubuntu / Debian (zamiast powyższego)
# sudo apt update && sudo apt install -y nginx git curl   + Node 20 z NodeSource
```

## 2. Użytkownik, katalogi, uv

```bash
sudo useradd --system --create-home --shell /bin/bash ecosim
sudo mkdir -p /srv/ecosim/{app,data,profile,python,bin} /etc/ecosim
sudo chown -R ecosim:ecosim /srv/ecosim

# uv do /srv/ecosim/bin (Python 3.12 pobierze sam do /srv/ecosim/python) -- nie do
# katalogu domowego, bo usługa nie ma dostępu do katalogów domowych (ProtectHome)
sudo -u ecosim bash -c 'curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/srv/ecosim/bin UV_NO_MODIFY_PATH=1 sh'
```

## 3. Kod i konfiguracja

```bash
sudo -u ecosim git clone https://github.com/Krzysztof-Switek/EcosimProject.git /srv/ecosim/app

sudo cp /srv/ecosim/app/deploy/ecosim.env.example /etc/ecosim/ecosim.env
sudo cp /srv/ecosim/app/deploy/ecosim.service /etc/systemd/system/
sudo cp /srv/ecosim/app/deploy/nginx-ecosim.conf /etc/nginx/conf.d/ecosim.conf    # RHEL
#  Ubuntu: sudo cp ... /etc/nginx/sites-available/ecosim && sudo ln -s ../sites-available/ecosim /etc/nginx/sites-enabled/

# klucz TLS czytelny tylko dla roota (nginx czyta go przy starcie jako root)
sudo chmod 600 /etc/pki/tls/certs/mir2026.pem

# restart usługi bez hasła -- dla deploy.sh
echo 'ecosim ALL=(root) NOPASSWD: /usr/bin/systemctl restart ecosim' | sudo tee /etc/sudoers.d/ecosim
sudo chmod 440 /etc/sudoers.d/ecosim
```

## 4. SELinux (tylko RHEL/Rocky/Alma, gdy `getenforce` = Enforcing)

```bash
# nginx może łączyć się z backendem na 127.0.0.1:8000
sudo setsebool -P httpd_can_network_connect 1
# nginx może czytać zbudowany frontend
sudo semanage fcontext -a -t httpd_sys_content_t "/srv/ecosim/app/frontend/dist(/.*)?"
# (restorecon -- po budowie w kroku 5)
```

## 5. Budowa i start

```bash
sudo -u ecosim bash -c 'cd /srv/ecosim/app && bash deploy/deploy.sh'
sudo restorecon -Rv /srv/ecosim/app/frontend/dist 2>/dev/null   # RHEL z SELinux
sudo systemctl enable --now ecosim
sudo nginx -t && sudo systemctl enable --now nginx && sudo systemctl reload nginx
```

## 6. Konta (hasło podaje się interaktywnie, min. 10 znaków); najpierw administrator

```bash
ecosim_cli() { sudo -u ecosim bash -c "set -a; . /etc/ecosim/ecosim.env; cd /srv/ecosim/app && \
  PYTHONPATH=backend .venv/bin/python -m ecosim.cli $*"; }
ecosim_cli auth set-user admin --role admin
ecosim_cli auth set-user sweden --role tester    # konto(a) testerów
ecosim_cli auth status                           # lista kont
```

## 7. Firewall

IT wystawiło serwer na zewnątrz; na samym serwerze trzeba jeszcze otworzyć 80 i 443:

```bash
sudo firewall-cmd --permanent --add-service=http --add-service=https && sudo firewall-cmd --reload   # RHEL
# Ubuntu: sudo ufw allow OpenSSH && sudo ufw allow 'Nginx Full' && sudo ufw enable
```

## 8. Sprawdzenie

```bash
curl -s http://127.0.0.1:8000/health                       # {"status":"ok",...}
curl -s https://ecosim.mir.gdynia.pl/api/auth/status       # {"enabled":true,...}
sudo journalctl -u ecosim -n 50 --no-pager                 # log backendu
```

## Dane

Dane modelu i paczki obszarów (`Mapy_ICES_Ecospace.zip`, `Mapy_zarzadzania_Ecospace.zip`)
kopiuje się do `/srv/ecosim/data` (WinSCP albo `rsync`), potem w aplikacji (konto admin):
„Model output data” → wskazać folder, „Reference areas” → wskazać zip. Przed wysłaniem
z Windows mapy z OneDrive muszą być pobrane na dysk („Zawsze zachowuj na tym urządzeniu”),
inaczej WinSCP wyśle puste pliki-zaślepki albo przerwie kopiowanie.

```bash
sudo chown -R ecosim:ecosim /srv/ecosim/data    # po wgraniu przez konto kswitek
```

## Aktualizacja

```bash
sudo -u ecosim bash -c 'cd /srv/ecosim/app && bash deploy/deploy.sh'
```

## Bezpieczeństwo — co jest ustawione

- `ECOSIM_REQUIRE_AUTH=1`: bez `auth.json` aplikacja jest zablokowana, a nie otwarta.
- Hasła tylko jako hash scrypt w `/srv/ecosim/profile/profiles/default/auth.json` (prawa 600).
  Nowe hasło konta (`auth set-user`) albo usunięcie konta (`auth remove-user`) kończy jego sesje.
- Sesja: ciasteczko HttpOnly, SameSite=Strict, Secure (HTTPS), ważne 12 h.
- Limit: 5 nieudanych logowań z jednego adresu na 15 minut.
- `ECOSIM_BROWSE_ROOT`: przeglądarka folderów w aplikacji widzi tylko `/srv/ecosim/data`.
- `ECOSIM_DISABLE_R=1`: analizy R wyłączone (skrypt R działałby z prawami serwera).
- systemd: usługa może pisać tylko do `/srv/ecosim/profile`.
- Wszyscy zalogowani dzielą jeden profil (aktywne źródło danych, zapisane obszary).
