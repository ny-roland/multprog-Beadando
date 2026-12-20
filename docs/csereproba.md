# Felhős cserepróba – napló és eredmény

> ✏️ Ezt a fájlt a valódi próba után töltsd ki. A naplóból **előtte** töröld a titkokat
> (a program a kapcsolati címek jelszavát és a Bearer tokent már kitakarja, de nézd át).

## Előkészítés

1. `.env` kitöltve (`RENDER_*`, `BACKEND_PUBLIC_URL`, `ADMIN_TOKEN`), a backend Renderen fut.
2. Tervezett karbantartás beállítása (a lejárat kivárása helyett):
   ```
   PLANNED_MAINTENANCE_AT=2026-12-21T09:00:00Z
   MAINTENANCE_REQUEST_ID=2026-12-proba-1
   SWAP_APPROVED_SOURCE_ID=dpg-...      # a jelenlegi példány
   DELETE_APPROVED_SOURCE_ID=dpg-...    # ugyanaz
   CHECK_INTERVAL_SECONDS=120
   ```
3. A próba előtt vegyél fel néhány új rekordot és módosíts egyet a felületen (így látszik, hogy a mentés a friss állapotot őrzi).

## Futtatás

```bash
python -m maintenance monitor --allow-swap
```

Az időzített ellenőrzés esedékesnek látja a karbantartást, és végigfuttatja a cserét. Utána a következő
ellenőrzés már `already_done` döntést hoz, és az új példányt ellenőrzi.

## Napló

✏️ Másold ide a `maintenance_state/maintenance.log` releváns részét (titkok nélkül):

```
...
```

## Eredmény

| | |
|---|---|
| Régi példány | ✏️ dpg-... (törölve) |
| Új példány | ✏️ dpg-... |
| Mentésfájl | ✏️ backup_dpg-..._....json |
| Visszaállítás ellenőrzése | ✏️ termékek: N sor, mozgások: M sor, kapcsolatok OK, szabály: K javaslat egyezik, azonosítóképzés OK |
| Utóellenőrzés | ✏️ API tartalom egyezik, szabály egyezik, írászár aktív, próbaírás OK |
| Időtartam | ✏️ |
