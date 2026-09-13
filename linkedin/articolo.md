# Dalla foto al contenitore stampato in 3D

**Titolo scelto:** Dalla foto al contenitore stampato in 3D
**Alternative:** «Ho scritto i requisiti, l'AI ha scritto il codice» · «Venti scatti, sette buoni: la diagnosi l'ha fatta la misura»

---

Tutto è partito da un problema domestico e molto poco nobile: un cassetto pieno di
oggetti che non stanno in piedi. Gridfinity è lo standard aperto che risolve questa
cosa, una griglia modulare con passo da 42 millimetri e altezze multiple di 7, per cui
esistono migliaia di contenitori già pronti. Il punto è che il contenitore giusto per
*quell'* oggetto lì, quello dalla forma strana, non esiste quasi mai. Va disegnato, e
disegnarlo significa misurare con il calibro, aprire un CAD e passarci la serata.

Avevo già uno script da riga di comando che generava il modulo Gridfinity partendo da
parametri numerici. Funzionava, ma restava il pezzo noioso: le misure le dovevo
prendere io, a mano, una per una. L'idea era semplice da enunciare e fastidiosa da
realizzare: fotografo l'oggetto appoggiato su un foglio A4, il foglio fa da riferimento
metrico, il software ricava la sagoma reale e ne genera il contenitore pronto da
stampare in STL e 3MF.

Quello che è diventato, tre giorni di lavoro dopo, è una webapp completa: analisi della
foto, correzione manuale della maschera con un pennello, generazione della mesh con
magneti, viti, scassi per le dita e bordo di impilamento, anteprima 3D nel browser,
esportazione e, nella versione successiva, una scansione tridimensionale vera fatta
girando attorno all'oggetto con l'iPhone.

![Schermata iniziale di Gridfinity Photo](img/01-home.png)
*L'applicazione all'avvio: a sinistra i parametri del contenitore, al centro il punto in
cui si trascina la foto.*

## Chi ha fatto cosa, detto chiaramente

Questa parte la metto prima del resto perché è la più facile da raccontare male.

Il codice di questo progetto **non l'ho scritto io**. L'ha scritto Claude Opus 5,
dentro Claude Code, a partire dai miei requisiti. Sono circa tremila righe di Python
per il backend, millequattrocento di TypeScript per l'interfaccia e milleseicento
righe di test, distribuite su ventuno commit e quattro versioni rilasciate. La scelta
delle librerie, l'architettura, la strategia dei test e gran parte della diagnosi dei
problemi sono farina del modello, non mia.

Il mio contributo è stato un altro, e non lo considero minore. Ho definito cosa doveva
fare l'applicazione e cosa no. Ho scritto la specifica della funzionalità di scansione
3D e, prima di farla implementare, ho chiesto al modello di criticarla e di
restituirmela corretta. Ho deciso quali delle funzionalità proposte accettare e quali
scartare, e ho preteso che ognuna fosse disattivabile invece che obbligatoria. A un
certo punto ho fermato un'implementazione già avviata e ho chiesto il rollback, perché
stava andando in una direzione che non mi convinceva. Ho stampato fisicamente il
tappetino di riferimento, ho misurato col righello, ho scattato le foto vere con il
telefono, ho stampato i pezzi e ho verificato se entravano. Ho portato io quattro
commit sviluppati fuori da quella sessione, poi rivisti insieme. E soprattutto ho fatto
il lavoro che nessun modello poteva fare al posto mio: usare la cosa sul serio e dire
con precisione che cosa non funzionava.

Quasi tutti i difetti seri di questo progetto li ho trovati usandolo, non leggendolo.

## Come è fatto, in breve

Il backend è FastAPI con Pydantic, la visione è OpenCV, la geometria è trimesh con il
motore booleano Manifold, l'interfaccia è React con Three.js per l'anteprima. Nessuna
API esterna, nessuna CDN, nessuna telemetria: le immagini non lasciano la macchina su
cui gira il server, che sia il mio portatile o il mio VPS.

Il percorso della foto singola è lineare: si trova il foglio A4 nell'immagine, si
raddrizza la prospettiva con un'omografia che porta il foglio a una scala fissa di un
decimo di millimetro per pixel, si isola l'oggetto per distanza di colore nello spazio
LAB rispetto al bianco della carta, si rifinisce con GrabCut, si estrae il contorno e
lo si trasforma nella tasca del contenitore. Con una buona foto l'ingombro esce entro
mezzo millimetro o poco più.

![Analisi della foto e modello generato](img/03-modello.png)
*Analisi di una foto di prova e modello generato: a sinistra la sagoma rilevata sul
foglio con il contorno estratto, a destra l'anteprima 3D del contenitore pronto da
esportare in STL e 3MF.*

La scansione 3D è un'altra storia. Si stampa un foglio A4 con otto marker ArUco, si
appoggia l'oggetto al centro e si gira attorno scattando: per ogni fotogramma il
software calcola dove si trovava la fotocamera, ritaglia la silhouette dell'oggetto e
la usa per scavare un volume voxelizzato, prima a due millimetri e poi a uno. Da quel
volume nasce una mesh, e dalla mesh l'impronta che alimenta il generatore del
contenitore. È fotogrammetria, ma nella variante povera e robusta che si chiama visual
hull, scelta perché ha una proprietà utilissima: sbaglia sempre in eccesso. Per una
tasca in cui l'oggetto deve entrare, un ingombro leggermente abbondante si stampa, uno
stretto no.

![Guida alla cattura sul telefono](img/08-telefono.png)
*La pagina che si apre sul telefono inquadrando il QR: istruzioni di ripresa e anello di
copertura, che segnala quali settori mancano ancora e avvisa quando manca una vista
bassa.*

![Pannello di scansione dopo la ricostruzione](img/06-scansione.png)
*Il pannello sul computer a ricostruzione conclusa, qui con i fotogrammi sintetici usati
dalla suite di test: venti viste accettate, ingombro, incertezza dichiarata
sull'altezza, indice di affidabilità e l'avviso che la ricostruzione è l'ingombro
esterno. Il QR è volutamente sfocato perché contiene il token della sessione.*

## Gli errori, che sono la parte interessante

Un racconto in cui tutto funziona al primo colpo è un racconto inventato. Qui gli
errori sono stati parecchi e vale la pena distinguerli per tipo, perché dicono cose
diverse.

Ci sono stati errori che l'AI ha trovato da sola, scrivendo test prima del codice.
Il più istruttivo riguarda il calcolo della posizione della fotocamera: la funzione
usata inizialmente, `solvePnPRansac`, su un bersaglio piano è la scelta sbagliata,
perché campiona quaterne di punti complanari che sono configurazioni degeneri. Con dati
perfetti produceva errori di riproiezione fino a centosettantamila pixel, un numero
talmente assurdo da essere diagnostico. Sostituita con il solver dedicato ai piani,
l'errore tipico è sceso a mezzo pixel. Nello stesso modo sono emersi un layout del
tappetino in cui i marker si sovrapponevano di un quarto di millimetro, quindi nessuno
veniva rilevato, una calibrazione che sbagliava la focale del sei per cento perché su
un bersaglio piano focale e centro ottico sono correlati, e un'impronta ruotata di
novanta gradi perché OpenCV restituisce i contorni come colonna e riga, non come riga
e colonna.

Poi ci sono stati due casi in cui la mia specifica era semplicemente sbagliata, e a
dimostrarlo sono stati i numeri. Avevo chiesto di accettare un voxel come pieno con un
consenso del novanta per cento delle viste, tollerando qualche outlier: sembra
ragionevole e invece rompe il metodo, perché le viste che riescono a scavare un punto
sono pochissime e una soglia percentuale le mette sistematicamente in minoranza. Un
oggetto da ottanta millimetri usciva novanta. Avevo anche scritto che bastava scattare
tra i trenta e i quarantacinque gradi di elevazione: misurando, un oggetto alto trenta
millimetri usciva trentotto se si restava a trenta gradi, e trenta esatti solo
scendendo a otto. Il motivo è puramente geometrico, e da lì è nata una funzione che
dichiara all'utente l'incertezza sull'altezza invece di spacciare per esatta una misura
che non lo è.

Poi ci sono gli errori che ho trovato io usando l'app, e sono quelli che nessun test
sintetico avrebbe mai prodotto. La prima foto scattata col telefono restituiva errore
cinquecento, perché un valore numerico arrivava in un formato che il server non sapeva
serializzare. Il tappetino stampato aveva il righello sovrapposto a un marker, perché
nel formato SVG l'asse verticale cresce verso il basso e l'avviso che doveva stare in
alto finiva in fondo. Il QR code per collegare il telefono puntava a `localhost`, che
dal telefono significa collegarsi a sé stesso. Risolto quello, Safari diceva comunque
che non riusciva a connettersi, perché il server ascoltava solo sull'interfaccia
locale. La pagina sull'iPhone era minuscola, perché mancava una riga di dichiarazione
del viewport. Una foto da quarantotto megapixel veniva rifiutata perché troppo grande.
Gli scassi per le dita venivano ricavati sul perimetro del modulo invece che su ogni
singola cavità, ed erano larghi il doppio del dovuto per via delle calotte che la
libreria aggiunge alle estremità di un cilindro. L'opzione «leviga contorno» sembrava
non fare nulla, e in effetti dal punto di vista dell'utente non faceva nulla: l'effetto
c'era, ma l'anteprima mostrava il bordo della maschera invece del contorno vero, quindi
l'immagine restava identica.

## L'errore che ha corretto anche il modello

Il momento più interessante è arrivato quando ho segnalato che su venti scatti ne
venivano accettati sette, e che era troppo difficile ottenere foto valide. Il modello
ha formulato una diagnosi sicura di sé: la focale stimata era sbagliata del trenta per
cento. Poi ha fatto la cosa giusta, cioè è andato a prendere le mie venti foto vere dal
server e le ha misurate. La diagnosi era falsa: la focale era corretta. Le cause erano
tre e completamente diverse, tutte legate al fatto che i parametri della fotocamera non
venivano adattati all'orientamento e alla risoluzione di ogni singolo fotogramma, più
una soglia di accettazione più stretta del rumore di misura. Corretti quei tre punti,
gli stessi venti scatti passano tutti.

La lezione non riguarda il codice. Riguarda il fatto che un modello linguistico produce
ipotesi plausibili con grande scioltezza, e che l'unica difesa è pretendere che le
verifichi sui dati reali prima di toccare qualcosa. Quando è successo di nuovo, con
una funzionalità di calibrazione dedicata che sembrava indispensabile, la misura ha
detto che avrebbe migliorato l'errore da 2,3 a 1,9 pixel: un guadagno reale ma
marginale, e abbiamo lasciato perdere. Sapere cosa non vale la pena costruire è metà
del lavoro.

## Quello che è rimasto umano

Il tappetino l'ho stampato io, e l'ho misurato col righello, perché c'è un limite che
il progetto dichiara apertamente: una stampa in scala sbagliata è invisibile alle
immagini. Un foglio stampato al novantaquattro per cento produce fotografie
perfettamente coerenti e falsa tutte le misure del sei per cento senza lasciare alcun
segnale, perché il calcolo assorbe l'errore stimando la fotocamera un po' più lontana.
Non esiste algoritmo che lo scopra: serve un riferimento fisico, cioè un righello e una
persona. C'è un test che documenta questo limite, e se un giorno fallisse vorrebbe dire
che abbiamo trovato un segnale sfruttabile.

![Verifica della scala di stampa sul telefono](img/07-telefono.png)
*Il passaggio che nessun algoritmo può sostituire: il telefono chiede di misurare col
righello il segmento stampato sul tappetino, e spiega perché.*

Umana è stata anche ogni decisione di compromesso: quanto gioco lasciare, quanto
abbondare sull'ingombro, quali funzioni rendere opzionali, quando fermarsi. E umana è
la prova finale, che non è un test verde ma un pezzo di plastica che entra nel cassetto.

## Che cosa è cambiato davvero

Cinque anni fa un progetto così non l'avrei fatto. Non per mancanza di tempo, ma perché
tra me e il risultato c'erano quattro o cinque domini che non padroneggio: stima della
posa della fotocamera, calibrazione, segmentazione multi vista, ricostruzione
volumetrica, booleane robuste su mesh. Ognuno richiede settimane solo per capire cosa
cercare. Oggi quel dislivello è scavalcabile in una sera, e questo è il cambiamento
vero: non che l'AI scriva codice più veloce, ma che renda affrontabili problemi che
prima erano semplicemente fuori portata per un singolo con un'idea e qualche serata
libera.

Resta però una cosa che non si delega. Il modello sa costruire quasi tutto, ma non sa
se quello che ha costruito serve, e non sa se funziona finché qualcuno non lo mette in
mano al mondo reale. Il mio ruolo si è spostato tutto lì: dire cosa serve, provare sul
serio, riportare con precisione cosa non va, decidere quando è abbastanza. Il progetto
dichiara i suoi limiti in modo esplicito, dall'eccesso di ingombro del dieci o quindici
per cento all'oggetto bianco su carta bianca che non si isola, e questo l'ho preteso
esplicitamente: preferisco un'applicazione che ammette di non sapere a una che inventa
un numero.

## Dove si vede

L'applicazione gira su un mio VPS all'indirizzo **https://gridfinity.giuseppelupo.net**
L'interfaccia è pubblica e si può guardare; l'elaborazione delle immagini è protetta da
autenticazione, perché è un servizio personale su una macchina personale e le foto
caricate restano lì, cancellate automaticamente entro ventiquattro ore. Se qualcuno
vuole provarla davvero, scrivetemi e vi do accesso.

Il repository è privato, ma il diario di sviluppo con tutte le misure, i limiti trovati
e le decisioni prese è una delle cose di cui vado più fiero di questo lavoro, e sono
contento di mostrarlo a chi è curioso.


---

## Immagini da caricare nell'articolo

| Ordine | File | Dove |
|---|---|---|
| copertina | `copertina.png` | copertina dell'articolo |
| 1 | `img/01-home.png` | dopo l'introduzione |
| 2 | `img/03-modello.png` | dopo il paragrafo sulla pipeline della foto singola |
| 3 | `img/08-telefono.png` | nel paragrafo sulla scansione 3D |
| 4 | `img/06-scansione.png` | subito dopo, a chiusura del paragrafo |
| 5 | `img/07-telefono.png` | nel paragrafo su ciò che è rimasto umano |
