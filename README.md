# Piattaforma campagne FitActive

Crea su Meta le campagne **a modulo contatti** di tutte le palestre FitActive: si carica la grafica, si scrive il testo,
si scelgono le palestre e la piattaforma prepara tutto **in pausa**. Quando è tutto a posto si preme **Pubblica**.

## Avvio

```bash
cd "/Users/lorenzoclerici/Desktop/Automazione Fit Active "
.venv/bin/python run.py
```

Poi apri http://127.0.0.1:5051. Non c'è login: la piattaforma è per l'uso interno dell'agenzia, in locale.

Se la cartella `.venv` non esiste (altro computer):

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

**Avvio semplice:** doppio clic su `Avvia piattaforma.command` (accende la piattaforma e apre il browser; resta accesa
finché la finestra del Terminale è aperta). Se il link http://127.0.0.1:5051 non si apre, la piattaforma è spenta.

## Come funziona

| Passaggio | Cosa succede |
|---|---|
| 1. Nuova campagna | Nome (uguale per tutte), palestre, **una o più inserzioni** (ognuna con testo, titolo, pulsante, grafica Feed 4:5 e Storie 9:16), budget e date. |
| 2. Prepara | Salva la campagna. **Non** scrive nulla su Meta. |
| 3. «Crea bozze su Meta (in pausa)» | Per ogni palestra crea **una campagna e un gruppo di inserzioni** e, dentro il gruppo, creatività + inserzione per ciascuna inserzione scelta, tutto in **PAUSA**, sull'account e sulla Pagina giusti, con il targeting della palestra e il suo ID modulo. |
| 4. «Pubblica selezionate» | Attiva inserzioni, gruppo e campagna (chiede conferma con budget totale). |
| «Metti in pausa» | Rimette in pausa le campagne attive. |

### Più inserzioni nella stessa campagna
Nella pagina «Nuova campagna», «+ Aggiungi un'altra inserzione» (massimo 10). Tutte le inserzioni di una palestra stanno
nello **stesso gruppo di inserzioni**: stesso targeting, budget e date, e il budget è uno solo, che Meta divide tra loro.
Ognuna ha testo, titolo, descrizione, pulsante e grafiche proprie (uguali per tutte le palestre). Il nome è quello della
campagna con «- Inserzione 2», «- Inserzione 3»… oppure il nome che dai a ciascuna.
Se la creazione si interrompe a metà, si ripete il pulsante «Crea bozze»: vengono create solo le inserzioni mancanti.
Pubblicando si accendono prima le inserzioni, poi il gruppo e per ultima la campagna (se qualcosa si interrompe la campagna
resta in pausa e non spende); mettendo in pausa si ferma prima la campagna. Tutte le inserzioni vanno insieme: non si può
pubblicarne solo alcune.

### Creare il modulo contatti dalla piattaforma (pagina «Moduli»)
Il modulo è uguale per tutte le Pagine ma su Meta ogni Pagina ha il suo, con un **ID diverso**. In «Moduli»:
1. **Modello** (nome, domande, privacy, schermata finale): di partenza è la copia del modulo «bf standard». Un modulo di Meta
   non si modifica dopo la creazione, quindi un cambio al modello vale solo per i moduli creati da quel momento.
2. **Crea sulle Pagine selezionate**: solo dove manca l'ID modulo. L'ID creato viene salvato nella palestra e usato da tutte
   le campagne. Se sulla Pagina c'è già un modulo ATTIVO con lo stesso nome lo collega invece di crearne un secondo (utile anche
   dopo un'interruzione di rete: si può riprovare senza duplicare). In simulazione non crea nulla e non salva ID.
3. **Elenco per Relatia**: palestra e ID, da copiare per le regole.
I moduli creati sono subito attivi e non si cancellano (solo archivio). Provato su Nerviano il 27/11/2026 con un modulo di prova
poi archiviato. Serve il permesso `pages_manage_ads` e il controllo della Pagina da parte dell'utente di sistema.

### Modalità simulazione e reale
Si parte in **simulazione**: tutti i passaggi funzionano ma non viene scritto nulla su Meta (si vedono le richieste che
verrebbero inviate). Per passare alla modalità **reale**: Impostazioni → scrivere `REALE` → Attiva. Consigliato: prima una
prova su **una sola palestra pilota**, poi controllare in Ads Manager che le bozze siano identiche a quelle manuali.

### Regole fisse (uguali alle campagne attuali)
Obiettivo Contatti con modulo istantaneo · ottimizzazione «Generazione di contatti» · strategia «costo più basso» ·
creatività con grafica Feed e grafica Storie/Reel (regole per posizionamento) · link segnaposto `http://fb.me/` ·
nessuna modifica automatica della grafica da parte di Meta. Budget a livello di campagna o di gruppo: Impostazioni.

### Dati delle palestre
`data/seed_gyms.json` contiene, per ogni palestra: Pagina, Instagram, account pubblicitario (ID reale), Business Manager
e targeting (letto dal gruppo di inserzioni di riferimento su Meta). Si rigenera con:

```bash
.venv/bin/python tools/build_seed.py        # solo lettura su Meta; --refresh ignora la cache
```

poi «Impostazioni → Ricarica i dati delle palestre» (gli ID modulo e le note non vengono toccati).
Le 5 palestre senza Pagina (Rovigo est, Venezia, Verona Salisburgo, San Donà di Piave, Vicenza Palladio) sono in
stand-by: si sbloccano aggiungendole in `STANDBY`/`GYM_MAP` di `tools/build_seed.py`.

## Versione dell'API di Meta
Si imposta in `.env` (`META_API_VERSION`, ora `v26.0`). Le versioni vecchie scadono: ogni tanto va aggiornata.

## Sicurezza
- Il token Meta sta solo in `.env` (mai nel database, nei log o nell'interfaccia) e viaggia nell'header Authorization; l'unica eccezione è la «Verifica del token», dove Meta richiede il token come parametro della richiesta di controllo.
- **Nessun login**: chiunque riesca ad aprire la piattaforma può creare e pubblicare campagne. Per questo risponde solo se aperta da `127.0.0.1`/`localhost` (rifiuta altri indirizzi) e ogni modulo ha la protezione CSRF, così nemmeno una pagina web esterna può usarla dal tuo browser.
- **Non metterla online senza aggiungere prima un accesso con utente e password** (e HTTPS).
- La piattaforma lavora **solo** sugli account e sulle Pagine delle palestre elencate: nessun altro cliente.
- «Pubblica» chiede sempre conferma; ogni azione importante finisce nel registro «Attività» (senza login, senza il nome di chi l'ha fatta).
- Il server di `run.py` è solo per uso in locale (127.0.0.1). Per metterla online serve un server di produzione dietro HTTPS, con **un solo processo** (es. `gunicorn -w 1 --threads 4`): i lavori in background sono in memoria.

## Struttura
```
run.py                 avvio
app/                   piattaforma (Flask): views, services (regole e richieste a Meta), meta (client), db, auth (solo CSRF e controllo indirizzo)
tools/build_seed.py    legge file Excel + Meta e produce data/seed_gyms.json
scripts/check_meta_token.py   controlla permessi, account e Pagine del token
tests/test_flow.py     prova end-to-end in simulazione (non tocca dati veri)
```
