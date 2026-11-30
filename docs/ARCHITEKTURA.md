# Architektura Station Agent

Tento dokument popisuje architekturu **Station Agent** — DX asistenta pro **Icom IC-7300** na PC2 (Windows), jak je implementovaný v tomto repozitáři. Vychází z kódu v `station_agent/`, z `config.example.yaml` a z `AGENTS.md`. Anglický přehled modulů v kořeni viz také [ARCHITECTURE.md](../ARCHITECTURE.md).

## Účel

Station Agent agreguje DX spoty z několika zdrojů, sestaví z nich **kandidáty** s transparentním skóre 0–100, doplní DXCC, směr (bearing) a vzdálenost z operátorova QTH a nabídne **ruční naladění** nebo volitelný režim **AUTO TUNE**. Ovládání rigu je omezené výhradně na **čtení a zápis frekvence a módu** přes Hamlib `rigctld`; Log4OM2 slouží k **předvyplnění** řádku deníku (UDP), nikoli k automatickému uložení QSO.

## Přehled komponent

| Vrstva | Modul(y) | Role |
|--------|----------|------|
| Vstup | `cli.py`, `config.py` | Načtení `config.yaml`, sestavení adaptérů a závislostí, spuštění HTTP serveru a polling smyčky |
| Zdroje spotů | `adapters/*` | DX Cluster (telnet), RBN, PSKReporter (HTTP), mock; QRZ je volitelný DXCC fallback, ne zdroj spotů |
| Jádro | `aggregator.py`, `scoring.py`, `bandplan.py`, `modes.py` | Sloučení spotů do kandidátů, validace frekvence/módu, skóre s `ScoreReason` |
| Geodata | `dxcc.py`, `country_lookup.py`, `bearing.py` | Země/DXCC (Log4OM country data, offline tabulka, volitelně QRZ), bearing pouze pro zobrazení |
| Perzistence | `db.py` | SQLite: spoty, lokální QSO historie, filtry, preference AUTO TUNE |
| Rádio | `rig/base.py`, `mock_rig.py`, `rigctld.py` | `RigControl` — jen `get/set_frequency` a `get/set_mode` |
| Ladění | `autotune.py`, `app_state.py` | Rozhodování AUTO TUNE / HOLD; volá jen rig metody výše |
| Log4OM | `log4om.py`, `log4om_lookup.py` | UDP prefill; samostatné read-only SQLite ověření existujícího QSO |
| Propagace | `propagation.py` | Hodinový snapshot Kp/SFI z NOAA (volitelné) pro scoring |
| Notifikace | `notifications.py` | Lokální „band opening“ události |
| GUI | `web/server.py`, `web/static/*` | HTTP API + statické SPA; vázáno na loopback |

### Jak to zapadá dohromady

```
[DX Cluster / RBN / PSKReporter / Mock] ──► Aggregator ──► Scoring
        │                                      │
        │                                      ├──► SQLite (db.py)
        │                                      │
        ▼                                      ▼
  PollingLoop (app_state)              Web GUI :8765 (127.0.0.1)
        │                                      │
        ├── AutoTuneEngine ──► RigControl ──► rigctld (TCP) ──► IC-7300 (přes Log4OM/CAT)
        │
        └── volitelně Log4OMBridge ──► UDP prefill ──► Log4OM2
             volitelně Log4OMQSOChecker ──► read-only SQLite (Log)
```

Produkční start na Windows typicky probíhá přes `start_station_agent.bat`, který vždy načte kořenový **`config.yaml`** (ignorovaný gitem) a spustí `python -m station_agent --config …`. Výchozí CLI bez `--config` hledá stejný soubor v kořeni projektu (`cli.py`).

## Komunikace s IC-7300, Hamlib a Log4OM2

### IC-7300 a `rigctld`

Station Agent **nepřipojuje** COM port přímo. V režimu `rig.mode: live` používá `RigctldClient` (`station_agent/rig/rigctld.py`) jako TCP klienta na host/port z configu (v příkladu `127.0.0.1:4532`).

Textový protokol Hamlib umožňuje mnohem víc příkazů; tento klient implementuje **pouze**:

- `f` / `F <Hz>` — čtení a nastavení frekvence;
- `m` / `M <režim> <passband>` — čtení a nastavení módu (mapování na normalizované módy Station Agent, např. SSB ↔ USB/LSB podle frekvence).

Žádný jiný rigctld příkaz (a tedy ani ovládání vysílání) v kódu není. Rozhraní `RigControl` v `rig/base.py` metodu pro klíčování záměrně neobsahuje a nesmí ji obsahovat (`AGENTS.md`, pravidlo 1; kontroluje `tests/test_rig_safety.py`).

Výchozí režim je **`rig.mode: mock`** (`MockRig` v paměti) — bez síťového spojení na rádio.

Typický provoz na PC2: **Log4OM2** (nebo samostatně spuštěný `rigctld.exe`) drží CAT vazbu na IC-7300; Station Agent se připojuje na **stejný** běžící `rigctld`, pokud je nakonfigurovaný host/port dostupný.

### Log4OM2

1. **UDP prefill** (`log4om.py`): při zapnuté sekci `log4om.enabled` sestaví XML „spot“ styl packet (`build_prefill_xml`) a odešle jednorázový UDP datagram na `log4om.host` / `log4om.port` (v příkladu `127.0.0.1:2333`). Účel je **předvyplnit** řádek v deníku — modul **neukládá** ani nepotvrzuje QSO (`AGENTS.md`, pravidlo 3). Odeslání je otestované proti lokálnímu UDP listeneru; příjem živou instancí Log4OM2 je v README označený jako pending verifikace.

2. **Read-only lookup** (`log4om_lookup.py`): volitelné ověření, zda trojice callsign / mód / frekvence už v tabulce `Log` existuje. Otevírá SQLite jen s `mode=ro&immutable=1` a `PRAGMA query_only=ON`. Cestu, uživatele a heslo drží výhradně uživatelský `config.yaml`, ne example config.

3. **Country data**: `country_lookup.py` preferuje read-only `ctyfile.json` z profilu Log4OM2 (nebo cestu z `LOG4OM2_CTYFILE`) pro DXCC a souřadnice; při nedostupnosti následují další fallbacky (viz README).

Ladění rigu a Log4OM prefill jsou **oddělené větve** — AUTO TUNE neposílá UDP samo o sobě; prefill volá aplikační logika při výběru kandidáta v GUI (viz `app_state` / API).

### Webové GUI

Server (`web/server.py`) naslouchá pouze na loopback adresách (`127.0.0.1`, `localhost`, `::1`); jiná `web.host` konfigurace je v kódu odmítnuta (`AGENTS.md`, pravidlo 5). Výchozí port v example configu je **8765**.

Hlavní HTTP API (ověřené v `web/server.py`):

| Endpoint | Metoda | Účel |
|----------|--------|------|
| `/api/candidates` | GET | Seznam kandidátů se skóre |
| `/api/status` | GET | Stav rigu, AUTO TUNE, zdrojů, propagace |
| `/api/tune` | POST | Ruční naladění na kandidáta |
| `/api/autotune` | POST | Zapnutí/vypnutí AUTO TUNE, HOLD, parametry |
| `/api/filters` | POST | Pásma a módy pro zobrazení / ladění |
| `/api/qso/history` | GET/POST | Lokální SQLite historie QSO (ne Log4OM) |
| `/api/notifications` | GET | Band-opening události |
| `/api/shutdown` | POST | Ukončení procesu |

Obnovování GUI v prohlížeči (cca 5 s) je oddělené od intervalu dotazů na živé zdroje (`polling.source_interval_seconds`, výchozí 60 s).

## Konfigurace

Kanonicí runtime konfigurace je **`config.yaml` v kořeni projektu** — soubor je v `.gitignore` a v repozitáři není. Šablona je **[config.example.yaml](../config.example.yaml)**; aplikace ji sama nenačítá.

Co example config ukazuje (bez tajných hodnot):

| Sekce | Význam |
|-------|--------|
| `station` | Volitelný callsign, QTH (Maidenhead nebo lat/lon) pro bearing a propagaci |
| `rig` | **`mode: mock`** (výchozí), `rigctld_host`, `rigctld_port`, `model` |
| `bands`, `modes` | Filtry kandidátů a AUTO TUNE |
| `scoring` | `min_score`, stáří spotu, váhy faktorů včetně `propagation` |
| `autotune` | `enabled`, `hold`, `min_hold_seconds`, `min_score_delta` |
| `sources` | `mock.enabled: true`; DX Cluster, RBN, PSKReporter a další uzly **defaultně vypnuté** |
| `log4om` | UDP prefill, default `enabled: false` |
| `log4om_lookup` | Read-only cesta k SQLite, default vypnuto |
| `web` | **`host: 127.0.0.1`**, `port: 8765` |
| `database` | Cesta k `station_agent.sqlite3` |
| `polling`, `propagation`, `qrz`, `presets`, `notifications` | Intervaly, NOAA, volitelný QRZ, GUI předvolby, lokální notifikace |

Přechod na živé rádio vyžaduje explicitní `rig.mode: live` a běžící `rigctld` na nakonfigurovaném TCP endpointu. Síťové spot zdroje a QRZ vyžadují vlastní callsign / účty v uživatelském `config.yaml`, nikdy v example souboru.

## Bezpečnostní invarianty (souhrn)

Tyto hranice nejdou „vypnout“ jen úpravou dokumentace; část je vynucená testy:

- Žádné PTT ani obecné „raw“ příkazy na rig — pouze frekvence a mód.
- Bearing se počítá, rotátor se neovládá.
- Log4OM2 jen prefill; žádné auto-save QSO.
- Web jen localhost; `rig.mode: mock` ve verzovaném příkladu configu.
- Živé adaptéry bez ověření nesmí vracet falešná data jako reálná (`NotImplementedError` / stav pending u zdrojů).

## Sdílené rádio: Station Agent a KAIT3.0 (swl-prehled)

Na stejném IC-7300 přes **Log4OM2 na PC2** a **Hamlib `rigctld`** mohou souběžně pracovat dva ovladače:

1. **Station Agent** (tento repozitář, typicky na PC2) — AUTO TUNE / ruční NALADIT přes `rigctld`, také jen frekvence a mód.
2. **`swl-prehled`** na Raspberry Pi v projektu [ladislav-a11y/KAIT30](https://github.com/ladislav-a11y/KAIT30) — ladění přes `rig_tune.py` na TCP endpoint rigctld na PC2 (v dokumentaci KAIT3.0 uvedeno `192.168.88.123:4532`).

**Reference:** sekce 7 v [KAIT3.0 docs/ARCHITEKTURA.md](https://github.com/ladislav-a11y/KAIT30/blob/main/docs/ARCHITEKTURA.md) (načteno pro tento dokument) popisuje tok:

> `swl-prehled` → `rig_tune.py` → TCP rigctld (Log4OM2 na PC2) → CAT → IC-7300  
> Pouze čtení/nastavení frekvence a módu (`f`/`F`, `m`/`M`), bez vysílání.

Stejná sekce výslovně upozorňuje na **konflikty sdíleného rádia** se Station Agentem: oba mění frekvenci a mód téhož přijímače; žádný z nich by neměl předpokládat výhradní přístup ani držet TCP spojení na `rigctld` déle, než je nutné.

### Praktické důsledky pro Station Agent

| Riziko | Popis |
|--------|--------|
| Přeskakování frekvence | AUTO TUNE nebo ruční NALADIT na PC2 může přeladit rádio zrovna ve chvíli, kdy Pi požaduje jinou frekvenci (měření, rozpoznání písničky, „zpět“ ve swl-prehled). |
| Zastaralý stav v GUI | `RigctldClient` drží jedno TCP spojení a periodicky čte stav; mezitím může jiný klient frekvenci změnit — zobrazená frekvence / mód nemusí krátce odpovídat „intenci“ AUTO TUNE. |
| Držení spojení | Dlouhodobé otevřené spojení na PC2 může zhoršit latenci nebo chování druhého klienta na stejném `rigctld` (závisí na Hamlib/Log4OM); Station Agent po chybě socket zavírá a znovu se připojuje (`rigctld.py`). |
| HOLD / min_hold | Operátor na PC2 může držet stanici díky HOLD a `min_hold_seconds`, zatímco Pi očekává jiné pásmo pro SWL scénář — koordinace je provozní, ne v kódu. |
| Jediný CAT řetězec | Oba nástroje končí na stejném `rigctld`; pokud služba na PC2 spadne, oba přestanou ladit. |

Oba projekty sdílí stejnou bezpečnostní hranici: **žádné vysílání přes tyto integrace**. Konflikty jsou o **souběžném ladění**, ne o PTT.

## BACKLOG (nápady vázané na aktuální kód)

Níže jsou záměrně jen návrhy odvozené od stavu repozitáře, ne závazný plán.

1. **Dokončit live verifikaci Log4OM UDP prefill** — odeslání je implementované a unit-testované; README stále označuje příjem Log4OM2 jako pending.
2. **Konfigurovatelné mapování digitálních módů na Hamlib režimy** — `rigctld.py` má pevné mapování FT8/PSK → `PKTUSB`; komentář v kódu zmiňuje budoucí config.
3. **Provozní vodítko pro sdílený `rigctld`** — krátká kapitola v README nebo diagnostika: detekce „cizí“ změny frekvence mezi polling cykly (bez nových rig příkazů).
4. **Rozšíření offline DXCC** — `dxcc.PREFIX_TABLE` je záměrně neúplná; QRZ fallback existuje, ale vyžaduje účet a explicitní zapnutí.
5. **Další DX Cluster uzly** — architektura už podporuje libovolný počet `dx_cluster_*` zdrojů; example config má připravené Hamserve/EA7JXH/M0MHX, vše defaultně vypnuté.
6. **Volitelné závislosti** — plný YAML parser a pytest jsou v `requirements.txt`; jádro běží na stdlib (včetně minimálního YAML v `config.py`).
7. **Propagace a scoring** — váha `propagation` a „hearability gate“ jsou transparentní; vylepšení by mohla jít cestou lepšího fallbacku při výpadku NOAA bez skrývání `ScoreReason`.

---

*Dokument vytvořen jako český architektonický přehled kódové základny Station Agent. Pro pravidla vývoje vždy platí [AGENTS.md](../AGENTS.md).*