# Przesyłanie danych przez SFTP dla użytkowników spoza MIR: propozycja dla IT

Dotyczy serwera `ecosim.mir.gdynia.pl` (153.19.105.85, Ubuntu 24.04, firewalld).

## Problem

Zewnętrzni testerzy (np. SLU, Uppsala) wgrywają dane modeli EwE: jeden zestaw to do ok.
100 GB i 100–300 tys. plików (po spakowaniu do .zip zwykle ok. 5 razy mniej). Dziś SSH/SFTP
działa tylko przez VPN MIR, którego testerzy nie mają.

W aplikacji jest już wysyłka przez HTTPS (port 443): plik .zip w kawałkach po 50 MB, wznawiana
po zerwaniu połączenia, oraz pobieranie przez serwer z linku. **Do większości zastosowań to
wystarcza i nie wymaga zmian po stronie IT.** SFTP byłby lepszy w dwóch przypadkach:

- duże zestawy aktualizowane wielokrotnie: `rsync` wysyła tylko zmienione pliki, nie całość;
- testerzy, którzy nie mogą lub nie chcą pakować danych do jednego archiwum.

## Warianty

| | B1. Publiczny SFTP, tylko klucze | B2. VPN MIR dla testerów | B3. SFTP z listą adresów |
|---|---|---|---|
| Co otwieramy | port SFTP dla całego internetu | nic (konto VPN na osobę) | port SFTP tylko dla zakresów IP instytucji partnerskich |
| Ryzyko | skanowanie portu, próby logowania (tylko klucze, więc hasła nie da się zgadnąć) | tester dostaje dostęp do sieci MIR, nie tylko do serwera | najmniejsze |
| Obsługa | konto + klucz publiczny na osobę | konto VPN na osobę (polityka MIR?) | jak B1 + utrzymanie listy IP |
| Dla testera | WinSCP/rsync, bez dodatkowych narzędzi | klient VPN + WinSCP | jak B1, ale tylko z sieci swojej instytucji |

**Nasza rekomendacja: B3, a jeśli lista IP okaże się niepraktyczna (praca z domu), to B1.**
B2 daje testerowi więcej, niż potrzebuje.

## Proponowana konfiguracja (B1/B3)

1. **Osobna instancja lub osobny port** (np. 2222), żeby nie ruszać administracyjnego SSH na 22:
   wystarczy blok `Match` w istniejącym sshd, jeśli IT woli jeden demon.
2. **Konta tylko do SFTP, zamknięte w swoim folderze** (chroot), bez powłoki, bez
   przekierowań:

   ```
   # /etc/ssh/sshd_config.d/ecosim-sftp.conf
   Match Group ecosim-sftp
       ChrootDirectory /srv/ecosim/sftp/%u
       ForceCommand internal-sftp -u 0002
       PasswordAuthentication no
       AuthenticationMethods publickey
       AllowTcpForwarding no
       X11Forwarding no
       PermitTunnel no
   ```

   `ChrootDirectory` musi należeć do roota; w środku bind-mount do folderu danych użytkownika:
   `/srv/ecosim/sftp/<login>/data` → `/srv/ecosim/data/users/<login>` (grupa `ecosim`,
   setgid, więc aplikacja czyta wgrane pliki bez `chown`).
3. **Firewall**:
   - B3: `firewall-cmd --permanent --zone=public --add-rich-rule='rule family=ipv4 source address=<zakres partnera> port port=2222 protocol=tcp accept'`;
   - B1: `--add-port=2222/tcp`.

   Uwaga: na tym serwerze nie używamy `firewall-cmd --reload`; reguły dodać naraz z
   `--permanent` i bez niego.
4. **fail2ban** dla tego portu (B1) i limit połączeń (`MaxStartups`, `MaxSessions`).
5. **Limit miejsca**: dziś wolne 124 GB (zgłoszenie o powiększenie dysku osobno). Kwoty
   per użytkownik (XFS/ext4 project quota) albo osobny wolumin na `/srv/ecosim/data`.
6. **Logi**: `internal-sftp -l INFO` → kto i co wgrał (journal).

## Czego potrzebujemy od IT

1. Decyzja: B1, B2, B3 czy na razie tylko wysyłka przez aplikację (HTTPS).
2. Przy B3: zakresy IP partnerów (na początek SLU).
3. Akceptacja, że w aplikacji serwer pobiera pliki z linków podanych przez użytkownika
   (ruch wychodzący HTTPS). Zablokowane są adresy prywatne i zakres z `ECOSIM_LINK_DENY_NETS`;
   dziś `153.19.105.0/24`. **Prosimy o pełną pulę adresów MIR do wpisania.**
4. Powiększenie dysku (osobne zgłoszenie).

## Co jest już zrobione po naszej stronie

- Wysyłka w aplikacji (HTTPS, wznawiana) i pobieranie z linku z ochroną przed SSRF:
  `backend/ecosim/uploads/`, opis w `deploy/README.md` („Dane”).
- Foldery `users/<login>` z grupą `ecosim` i setgid zakłada aplikacja (`auth set-user`).
