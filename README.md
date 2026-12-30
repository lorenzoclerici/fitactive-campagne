# Piattaforma campagne FitActive

Crea su Meta le campagne di tutte le palestre FitActive, **a modulo contatti** o di **notorietà**: si sceglie il tipo, si
carica la grafica, si scrive il testo, si scelgono le palestre e la piattaforma prepara tutto **in pausa**. Quando è tutto a posto si preme **Pubblica**.

## Avvio

```bash
cd "/Users/lorenzoclerici/Desktop/Automazione Fit Active "
.venv/bin/python run.py
```

Poi apri http://127.0.0.1:5051. In locale non c'è nessun accesso da fare.

Se la cartella `.venv` non esiste (altro computer):

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

**Avvio semplice:** doppio clic su `Avvia piattaforma.command` (accende la piattaforma e apre il browser; resta accesa
finché la finestra del Terminale è aperta). Se il link http://127.0.0.1:5051 non si apre, la piattaforma è spenta.

## Mettere online (GitHub → Vercel)

Online entra **chi ha il link di accesso** (`https://<sito>/entra/<chiave>`), senza utenti né password. Chi conosce solo
l'indirizzo del sito non vede nulla. Chi ha il link può fare tutto, anche pubblicare campagne che spendono.

Vercel non conserva file: database e grafiche stanno su **Turso** (database SQLite online).

1. **Database.** Su [Turso](https://app.turso.tech) crea un database (posizione: Francoforte, se disponibile). Copia
   l'indirizzo `libsql://…` e crea un token di accesso.
2. **Chiave del link.** Creane una nel Terminale e tienila da parte:
   ```bash
   python3 -c "import secrets; print(secrets.token_urlsafe(32))"
   ```
3. **Vercel.** «Add New → Project» e importa questo repository da GitHub. Prima di «Deploy», in *Environment Variables*:

   | Nome | Valore |
   |---|---|
   | `ACCESS_KEY` | la chiave del passo 2 (almeno 24 caratteri) |
   | `TURSO_DATABASE_URL` | l'indirizzo `libsql://…` |
   | `TURSO_AUTH_TOKEN` | il token di Turso |
   | `META_ACCESS_TOKEN` | il token di Meta (quello di `.env`) |
   | `META_API_VERSION` | `v26.0` |

4. **Primo accesso.** Apri `https://<nome-progetto>.vercel.app/entra/<chiave>`, poi Impostazioni → «Carica l'elenco
   palestre» e scegli `data/seed_gyms.json` dal computer (non è su GitHub). L'elenco si carica una volta: per aggiornarlo
   serve la variabile `ALLOW_GYM_IMPORT=1`.

Da sapere:
- La piattaforma online parte con un database **vuoto**: campagne e ID modulo salvati in locale non vengono copiati.
- Creando bozze, pubblicando o creando moduli **tieni aperta la pagina**: il lavoro avanza una palestra alla volta. Se la
  chiudi, dopo 5 minuti il resto viene annullato (non riparte da solo) e si ripreme il pulsante.
- Grafiche sopra i 4 MB: vengono compresse in JPG (limite di Vercel).
- Per togliere l'accesso a chi ha il vecchio link: cambia `ACCESS_KEY` e ripubblica.
- Il piano gratuito di Vercel (Hobby) è riservato dai suoi termini a uso personale e non commerciale: per l'agenzia serve
  il piano Pro.

## Come funziona

| Passaggio | Cosa succede |
|---|---|
| 1. Nuova campagna | Prima si sceglie il **tipo** (modulo contatti o notorietà), poi: nome (uguale per tutte), palestre, **una o più inserzioni** (ognuna con testo, titolo, pulsante, grafica Feed 4:5 e Storie 9:16), budget e date. |
| 2. Prepara | Salva la campagna. **Non** scrive nulla su Meta. |
| 3. «Crea bozze su Meta (in pausa)» | Per ogni palestra crea **una campagna e un gruppo di inserzioni** e, dentro il gruppo, creatività + inserzione per ciascuna inserzione scelta, tutto in **PAUSA**, sull'account e sulla Pagina giusti, con il targeting della palestra (e, per i contatti, il suo ID modulo). |
| 4. «Pubblica selezionate» | Attiva inserzioni, gruppo e campagna (chiede conferma con budget totale). |
| «Metti in pausa» | Rimette in pausa le campagne attive. |

### Nomi su Meta
Si scrive solo il nome generale. A campagna, gruppo di inserzioni e inserzioni la piattaforma aggiunge da sola
«- Nome palestra» (il nome è quello della pagina «Palestre»). Nella pagina della campagna si leggono i nomi finali prima di
creare le bozze. Le bozze già create su Meta non vengono rinominate.

### Più inserzioni nella stessa campagna
Nella pagina «Nuova campagna», «+ Aggiungi un'altra inserzione» (massimo 10). Tutte le inserzioni di una palestra stanno
nello **stesso gruppo di inserzioni**: stesso targeting, budget e date, e il budget è uno solo, che Meta divide tra loro.
Ognuna ha testo, titolo, descrizione, pulsante e grafiche proprie (uguali per tutte le palestre). Il nome è quello della
campagna con «- Inserzione 2», «- Inserzione 3»… oppure il nome che dai a ciascuna.
Se la creazione si interrompe a metà, si ripete il pulsante «Crea bozze»: vengono create solo le inserzioni mancanti.
Pubblicando si accendono prima le inserzioni, poi il gruppo e per ultima la campagna (se qualcosa si interrompe la campagna
resta in pausa e non spende); mettendo in pausa si ferma prima la campagna. Tutte le inserzioni vanno insieme: non si può
pubblicarne solo alcune.

### Campagne di notorietà
Stesso percorso (prepara → crea bozze in pausa → pubblica), con queste differenze (impostazioni riprese dalle campagne
di notorietà fatte a mano):
- obiettivo Notorietà, ottimizzazione «Copertura» con al massimo **2 volte in 7 giorni** per persona (si può cambiare, o
  scegliere «Ricordo dell'inserzione», che non ha il limite);
- **nessun modulo**: l'ID modulo non serve;
- **pulsante facoltativo** («Vedi dettagli» o «Scopri di più» con un link). Senza pulsante non si inviano link, titolo né
  descrizione;
- zona: di norma quella usata per i contatti; scrivendo un «Raggio (km)» vale quello per tutte le palestre scelte;
- per ora solo immagini, non video.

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
Campagne a modulo contatti: obiettivo Contatti con modulo istantaneo · ottimizzazione «Generazione di contatti» · strategia «costo più basso» ·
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
- Il token Meta sta solo in `.env` (online: nelle variabili di Vercel), mai nel database, nei log o nell'interfaccia, e viaggia nell'header Authorization; l'unica eccezione è la «Verifica del token», dove Meta richiede il token come parametro della richiesta di controllo.
- **Nessun utente e password.** In locale la piattaforma risponde solo da `127.0.0.1`/`localhost`; online solo a chi è entrato dal link di accesso. Ogni modulo ha la protezione CSRF.
- Il link vale come una chiave: chi lo riceve può creare e pubblicare campagne. Non va messo in chat pubbliche o documenti condivisi fuori dall'agenzia.
- La piattaforma lavora **solo** sugli account e sulle Pagine delle palestre elencate; online l'elenco non si può sostituire con il solo link.
- «Pubblica» chiede sempre conferma; ogni azione importante finisce nel registro «Attività» (senza il nome di chi l'ha fatta).
- Il repository è pubblico: non aggiungere mai `.env`, la cartella `data/` né file Excel/CSV del cliente.

## Struttura
```
run.py                 avvio in locale
index.py               avvio su Vercel (online)
app/                   piattaforma (Flask): views, services (regole e richieste a Meta), meta (client), db e turso (database),
                       storage (grafiche), jobs (coda dei lavori), auth (link di accesso e CSRF)
public/static/         stile e script del browser
tools/build_seed.py    legge file Excel + Meta e produce data/seed_gyms.json
scripts/check_meta_token.py   controlla permessi, account e Pagine del token
tests/test_flow.py     prova end-to-end in simulazione (non tocca dati veri)
tests/test_online.py   prova della versione online con un finto database Turso
```
