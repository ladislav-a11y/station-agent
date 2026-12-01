# Station Agent

Windows DX asistent pro příjem s IC-7300 a Hamlib/rigctld. Seznam stanic čte z tabulky clusteru ve spuštěném Log4OM2. V tabulce zobrazuje Reliability, zemi, frekvenci, mód, stáří spotu, krátkou cestu (SP), hodnotu stupnice rotátoru a reportéra.

## Spuštění

1. Na Windows s Pythonem 3.10+ zkopíruj `config.example.yaml` jako `config.yaml` do kořene projektu.
2. Spusť Log4OM2 a otevři jeho tabulku clusteru.
3. Spusť `start_station_agent.bat`. Web otevře na `http://127.0.0.1:8765` při výchozím nastavení. Alternativně použij `python -m station_agent` nebo předej cestu pomocí `--config`.

`rig.mode: mock` je bezpečný výchozí režim přijímače. Pro fyzické ladění v místním `config.yaml` výslovně nastav `rig.mode: live` a adresu svého `rigctld`. Web přijímá spojení pouze z loopback adresy.

## Přehled adaptérů

| Integrace | Chování |
| --- | --- |
| Log4OM2 cluster (`log4om`) | Jediný zdroj spotů. Pomocný skript Windows UI Automation čte tabulku přibližně každých 10 sekund. Stav čtení je v boxu **Zdroje**. Při výpadku se tabulka kandidátů vyprázdní. |
| Log4OM2 historie (`log4om_lookup`) | Volitelný filtr přesných QSO v externím deníku s přístupem jen pro čtení. GUI zobrazuje stav ověření. |
| Log4OM2 UDP prefill (`log4om` v YAML) | Volitelný prefill při ručním zápisu do místní historie. Uložení do deníku Log4OM2 potvrzuje operátor. Příjem UDP prefillu na živé instanci čeká na ověření. |
| NOAA SWPC | Hodinová aktualizace Kp, SFI a slunečního větru v boxu **Šíření**. Hodnoty slouží výhradně k zobrazení. |

Pro každou kombinaci značky, pásma a módu se použije nejnovější řádek v limitu `spot_max_age_minutes`. Výchozí řazení je podle Reliability sestupně a při shodě podle času od nejnovějšího. Neznámá Reliability se zobrazuje jako „?“.

AUTO TUNE používá `autotune.min_reliability` a `autotune.min_reliability_delta`. Přeladění respektuje HOLD, minimální dobu držení, aktivní filtry, kontrolu historie a kontrolu pásmového plánu. Kandidát bez známé Reliability je způsobilý pouze pro ruční ladění. Tlačítko **Naladit** v řádku nastaví frekvenci a mód a po úspěchu zapne HOLD. HOLD se uvolní tlačítkem **Vypnout HOLD** nebo zapnutím AUTO TUNE. Mód opravený podle frekvence je v tabulce podtržený a používá se i pro filtry a ladění. Pro SSB obě cesty používají USB nebo LSB z pole Modulation Type, je-li uvedeno. Naladěnou stanici lze ručně zapsat v panelu **Historie QSO**. Hodnota **Rotátor** je přepočet SP pro ruční nastavení.

Změna filtrů v GUI ihned spustí vyhodnocení AUTO TUNE nad aktuální tabulkou. Pokud naladěná stanice nebo stav přijímače neodpovídá výběru pásem a módů nebo stanici skryl filtr potvrzených QSO, AUTO TUNE může ihned přeladit na nejlepšího kandidáta splňujícího minimum Reliability. V takovém případě se doba držení ani minimální rozdíl Reliability neuplatní. Bez vhodného kandidáta přijímač zůstane na poslední frekvenci a GUI uvede důvod. HOLD, vypnuté AUTO TUNE, práce v Log4OM2, rozepsané spojení a chyby čtení clusteru nebo stavu přijímače přeladění blokují.

Spot naladěné stanice se v clusteru ověřuje podle značky, přesné frekvence a módu. Pokud splňuje aktivní filtry, ochrana zůstává i při sloučení řádků. Po potvrzeném zmizení nebo expiraci spotu se jeho Reliability vymaže a GUI jej označí jako chybějící. Při chybě čtení clusteru jej GUI označí jako neověřitelný. Chyba kontroly historie QSO v Log4OM2 vypne účinek filtru potvrzených QSO pro dané načtení.

Starší `config.yaml` lze ponechat. Sekce `sources`, `polling`, `qrz` a `notifications` se ignorují. Staré klíče `scoring.min_score`, `scoring.spot_max_age_minutes` a `autotune.min_score_delta` jsou kompatibilní s novým nastavením.

## Testy a sestavení

```powershell
python -m unittest discover -s tests -v
python -m pytest
python -m PyInstaller StationAgent.spec
```

Testy nového zdroje používají `tests/data/log4om_grid_sample.json` a podvržený výstup procesu. Onefile `dist\StationAgent.exe` obsahuje webové soubory a původní skript `log4om_grid.ps1`. Výchozí `config.yaml` načítá vedle EXE.
