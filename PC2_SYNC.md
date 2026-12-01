# Synchronizace Station Agent z PC2 (30. 11. 2026)

Tento soubor popisuje, co bylo 30. 11. 2026 zkopírováno z `C:\StationAgent` na počítači PC2 (Lenovo i7) a porovnáno s větví `master` repozitáře `ladislav-a11y/station-agent`. Směr synchronizace je PC2 → GitHub. Do repozitáře se nedostaly spustitelné soubory, runtime konfigurace, databáze ani logy.

## Aktualizace: novější zdroj je v repozitáři

Zdroj odpoledního buildu (`StationAgent.exe` z 26. 11. 2026 16:46, SHA-256 `e5577b15a460c34d8abf9fe0b6c103299a3dfe75268686852ad3050d2cbbc2f4`) je teď v tomto repozitáři. Nepochází z dekompilace exe. Pochází z lokálního gitu na PC1, cesta `D:\Temp\User\claude\sa-work` (bez remote). Větev `master` toho gitu má 15 commitů; tip je `f844399` (`retry-partial-grid-reads`, 26. 11. 2026).

Historie těch 15 commitů je zachovaná. Živý strom (`station_agent/`, testy, `config.example.yaml` a ostatní cesty balíčku) odpovídá tipu `f844399`. Snímek `pc2_runtime/**` a `Spustit_Station_Agent.bat` zůstávají beze změny jako reference z PC2 a nebyly použity k přepsání živého stromu. Závěr níže, že se Python zdroj z exe nepodařilo obnovit, platí pro dekompilaci z 30. 11. 2026. Samotný zdroj se našel v lokálním gitu na PC1 a je importovaný sem.

## Co na PC2 běželo

Aktuální program je přenosný balík **PyInstaller** (Python 3.12), soubor `StationAgent.exe`.

| Soubor | Čas (SEČ, Europe/Prague) | SHA-256 |
| --- | --- | --- |
| `StationAgent.exe` (aktuálně spouštěný) | 26. 11. 2026 16:46 | `e5577b15a460c34d8abf9fe0b6c103299a3dfe75268686852ad3050d2cbbc2f4` |
| `StationAgent.puvodni.exe` (záloha z téhož dne ráno) | 26. 11. 2026 11:13 | `7455f2cb54d56e747a7a0dce83d6ca0bf7fed1e5c13f6e9c60fb2edc91901c19` |

Oba buildy hlásí `__version__ = "0.1.0"` (stejný řetězec jako v GitHubu). Verze tedy k odlišení nestačí; rozhodují datum buildu a sada modulů.

Spuštění na PC2 zajišťuje `Spustit_Station_Agent.bat` (v kořeni tohoto commitu). Je to jiný skript než `start_station_agent.bat` v GitHubu, který spouští `python -m station_agent` z checkoutu.

## Porovnání s GitHubem

Výchozí větev repozitáře je **`master`** (větev `main` neexistuje). HEAD v době porovnání: `ac77487` (30. 11. 2026 21:53 SEČ, jen dokumentace `docs/ARCHITEKTURA.md`). Poslední změna Python zdrojáku v `station_agent/` na GitHubu: 12. 10. 2026 11:09 SEČ (`e46e780`, ochrana SSB kolem FT8/FT4/FT2).

### Ranní záloha (`StationAgent.puvodni.exe`, 11:13) odpovídá GitHubu

Zabalené `config.example.yaml` a všechny webové soubory (`station_agent/web/**`, včetně `selected_score.js`) mají stejné git blob SHA jako `master`. Volné soubory vedle exe na disku PC2 (`config.example.yaml` a `station_agent/web/**`, čas 11:13) jsou rovněž **bitově totožné** s GitHubem. Ranní build obsahuje tutéž sadu modulů jako GitHub (DX cluster, RBN, PSKReporter, scoring, aggregator, QRZ, notifications, …).

Tyto soubory v kořeni repozitáře se proto **nepřepisovaly**.

### Odpolední exe (16:46) je novější a jiná architektura

Aktuálně spouštěný `StationAgent.exe` je z 26. 11. 2026, tedy novější než poslední zdroj na GitHubu (12. 10. 2026). Není to jen novější build téhož kódu: zdrojem spotů je **tabulka clusteru běžícího Log4OM2** (UI Automation přes helper `log4om_grid.ps1`), AUTO TUNE vybírá podle **Reliability** z Log4OM2, ne podle skóre z více zdrojů. V balíku chybí adaptéry DX cluster / RBN / PSKReporter / QRZ i moduly `scoring`, `aggregator`, `notifications`, `dxcc`, `country_lookup`. Přibyly `station_agent.adapters.log4om_grid` a `station_agent.band_opening`.

Zabalené webové assety a `config.example.yaml` uvnitř tohoto exe se liší od GitHubu (menší UI bez `selected_score.js`, příklad konfigurace bez sekcí `sources` / `scoring` / `qrz` / `notifications` / `polling`). Právě tyto soubory exe při běhu používá (PyInstaller `_MEIPASS`). Volné soubory na disku vedle exe jsou pozůstatek ranní verze a běžící program je typicky nečte.

## Co šlo obnovit a co ne

Python zdroj z exe se **nepodařilo obnovit v čitelné, použitelné podobě**. Extrakce PyInstaller (pyinstxtractor-ng) vydala `.pyc` pro Python 3.12; dekompilace pycdc (Decompyle++) u většiny modulů selhala na opcodech 3.12 (`POP_JUMP_IF_NONE`, `MAKE_CELL`, `LOAD_FAST_AND_CLEAR`, dataclass uzly). Výstup obsahoval neúplné funkce a zástupné `<NODE:12>()` a **nesmí se commitovat** místo stávajícího zdrojáku.

Obnovit šlo originální, čitelné soubory zabalené v exe (ne bytecode):

- `Spustit_Station_Agent.bat` — přenosný spouštěč exe
- `pc2_runtime/config.example.yaml` — příklad konfigurace odpoledního buildu (prázdné údaje, bez tajemství)
- `pc2_runtime/station_agent/web/static/*` — GUI, které opravdu běží v aktuálním exe
- `pc2_runtime/station_agent/adapters/helpers/log4om_grid.ps1` — read-only čtení tabulky clusteru Log4OM2

Tyto soubory jsou pod `pc2_runtime/`, aby se nepřepsal aktuální GitHub strom (ten stále odpovídá ranní, vícestrojové verzi). Nejsou to náhrada za neobnovený Python zdroj.

## Co se záměrně necommitovalo

- `config.yaml` a zálohy `config.yaml.pred-*`
- `station_agent.sqlite3` a `station_agent.sqlite3.pred-novou`
- `test-err.log`, `test-out.log`
- `StationAgent.exe`, `StationAgent.puvodni.exe`
- dekompilovaný Python

PC2 samotné se při této synchronizaci neměnilo.
