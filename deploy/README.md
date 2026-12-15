# Wdrożenie na serwer `ecosim.mir.gdynia.pl` (nginx, systemd)

Aplikacja na serwerze: nginx serwuje zbudowany frontend (`frontend/dist`) i przekazuje
`/api/` do backendu, który słucha tylko na `127.0.0.1:8000`. Dostęp wyłącznie po
zalogowaniu (`backend/ecosim/core/auth.py`). Każde konto ma własny profil: własny aktywny
model, własne zapisane obszary, własne dane. Trzy role:

| Rola | Dane wspólne (`/srv/ecosim/data/shared`) | Własne dane (`/srv/ecosim/data/users/<login>`) | Foldery innych | Paczki obszarów |
|---|---|---|---|---|
| **admin** | dodaje i usuwa (widzą je wszyscy) | — | widzi | zmienia |
| **superuser** | używa | dodaje i usuwa | widzi, może podpiąć dla siebie | używa |
| **tester** | używa | dodaje i usuwa | nie widzi | używa |

Dane wgrywa się w aplikacji: „Model output data” → **Upload to the server** (plik .zip z
przeglądarki, wznawiany po zerwaniu, albo link, który serwer pobiera sam). Archiwum trafia
rozpakowane do `shared/` (admin) albo `users/<login>/` (pozostali). Dla nas (przez VPN) dalej
działa WinSCP/rsync. Foldery zakłada `auth set-user` (i `deploy.sh` przy każdej aktualizacji).
SFTP dla testerów spoza MIR: propozycja dla IT w `SFTP-dla-IT.md`.

Serwer MIR: IP 153.19.105.85, **Ubuntu 24.04 LTS** (4 vCPU, 15 GB RAM), firewall: **firewalld**
(strefa `public`, ufw wyłączony), SSH spoza sieci MIR tylko przez VPN. Certyfikat od IT:
`/etc/pki/tls/certs/mir2026all.pem`, klucz `/etc/pki/tls/certs/mir2026.pem` (już wpisane w
`nginx-ecosim.conf` — certbot niepotrzebny).

| Plik | Gdzie na serwerze |
|---|---|
| `ecosim.env.example` | `/etc/ecosim/ecosim.env` |
| `ecosim.service` | `/etc/systemd/system/ecosim.service` |
| `nginx-ecosim.conf` | RHEL/Rocky/Alma: `/etc/nginx/conf.d/ecosim.conf`; Ubuntu: `/etc/nginx/sites-available/ecosim` (+ link w `sites-enabled`) |
| `deploy.sh` | uruchamiany z `/srv/ecosim/app` przy każdej aktualizacji |

## Najszybciej: jeden skrypt z tego komputera

`install.sh` robi kroki 1–8 poniżej (rozpoznaje Ubuntu albo RHEL/Rocky/Alma, można go
uruchamiać ponownie). Nie rusza sshd, certyfikatu ani klucza TLS, istniejącego
`/etc/ecosim/ecosim.env`, kont ani danych; firewall dostaje tylko `http`/`https`, bez `--reload`. Z Windows, przy skrócie `ecosim-mir` w `~/.ssh/config` (klucz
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

# Ubuntu 24.04 (zamiast powyższego) -- Node 18 z Ubuntu wystarcza (Vite 5)
# sudo DEBIAN_FRONTEND=noninteractive apt-get install -y nginx git curl nodejs npm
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
ecosim_cli auth set-user Maciek --role superuser
ecosim_cli auth set-user sweden --role tester    # konto(a) testerów
ecosim_cli auth set-user <login> --role tester --generate      # losowe hasło tymczasowe, wypisane raz;
                                                 # zmiana obowiązkowa przy pierwszym logowaniu (--temporary: własne hasło tymczasowe)
ecosim_cli auth status                           # lista kont i ich folderów
ecosim_cli auth folders                          # foldery dla kont założonych wcześniej
```

## 7. Firewall

IT wystawiło serwer na zewnątrz; na samym serwerze trzeba jeszcze otworzyć 80 i 443.
Na serwerze MIR działa firewalld (także na Ubuntu) -- **nie** włączać ufw obok niego i nie
robić `--reload` (zrzuciłby reguły dodane bez `--permanent`, w tym być może SSH):

```bash
sudo firewall-cmd --add-service=http --add-service=https               # od razu
sudo firewall-cmd --permanent --add-service=http --add-service=https   # po restarcie
```

## 8. Sprawdzenie

```bash
curl -s http://127.0.0.1:8000/health                       # {"status":"ok",...}
curl -s https://ecosim.mir.gdynia.pl/api/auth/status       # {"enabled":true,...}
sudo journalctl -u ecosim -n 50 --no-pager                 # log backendu
```

## Dane

**Przez aplikację** (`backend/ecosim/uploads/`): plik wysyłany jest kawałkami po 50 MB
(protokół tus); po zerwaniu połączenia lub zamknięciu przeglądarki wysyłka rusza od ostatniego
kawałka (ten sam plik wybrany ponownie). Link: serwer pobiera sam, wznawia (HTTP Range),
nie łączy się z adresami prywatnymi ani z `ECOSIM_LINK_DENY_NETS`. W trakcie: pliki w
`/srv/ecosim/data/.incoming/` (porzucone usuwane po 14 dniach). Limit jednego archiwum:
`ECOSIM_UPLOAD_MAX_GB` (domyślnie 150). Zawsze zostaje 5 GB wolnego miejsca: wysyłka albo
rozpakowanie zatrzymuje się wcześniej. Archiwum z jednym folderem w środku staje się tym folderem.

**Przez WinSCP/rsync** (VPN): dane modelu i paczki obszarów (`Mapy_ICES_Ecospace.zip`, `Mapy_zarzadzania_Ecospace.zip`)
kopiuje się do `/srv/ecosim/data` (WinSCP albo `rsync`), potem w aplikacji (konto admin):
„Model output data” → wskazać folder, „Reference areas” → wskazać zip. Przed wysłaniem
z Windows mapy z OneDrive muszą być pobrane na dysk („Zawsze zachowuj na tym urządzeniu”),
inaczej WinSCP wyśle puste pliki-zaślepki albo przerwie kopiowanie.

Folder ma grupę `ecosim` i bit setgid, a `install.sh` dodaje konto instalującego do grupy
`ecosim` (działa po ponownym zalogowaniu), więc pliki wgrane przez `kswitek` usługa czyta bez
`chown`.

## Aktualizacja

```bash
sudo -u ecosim bash -c 'cd /srv/ecosim/app && bash deploy/deploy.sh'
```

Gdy zmienił się `ecosim.service`, `nginx-ecosim.conf` albo `ecosim.env.example`, trzeba je
przenieść ręcznie (deploy.sh tego nie robi):

```bash
sudo cp deploy/ecosim.service /etc/systemd/system/ && sudo systemctl daemon-reload
sudo cp deploy/nginx-ecosim.conf /etc/nginx/sites-available/ecosim && sudo nginx -t && sudo systemctl reload nginx
# nowe zmienne z ecosim.env.example dopisać do /etc/ecosim/ecosim.env, potem:
sudo systemctl restart ecosim
```

## Bezpieczeństwo — co jest ustawione

- `ECOSIM_REQUIRE_AUTH=1`: bez `auth.json` aplikacja jest zablokowana, a nie otwarta.
- Hasła tylko jako hash scrypt w `/srv/ecosim/profile/profiles/default/auth.json` (prawa 600).
  Nowe hasło konta (`auth set-user`) albo usunięcie konta (`auth remove-user`) kończy jego sesje.
- Sesja: ciasteczko HttpOnly, SameSite=Strict, Secure (HTTPS), ważne 12 h.
- Limit: 5 nieudanych logowań z jednego adresu na 15 minut.
- `ECOSIM_BROWSE_ROOT`: przeglądarka folderów w aplikacji widzi tylko `/srv/ecosim/data`.
- `ECOSIM_DISABLE_R=1`: analizy R wyłączone (skrypt R działałby z prawami serwera).
- systemd: usługa może pisać tylko do `/srv/ecosim/profile` (prawa 750, tylko `ecosim`) i do
  `/srv/ecosim/data` (wgrane dane; rozpakowanie odrzuca ścieżki `..`/bezwzględne i linki).
- Klucz TLS od IT (`mir2026.pem`) ma prawa 644 -- czytelny dla każdego konta na serwerze.
  nginx czyta go jako root, więc wystarczy `sudo chmod 600 /etc/pki/tls/certs/mir2026.pem`;
  skrypt tego nie robi (to plik IT) -- do uzgodnienia z IT.
- Certyfikat `*.mir.gdynia.pl` jest ważny do **8.01.2027**: po wymianie przez IT tylko
  `sudo systemctl reload nginx`.
- Profil admina (`profiles/default`) to dane wspólne; pozostałe konta: `profiles/user-<login>`.
  Indeks danych wspólnych budowany jest raz, dla wszystkich. Usunięcie konta nie usuwa jego
  folderu ani profilu.
- Login: do 32 znaków, litery bez polskich znaków, cyfry, `.`, `_`, `-` (jest nazwą folderu).
  Wielkość liter ma znaczenie.

## Wycofanie (gdyby coś poszło nie tak)

Instalacja niczego nie nadpisuje poza własnymi plikami, więc wycofanie to ich usunięcie.
Od najlżejszego:

```bash
# 1. Wyłączyć stronę, zostawić wszystko inne (SSH i reszta serwera bez zmian)
sudo systemctl disable --now ecosim
sudo rm /etc/nginx/sites-enabled/ecosim && sudo nginx -t && sudo systemctl reload nginx

# 2. Zamknąć porty
sudo firewall-cmd --remove-service=http --remove-service=https
sudo firewall-cmd --permanent --remove-service=http --remove-service=https

# 3. Usunąć całą instalację (dane w /srv/ecosim/data też -- najpierw skopiować, jeśli potrzebne)
sudo rm -f /etc/systemd/system/ecosim.service /etc/sudoers.d/ecosim            /etc/nginx/sites-available/ecosim && sudo systemctl daemon-reload
sudo rm -rf /etc/ecosim /srv/ecosim
sudo userdel -r ecosim; sudo gpasswd -d kswitek ecosim 2>/dev/null; sudo groupdel ecosim 2>/dev/null
sudo apt-get remove -y nginx nginx-common nodejs npm && sudo apt-get autoremove -y   # opcjonalnie
```

Powrót do poprzedniej wersji aplikacji (bez wycofywania instalacji):

```bash
sudo -u ecosim -H bash -c 'cd /srv/ecosim/app && git log --oneline -5 && git checkout <commit>'
sudo systemctl restart ecosim     # frontend: + (cd frontend && npm run build) jako ecosim
```
