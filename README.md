# Station Agent

Radioamatérský DX asistent pro **IC-7300**. Agreguje spoty z DX clusteru,
Reverse Beacon Network (RBN), PSKReporteru a dalších budoucích zdrojů,
spočítá transparentní skóre 0–100 pro každého kandidáta, spočítá směr
(bearing) z tvého QTH a volitelně (v režimu AUTO TUNE) přeladí IC-7300 přes
Hamlib/`rigctld` na nejlepší stanici. Nikdy nezasahuje do PTT/vysílání a
nikdy neovládá anténní rotátor — pouze zobrazuje vypočtený bearing.

## Bezpečnostní invarianty (nejde je vypnout konfigurací)

- **Žádné PTT.** V celém zdrojovém stromu `station_agent/` se nikde
  nevyskytuje kód, který by uměl zapnout vysílání. Ověřuje to
  `tests/test_rig_safety.py` (grep na `ptt` case-insensitive + kontrola, že
  žádná třída rigu nemá metodu spojenou s vysíláním).
- **Žádné ovládání anténního rotátoru.** Existuje pouze výpočet bearing (viz
  `station_agent/bearing.py`) pro zobrazení v GUI. Žádný modul anténu
  fyzicky nenatáčí.
- **Log4OM2 se jen předvyplňuje.** `station_agent/log4om.py` umí sestavit a
  poslat "prefill" packet, ale nikde neexistuje funkce, která by QSO
  automaticky uložila do deníku.
- **Hamlib je defaultně v mock režimu.** `rig.mode: mock` v konfiguraci je
  výchozí. Přechod na `live` je explicitní volba uživatele.
- **Web GUI běží jen na localhost.** HTTP server se váže výhradně na
  `127.0.0.1` (viz `station_agent/web/server.py`), adresa je i tvrdě
  ošetřená v kódu (nelze nakonfigurovat na `0.0.0.0`).

## Instalace

Žádné povinné závislosti — stačí Python 3.10+.

```bash
python -m venv .venv
# volitelně: pip install -r requirements.txt   (PyYAML/pytest, nepovinné)
cp config.example.yaml config.yaml
python -m station_agent
```

GUI pak najdeš na `http://127.0.0.1:8765` (port dle configu).

`config.example.yaml` je pouze verzovaný vzor a runtime ho nikdy automaticky
nenačítá. `config.yaml` je v `.gitignore` a musí ho mít každý checkout vlastní;
jen do něj patří přihlašovací údaje a jiné tajné hodnoty. `start_station_agent.bat`
i `python -m station_agent` bez `--config` vždy zvolí `config.yaml` v kořeni
projektu, nezávisle na aktuálním pracovním adresáři. Explicitní `--config cesta`
tuto volbu přepíše; relativní explicitní cesta se vyhodnotí vůči aktuálnímu
pracovnímu adresáři.

Pokud
krok `cp config.example.yaml config.yaml` vynecháš, nebo bude výsledný
`config.yaml` obsahovat neplatný zápis či hodnotu mimo povolený rozsah
(např. `rig.mode` jiné než `mock`/`live`), Station Agent to teď nahlásí
čitelnou chybou (v druhém případě s popisem, co přesně v configu nesedí) a
skončí s nenulovým návratovým kódem (`station_agent/config.py::load_config`,
`station_agent/cli.py::main`) — ne nezachyceným Python tracebackem.

## Instalace a spuštění na Windows 11 (krok za krokem)

1. **Nainstaluj Python 3.10+.** Stáhni z
   [python.org/downloads](https://www.python.org/downloads/) a při instalaci
   zaškrtni "Add python.exe to PATH". Ověř v PowerShellu:
   ```powershell
   python --version
   ```
2. **Stáhni/naklonuj projekt** a otevři PowerShell ve složce projektu, např.:
   ```powershell
   cd D:\station-agent
   ```
3. **(Volitelné) vytvoř virtuální prostředí** — doporučeno, ať se závislosti
   neinstalují do systémového Pythonu:
   ```powershell
   python -m venv .venv
   .venv\Scripts\Activate.ps1
   ```
   Pokud PowerShell odmítne spustit skript kvůli execution policy, spusť
   jednorázově (jen pro aktuální relaci):
   ```powershell
   Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
   ```
4. **(Volitelné) nainstaluj volitelné závislosti** (PyYAML pro plný YAML
   syntax, pytest pro testy). Bez tohoto kroku aplikace i testy fungují —
   config.py má vestavěný minimální YAML parser:
   ```powershell
   pip install -r requirements.txt
   ```
5. **Vytvoř vlastní konfiguraci** zkopírováním příkladu a uprav callsign,
   QTH (locator nebo lat/lon) a případně `rigctld` host/port:
   ```powershell
   copy config.example.yaml config.yaml
   notepad config.yaml
   ```
6. **Spusť aplikaci** (mock režim, bez rádia a bez internetu — funguje hned):
   ```powershell
   python -m station_agent
   ```
7. **Otevři GUI** v prohlížeči na `http://127.0.0.1:8765` (nebo jiný port,
   pokud jsi ho v configu změnil).
8. **Zastavení**: `Ctrl+C` v okně PowerShellu, kde aplikace běží.

Pro reálný provoz s IC-7300 a Log4OM2 pokračuj sekcemi níže — nejdřív
nastav a ověř `rigctld` (Hamlib), teprve pak v `config.yaml` přepni
`rig.mode: live`.

## Zapojení IC-7300 přes Hamlib/`rigctld`

Station Agent se k rádiu **nikdy** nepřipojuje přímo přes sériový/COM port
— vždy jen jako TCP klient k `rigctld` (Hamlib) na `localhost`/loopback
nebo jiné nakonfigurované adrese v tvé síti. Žádné PTT/vysílání se
neposílá — Station Agent umí jen číst a nastavovat frekvenci a mód.

1. **Nainstaluj Hamlib** (obsahuje `rigctld.exe`):
   - Stáhni Windows build z [Hamlib releases na
     GitHubu](https://github.com/Hamlib/Hamlib/releases) (soubor typu
     `hamlib-w64-<verze>.zip` nebo instalátor) a rozbal/nainstaluj, např. do
     `C:\Hamlib`.
   - Alternativně bývá Hamlib součástí instalace WSJT-X/JTDX/N1MM — pokud
     už jeden z těchto programů máš, `rigctld.exe` může být už na disku
     (hledej v jejich instalační složce).
2. **Připoj IC-7300 k PC** přes USB (virtuální COM port ovladače Icom —
   nainstaluj ovladač Icom USB Driver, pokud ho Windows nenajde samo) a
   zjisti číslo COM portu ve Správci zařízení (Device Manager → Ports
   (COM & LPT)), např. `COM5`.
3. **Nastav na IC-7300** v menu rádia CI-V (Set → Connectors → CI-V):
   - CI-V Baud Rate: shoduj se s tím, co použiješ v `rigctld` (např. 19200).
   - CI-V Transceive: zapnuto.
   - CI-V USB Port: pokud připojuješ přes USB, nech "Unlink from [REMOTE]"
     dle potřeby (viz manuál IC-7300, kapitola CI-V/USB).
4. **Spusť `rigctld`** pro IC-7300 (Hamlib model číslo IC-7300 je `3073`) v
   PowerShellu/cmd:
   ```powershell
   C:\Hamlib\bin\rigctld.exe -m 3073 -r COM5 -s 19200 -t 4532
   ```
   - `-m 3073` — model IC-7300
   - `-r COM5` — COM port, na kterém rádio vidíš (uprav dle kroku 2)
   - `-s 19200` — CI-V baud rate (musí sedět s nastavením v rádiu)
   - `-t 4532` — TCP port, na kterém `rigctld` naslouchá (výchozí Hamlib
     port, odpovídá `rig.rigctld_port` v `config.yaml`)
   - `rigctld` naslouchá defaultně na `127.0.0.1` (loopback) — pokud
     potřebuješ přístup z jiného stroje v síti, přidej `-T 0.0.0.0`, ale
     ponech `config.yaml` → `rig.rigctld_host` nastavený na skutečnou IP.
5. **Ověř spojení** ještě předtím, než spustíš Station Agent — Hamlib má k
   tomu `rigctl` (textový test klient):
   ```powershell
   C:\Hamlib\bin\rigctl.exe -m 2 -r 127.0.0.1:4532 f
   ```
   (`-m 2` = "rigctld network" model, tj. připoj se na běžící `rigctld`
   jako klient). Příkaz by měl vrátit aktuální frekvenci v Hz. Pokud vrátí
   chybu spojení, zkontroluj, že `rigctld` z kroku 4 opravdu běží a že
   COM port/baud rate sedí.
6. **V `config.yaml` nastav**:
   ```yaml
   rig:
     mode: live          # explicitní volba, výchozí je "mock"
     rigctld_host: "127.0.0.1"
     rigctld_port: 4532
     model: "IC-7300"
   ```
7. **Spusť Station Agent** (`python -m station_agent`; volitelný `--config`
   použij jen pro záměrně jiný soubor)
   — v GUI by se měla objevit aktuální frekvence/mód přečtená z rádia
   (`rig-status` v hlavičce). AUTO TUNE (pokud ho zapneš) bude přes
   `rigctld` měnit jen frekvenci a mód, nikdy nic jiného.

## Propojení s Log4OM2 (UDP prefill)

Station Agent umí do Log4OM2 poslat UDP "prefill" packet, který **jen
předvyplní** rozpracovaný řádek QSO v deníku — nikdy žádné QSO neuloží ani
nepotvrdí automaticky, to musí vždy udělat operátor ručně v Log4OM2.

1. V Log4OM2 najdi nastavení pro příjem externích "spot"/"click to tune"
   UDP paketů (Log4OM2 → Nastavení/Tools → Externí aplikace / Radio
   Control / Broadcast — přesné umístění se liší dle verze Log4OM2) a
   zjisti/nastav UDP port, na kterém Log4OM2 naslouchá (výchozí bývá
   `2333`, ale zkontroluj si to ve svém Log4OM2).
2. V `config.yaml` nastav stejný host/port a zapni integraci:
   ```yaml
   log4om:
     enabled: true
     host: "127.0.0.1"   # Log4OM2 typicky běží na stejném PC
     port: 2333            # musí odpovídat portu nastavenému v Log4OM2
   ```
3. Spusť Log4OM2 i Station Agent současně. Formát a doručení UDP packetu
   (`station_agent/log4om.py`) je implementované a otestované proti
   lokálnímu UDP listeneru (`tests/test_log4om.py`), ale **nebylo ověřeno
   proti běžící instanci Log4OM2** — než integraci zapneš naostro, ověř,
   že se řádek v Log4OM2 skutečně předvyplní podle svého nastavení
   naslouchání. Pokud se nic nestane, zkontroluj shodu portu a to, že
   Log4OM2 má zapnutý příjem externích spot packetů.
4. Prefill nikdy neukládá QSO — v Log4OM2 vždy potvrď/ulož záznam ručně.

### Read-only ověření existujícího QSO

Samostatný `Log4OMQSOChecker` v `station_agent/log4om_lookup.py` kontroluje
tabulku `Log` výhradně přes SQLite URI s `mode=ro&immutable=1` a následné
`PRAGMA query_only=ON`. Integrace je defaultně vypnutá a nemá vestavěnou
soukromou cestu:

```yaml
log4om_lookup:
  enabled: true
  path: "\\\\server\\share\\Log4OM.sqlite"
  username: ""
  password: ""
```

Lokální i UNC cesta se při prázdném `username` a `password` otevírá pod
aktuálním Windows přihlášením. UNC share může volitelně použít explicitní pár
údajů z lokálního `config.yaml`, který Git ignoruje. Údaje se použijí jen pro
dočasnou deviceless SMB relaci a nesmějí se psát do sdíleného example configu,
argumentů procesu ani logů. Jméno i heslo musí být vyplněny společně. Chyba
přihlášení má samostatný neověřený stav `login_error`. Konflikt již existující
Windows SMB relace (Win32 1219) se hlásí jako `session_error` s pokynem vyřešit
relaci mimo Station Agent; aplikace žádnou cizí relaci sama neodpojuje. Kontrola
dále samostatně rozlišuje `permission_denied`, `path_error` a
`database_open_error`. Diagnostika ani
serializovaný config neobsahují cestu, uživatelské jméno, heslo, text chyby
ovladače ani osobní QSO data.

Kontrakt byl 8. září 2026 ověřen proti skutečné podporované Log4OM2 databázi
na SMB share pod aktuálním Windows přihlášením. Jde o SQLite databázi s
tabulkami `Informations` a `Log`; ověřená tabulka `Log` měla 98 sloupců a
2 845 řádků. Klíčové sloupce jsou `callsign VARCHAR(50)`,
`mode VARCHAR(30)` a `freq DECIMAL(18,3)`. `freq` je hlavní vysílací frekvence
v kHz, zatímco `freqrx` není součástí pravidla běžné přesné shody. Kombinovaný
unikátní index databáze zahrnuje i další hodnoty (`band`, `qsodate`), ale pro
otázku „bylo toto callsign/mode/frequency již uděláno?“ je jednoznačným
aplikačním pravidlem normalizovaná trojice výše; datum se záměrně neomezuje.
Ověřený soubor používal journal mode `delete` a neměl vedle sebe `-wal`, `-shm`
ani `-journal`. UNC URI se kóduje bez vzdálené URI authority, takže funguje i
se standardním Python SQLite sestavením bez `SQLITE_ALLOW_URI_AUTHORITY`.

`immutable=1` současně brání vzniku `-journal`, `-wal` a `-shm` souborů. Cesta
proto musí mířit na neměnný snapshot/zálohu nebo databázi při vypnutém Log4OM2,
ne na živý soubor, do kterého se právě zapisuje; jinak by SQLite smělo vrátit
zastaralý pohled. Aktualizaci snapshotu musí zajistit provozní postup Log4OM2.

Metoda `check(callsign, mode, freq_hz)` porovnává volací značku,
normalizovaný mód a hlavní `freq`, kterou převádí z kHz na celé Hz. `freqrx`
se pro běžnou shodu nepoužívá. Výsledek rozlišuje nalezenou a nenalezenou
ověřenou shodu od chyby SMB identity/relace, oprávnění, cesty, dostupnosti,
SQLite otevření nebo neznámého schématu a vždy obsahuje redigovanou,
srozumitelnou diagnostiku.

Při každém sestavení kandidátů Station Agent tímto read-only rozhraním ověří
jejich přesnou trojici callsign, normalizovaný mód a hlavní frekvenci. Ověřená
shoda se ze seznamu odstraní bez časového omezení; jiný mód nebo frekvence
zůstávají použitelné. Nedostupná, nečitelná nebo neznámá databáze se v GUI
zobrazí jako neověřená se svou diagnostikou. Doplňkový lookup v tomto případě
selže otevřeně: kandidáti a původní AUTO TUNE pravidla pokračují beze změny.
Lokální QSO historie, ruční zápis a UDP prefill tím nejsou měněny.

### Diagnostika přístupu

Po nastavení endpointů lze před běžným startem spustit samostatnou kontrolu:

```powershell
python -m station_agent --config config.yaml --diagnose-live
```

Příkaz nespouští GUI ani polling a nemaže ani nemění aplikační data. Ověří
`PRAGMA quick_check` nakonfigurované SQLite databáze a reálné navázání TCP
spojení ke každému povolenému `dx_cluster*` zdroji. U Log4OM2 zkontroluje
překlad adresy a dostupnost lokální UDP síťové cesty, ale výsledek výslovně
označí jako `nepotvrzeno`: UDP nemá handshake, takže bez kontroly přímo v
Log4OM2 nelze pravdivě tvrdit, že aplikace paket přijala. Vypnuté integrace
se nekontaktují a jsou rovněž uvedeny jako `nepotvrzeno`. Exit kód je `1`,
pokud ověřitelná kontrola selže, jinak `0`.

## Spuštění testů

```bash
python -m unittest discover -s tests -v
# nebo, pokud je nainstalovaný pytest:
pytest
```

Všechny testy běží **bez internetu a bez připojeného rádia** — používají
mock adaptér spotů (`station_agent/adapters/mock.py`) a mock rig
(`station_agent/rig/mock_rig.py`).

## Architektura

Viz [ARCHITECTURE.md](ARCHITECTURE.md) pro rozpis modulů a datový tok, a
[AGENTS.md](AGENTS.md) pro pravidla vývoje/rozšiřování projektu (zejména
bezpečnostní invarianty, které se nesmí porušit).

## Stav externích zdrojů (adaptérů)

Přesná inventura polí souvisejících se spolehlivostí u jednotlivých
providerů a princip reliability spotu podle Log4OM2 (vychází z potvrzení
spotu, ne z identity providera) jsou v
[DX_PROVIDER_RELIABILITY_RESEARCH.md](DX_PROVIDER_RELIABILITY_RESEARCH.md).

| Adaptér | Parsování / logika | Živé připojení |
|---|---|---|
| Mock (offline testovací data) | ✅ funkční | — |
| DX Cluster (telnet) | ✅ parser řádků otestovaný na fixture datech | ✅ **živě funkční** — `LiveTelnetSpotSource` (`station_agent/adapters/telnet_source.py`) otevře reálný TCP socket, přihlásí se callsignem a streamuje/parsuje řádky s vlastním reconnect/backoffem; při startu respektuje tříminutovou grace period |
| DX Cluster — W3LPL | ✅ stejný produkční parser | ✅ `dxc.w3lpl.net:7373`, výchozí pojmenovaný zdroj `dx_cluster` |
| DX Cluster — Hamserve | ✅ stejný produkční parser | ✅ živě ověřeno `dxc.hamserve.uk:7300`, zdroj `dx_cluster_hamserve`, včetně SSB spotu |
| DX Cluster — EA7JXH | ✅ stejný produkční parser | ✅ živě ověřeno `dx.ea7jxh.eu:7300`, zdroj `dx_cluster_ea7jxh`, včetně SSB spotů |
| DX Cluster — M0MHX | ✅ stejný produkční parser | ✅ živě ověřeno `dxc.m0mhx.uk:7300`, zdroj `dx_cluster_m0mhx`, včetně SSB spotu |
| Reverse Beacon Network | ✅ parser řádků otestovaný na fixture datech | ✅ **živě funkční** — stejný `LiveTelnetSpotSource` klient jako DX Cluster výše, mířený na `telnet.reversebeacon.net:7000` |
| PSKReporter | ✅ parser XML reportu otestovaný na fixture datech | ✅ **živě funkční** — `fetch()` reálně provádí HTTP GET na `query_url` (výchozí `retrieve.pskreporter.info/query`) a parsuje odpověď; síťová vrstva je otestovaná proti skutečnému lokálnímu HTTP serveru v `tests/test_adapters_live.py` |
| QRZ.com XML lookup (DXCC/země fallback) | ✅ parser session/lookup XML otestovaný na fixture datech (`tests/test_qrz_parsing.py`) | ✅ **živě funkční** HTTP klient (`station_agent/adapters/qrz.py`, síťová vrstva otestovaná proti lokálnímu HTTP serveru v `tests/test_qrz_live.py`); vyžaduje vlastní `qrz.username`/`qrz.password` (QRZ.com XML Subscription), defaultně `qrz.enabled: false` |
| Log4OM2 UDP prefill | ✅ sestavení payloadu otestované | ⏳ **pending verifikace** — odeslání UDP paketu je implementované, ale nebylo ověřeno proti běžící instanci Log4OM2 |
| Log4OM2 QSO lookup | ✅ přesná read-only shoda `callsign`/`mode`/`freq` podle ověřeného SQLite schématu | ✅ lokální/UNC cesta pod aktuální Windows identitou; chyby jsou typovaný neověřený výsledek bez úniku cesty či údajů |
| Log4OM2 country databáze (DXCC/země/souřadnice) | ✅ read-only JSON/XML resolver s longest-prefix-match | ✅ **automaticky používaná**, pokud je v profilu Log4OM2 dostupný `ctyfile.json`; při nedostupnosti následují pyhamtools, offline tabulka a volitelný QRZ fallback |

### DXCC/země fallback přes QRZ.com

Pro úplné prefixové určení Station Agent nejdříve automaticky hledá aktuální
read-only country databázi Log4OM2 (`%APPDATA%\Log4OM2\ctyfile.json` a související
`country.xml`). Ta obsahuje stovky DXCC entit a úplné prefixové přiřazení včetně
regionálních souřadnic. Lze použít i jinou cestu přes proměnnou prostředí
`LOG4OM2_CTYFILE`. Pokud databáze není dostupná, následuje volitelný
`pyhamtools`, vestavěná offline tabulka a nakonec explicitně zapnutý QRZ
fallback. Bez ověřeného výsledku zůstane země neznámá; žádný prefix ani
přihlašovací údaj se neodhadují či nevkládají.

`station_agent/dxcc.py::PREFIX_TABLE` je záměrně neúplná offline tabulka
(viz `DIAGNOSIS_DXCC_PREFIX_GAP.md`) -- pro callsign, jehož žádný prefix v
tabulce není (např. `4L5O`, prefixový blok Georgie), `callsign_to_dxcc()`
vrátí `None` a GUI dřív vždy zobrazilo jen "?". `station_agent/adapters/qrz.py`
poskytuje **obecný** (ne hard-coded pro konkrétní prefix/callsign) druhý
krok: `aggregator.attach_dxcc_and_bearing()` zavolá volitelný
`dxcc_fallback` (typicky `QRZClient.lookup`) jen pro kandidáty, u kterých
offline tabulka selhala -- nikdy nepřepisuje offline výsledek ani hodnotu
dodanou zdrojem spotu. Vypnuto, dokud uživatel v `config.yaml` explicitně
nevyplní `qrz.enabled: true` a vlastní `qrz.username`/`qrz.password`
(vyžaduje QRZ.com XML Subscription účet) -- žádné vestavěné/sdílené
přihlašovací údaje. Výsledky (i "QRZ o callsignu nic neví") se cachují v
paměti (`qrz.cache_ttl_seconds`, výchozí 24 h) a po síťové/auth chybě se
další pokus odloží (`DEFAULT_ERROR_COOLDOWN_SECONDS`, 5 min), aby časté
obnovování kandidátů nezahlcovalo QRZ opakovanými dotazy na stejný
callsign.

DX Cluster a RBN běží na sdíleném telnet klientovi (`station_agent/adapters/telnet_source.py`):
vlastní daemon vlákno na zdroj, skutečný TCP socket, login callsignem
(`station.callsign` z configu, nebo přepsatelné přes `sources.<zdroj>.callsign`),
čtení řádek po řádku a nezávislý reconnect s exponenciálním backoffem --
výpadek jednoho zdroje neovlivní ostatní. Stav "pending" trvá jen do prvního
navázání TCP spojení a odeslání loginu -- jakmile je spojení navázané, hlásí
se rovnou "ok", i v okamžiku, kdy zrovna nepřišel žádný spot; žádné umělé
čekání na uplynutí grace period. Tříminutová grace period po prvním spuštění
se uplatní jen v opačném směru: dokud se spojení vůbec poprvé nepodařilo
navázat, dává reconnectům čas, než se neúspěch nahlásí jako "error" (místo
okamžitého sklopení na "error" už při prvním selhaném pokusu). Nedostupné
spojení mimo tuto grace period je "error". Po prvních reálných datech se
další výpadky hlásí jako "error", nikdy zpátky "pending". Žádný adaptér nevrací
vymyšlená/nafingovaná data tvářící se jako reálná odpověď (viz AGENTS.md
pravidlo 6). V příkladové konfiguraci jsou všechny síťové zdroje záměrně
`enabled: false`: uživatel si musí zvolit vlastní callsign a výslovně zapnout
jen požadované endpointy; příklad tak po spuštění bez úprav nevytváří žádná
externí síťová spojení.

DX Cluster uzlů lze nakonfigurovat libovolný počet. První se obvykle jmenuje
`sources.dx_cluster`, další musí mít jedinečné jméno začínající
`dx_cluster_` (např. `dx_cluster_hamserve`). Každý uzel má vlastní připojení,
frontu, reconnect a stav v `/api/status`; jeho konfigurační jméno se také
zachová v `confirming_sources`, takže potvrzení od více uzlů zůstávají
samostatnou evidencí.

Distribuovaný příklad nabízí vedle původního `dxc.w3lpl.net:7373` tři
defaultně vypnuté full-feed alternativy vhodné i pro SSB spoty:
`dxc.hamserve.uk:7300`, `dx.ea7jxh.eu:7300` a `dxc.m0mhx.uk:7300`.
Endpoint Hamserve a přihlášení callsignem dokumentuje přímo
[DXSpider wiki](https://wiki.dxcluster.org/wiki/How_to_connect), EA7JXH svůj
telnet endpoint uvádí na [webu clusteru](https://www.ea7jxh.eu/) a M0MHX
publikuje telnet endpoint přímo na
[webovém clusteru](https://dxc.m0mhx.uk/). Nejde o
automaticky zapnutý failover: operátor může zapnout jeden nebo více uzlů
podle polohy a každý zůstane samostatným zdrojem.

Frekvence GUI refreshe (viz `web/static/app.js`, každých 5 s) je záměrně
oddělená od frekvence reálných dotazů na živé zdroje jako PSKReporter --
`Aggregator`/`PolledSource` (`station_agent/adapters/polling.py`) na síť
sáhne nejvýš jednou za `polling.source_interval_seconds` z configu
(výchozí 60 s), mezitím vrací naposledy úspěšně stažená data. PSKReporter
navíc i při nižším configovém intervalu v reálném provozu vrací HTTP 429,
proto pro něj `Aggregator` vynucuje vlastní přísnější minimum 300 s
(`PSKReporterAdapter.min_poll_interval_seconds`) bez ohledu na config. Při
HTTP 429 (Too Many Requests) se zdroj přepne do backoffu -- respektuje
`Retry-After` hlavičku, jinak čeká exponenciálně rostoucí interval -- a
stav/poslední chybu každého zdroje lze zjistit v `/api/status` (`sources`).

## Konfigurace

Kanonickou runtime konfigurací checkoutu je ignorovaný `config.yaml` v kořeni
projektu. Vytvoř ho jednou z [config.example.yaml](config.example.yaml); example
je pouze veřejná šablona bez tajných hodnot a aplikace na něj sama nepřepíná.
Obsahuje QTH (locator nebo
lat/lon), `rigctld` host/port, povolená pásma a módy, minimální Reliability
pro AUTO TUNE, HOLD, minimální dobu držení, požadované zlepšení Reliability a (pending)
Log4OM2 endpoint.

## Historie QSO, předvolby a notifikace

GUI nabízí konfigurovatelné předvolby filtrů módů/pásem. Vybrané nastavení
se lokálně ukládá do SQLite databáze a při dalším spuštění se automaticky
obnoví. Vybraného kandidáta lze explicitním tlačítkem zapsat do lokální SQLite historie QSO
včetně frekvence, módu, pásma a vypočteného bearingu. Tento krok nikdy
nepotvrzuje ani neukládá záznam v Log4OM2.

Horní lišta GUI (vedle stavu riggu) ukazuje průběžně přepočítávané skóre
vybraného kandidáta, a to ve dvou podobách:

- **`AUTO TUNE: <callsign> <skóre>`** (po ručním NALADIT `Naladěno: ...`) --
  stanice, kterou AUTO TUNE (nebo NALADIT) skutečně vybral a na kterou je rig
  naladěný. Skóre je `rig.score` z `/api/status`: tutéž hodnotu backend
  přepočítává při každé obnově kandidátů (`app_state._sync_current_score`).
  AUTO TUNE vybírá podle Reliability, při shodě podle skóre a poté čerstvosti.
  Položka se aktualizuje s každým refreshem statusu (5 s) i
  hned po NALADIT / změně režimu AUTO TUNE.
- **`Vybraný kandidát: <callsign> <skóre>`** -- kandidát označený kliknutím
  na řádek v tabulce Kandidáti; skóre je `score.total` z `/api/candidates`
  (stejný zdroj jako Důvody skóre) a mění se spolu s tabulkou. Po zrušení
  označení, po NALADIT nebo po zapnutí AUTO TUNE (které ruční označení ruší)
  položka zmizí; je-li označený kandidát totožný s naladěnou stanicí,
  zobrazí se jen jednou.

Bez naladěné stanice (rig zná jen frekvenci/mód bez callsignu, např. po
startu) a bez označeného kandidáta je indikátor skrytý a nezabírá místo.
Rozhodovací logiku drží `web/static/selected_score.js`
(`StationSelectedScore.resolveHeader`), vykreslení `app.js`
`renderSelectedScore()`.

Band-opening notifikace vznikají při překročení konfigurovaného počtu
odlišných stanic na pásmu. V jednom cyklu mohou vzniknout události pro všechna
nově otevřená pásma; opakované otevření stejného pásma respektuje cooldown a
celkový počet událostí klouzavý hodinový limit. Důvod u každé notifikace
uvádí pozorovanou aktivitu a, pokud je propagation snapshot dostupný, také
Kp, SFI, QTH, odhad kvality daného pásma, stáří dat a jejich zdroj. Historie
QSO je viditelná přímo v GUI.

## Propagation a debug skóre

Při zapnuté sekci `propagation` se nejvýše jednou za hodinu načtou aktuální
Kp a SFI z NOAA SWPC. Station Agent z nich, QTH lokátoru a lokálního
slunečního času autonomně vytvoří transparentní výhled 0–1 pro každé
podporované pásmo. Scoring síť nevolá; spotřebuje pouze tento hodinový
snapshot. Box Šíření zobrazuje Kp, SFI a rychlost slunečního větru z NOAA SWPC.
Spuštění s `--verbose` vypíše při každém obnovení kandidátů celý propagation snapshot
i všechny `ScoreReason` faktory každého kandidáta do terminálu/PowerShellu.
