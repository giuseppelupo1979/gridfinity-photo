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

![Schermata iniziale di Gridfinity Photo](img/01-home.jpeg)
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

## Come funziona, in parole semplici

L'idea di fondo sta tutta nel foglio A4. Un A4 misura sempre 210 per 297 millimetri,
quindi se compare per intero in una fotografia diventa un righello: una volta che il
software sa dove sono i suoi quattro angoli, sa anche quanto vale in millimetri
qualunque distanza nell'immagine.

Il resto viene da sé. Il programma individua il foglio, raddrizza la prospettiva come
se la foto fosse stata scattata perfettamente dall'alto, separa l'oggetto dalla carta
sfruttando la differenza di colore e ne ricava il contorno. Quel contorno diventa la
tasca del contenitore, che viene costruita rispettando le misure standard di Gridfinity
ed esportata nei formati che ogni stampante 3D accetta. Con una buona foto lo scarto sta
entro il mezzo millimetro.

![Analisi della foto e modello generato](img/03-modello.jpeg)
*Analisi di una foto di prova e modello generato: a sinistra la sagoma rilevata sul
foglio con il contorno estratto, a destra l'anteprima 3D del contenitore pronto da
esportare.*

Sotto il cofano ci sono strumenti liberi e piuttosto comuni: Python con FastAPI per il
server, OpenCV per la parte di visione, trimesh per la geometria tridimensionale, React
per l'interfaccia. Nessun servizio esterno e nessuna telemetria: le immagini restano
sulla macchina su cui gira il programma, che sia il mio portatile o il mio server.

La scansione tridimensionale funziona con lo stesso principio, portato più in là. Si
stampa un foglio A4 su cui sono disegnati otto quadrati in bianco e nero, i marker, che
il software riconosce uno per uno. Si appoggia l'oggetto al centro e ci si gira attorno
con il telefono. Guardando la deformazione dei marker in ogni fotografia, il programma
capisce da dove è stato scattato quello scatto, e usa le sagome dell'oggetto viste dai
vari lati come uno scultore userebbe delle mascherine: parte da un blocco e toglie tutto
ciò che, in almeno una fotografia, cade fuori dalla sagoma. Quel che resta è l'ingombro
dell'oggetto.

È un metodo volutamente povero e robusto, con una qualità che qui vale più della
precisione assoluta: sbaglia sempre per eccesso, mai per difetto. Per una tasca in cui
l'oggetto deve entrare, un ingombro appena abbondante si stampa e funziona, uno stretto
no.

![Pannello di scansione dopo la ricostruzione](img/06-scansione.jpeg)
*Il pannello sul computer a ricostruzione conclusa, qui con le immagini sintetiche usate
dalla suite di test: venti viste accettate, misure, incertezza dichiarata sull'altezza e
avviso sui limiti del risultato. Il QR è volutamente sfocato perché contiene la chiave
della sessione.*

## L'iPhone come strumento di misura

La parte che mi diverte di più è questa: per usare la scansione non si installa niente.
L'applicazione è un unico sito, e la stessa pagina che sul computer mostra il pannello
dei parametri, sul telefono si riorganizza e diventa uno strumento di ripresa. Sul
computer compare un codice QR, lo si inquadra con la fotocamera e il telefono entra
nella stessa sessione di lavoro. Da lì in poi il telefono fa la parte dello strumento e
il computer quella del laboratorio: le immagini partono da uno e vengono elaborate
dall'altro, che sta sulla stessa rete di casa.

Il telefono non serve solo come fotocamera. Mentre si cammina attorno all'oggetto
l'applicazione legge i sensori che ogni smartphone ha già, e li usa per capire se lo
scatto ha senso prima ancora di prenderlo.

La **bussola** dice da che lato ti trovi, e serve a coprire tutto il giro invece di
accumulare dieci fotografie quasi identiche. L'**accelerometro** misura l'inclinazione,
cioè quanto sei in alto rispetto al piano: è l'informazione che fa scattare l'avviso
«manca una vista bassa», perché senza le riprese quasi a filo del tavolo l'altezza
dell'oggetto non si riesce a misurare. Il **giroscopio** rileva quanto stai muovendo il
telefono, e mette in pausa la cattura quando il movimento è tale da produrre foto
mosse. La **fotocamera** lavora in continuo: non serve premere un pulsante, si cammina
lentamente e l'applicazione sceglie da sola gli istanti buoni, scartando il resto.

Al primo utilizzo iOS chiede il permesso di accedere a fotocamera e sensori di
movimento, esattamente come farebbe un'app scaricata dallo store, e senza quel consenso
la parte assistita resta spenta ma si può continuare scattando a mano.

Un'altra cosa che il telefono fa da solo è ridurre le fotografie prima di spedirle. Un
iPhone recente produce immagini da quarantotto megapixel, troppo pesanti da mandare una
dopo l'altra su una rete domestica; vengono rimpicciolite direttamente sul telefono,
conservando però il dato della lunghezza focale, che serve ai calcoli e che il
ridimensionamento cancellerebbe.

![Guida alla cattura sul telefono](img/08-telefono.jpeg)
*La pagina che si apre sul telefono inquadrando il QR: istruzioni di ripresa e anello di
copertura, che mostra quali lati mancano ancora e avvisa quando manca una vista bassa.*

Una precisazione che mi è stata chiesta più volte: **il LiDAR dell'iPhone non viene
usato**. Sarebbe la strada ovvia, ma funziona solo sui modelli Pro e resta chiusa dentro
le app native, mentre da una pagina web non è raggiungibile. Tutto qui nasce da
fotografie ordinarie e da sensori che hanno anche i telefoni di sei anni fa, il che
significa che il metodo funziona su qualunque smartphone, iPhone o Android che sia.

## Gli errori, che sono la parte interessante

Un racconto in cui tutto funziona al primo colpo è un racconto inventato. Qui gli errori
sono stati parecchi, e conviene distinguerli in tre famiglie, perché raccontano cose
molto diverse.

I primi li ha trovati l'AI da sola, perché prima di scrivere una funzione scriveva il
test che doveva superarla. Il caso più bello riguarda il foglio con i marker: nel primo
disegno erano leggermente troppo vicini fra loro, e siccome il riconoscimento pretende
un margine bianco attorno a ogni quadrato, non ne veniva riconosciuto nemmeno uno. Un
altro riguardava il calcolo della posizione della fotocamera, affidato a un metodo che
su un bersaglio piatto come un foglio semplicemente non regge, e che infatti restituiva
risultati grotteschi anche con dati perfetti. Un terzo faceva uscire la sagoma ruotata
di novanta gradi, per una banale inversione fra righe e colonne. Sono errori che con
qualche foto vera si sarebbero notati tardi e attribuiti chissà a cosa.

La seconda famiglia sono gli errori miei, cioè della specifica che avevo scritto io, e
qui la cosa interessante è che a smentirmi sono stati i numeri. Avevo chiesto di
considerare pieno un punto dello spazio quando almeno il novanta per cento delle
fotografie era d'accordo: sembra prudente, e invece impedisce al metodo di scavare, così
un oggetto da ottanta millimetri ne misurava novanta. Avevo anche scritto che bastava
fotografare da un'angolazione di trenta o quarantacinque gradi: misurando, un oggetto
alto trenta millimetri ne risultava trentotto, e tornava esatto solo scendendo quasi a
filo del tavolo. Da quella misura è nata una delle scelte di cui vado più contento:
l'applicazione dichiara quanto potrebbe sbagliare sull'altezza, invece di far passare
per esatto un numero che non lo è.

La terza famiglia è la più istruttiva, e sono gli errori che ho trovato io usando
l'applicazione, quelli che nessun test avrebbe mai prodotto. La prima fotografia
scattata col telefono ha risposto con un errore del server. Il foglio stampato aveva il
righello che passava sopra un marker e due scritte sovrapposte. Il codice QR portava il
telefono a un indirizzo che valeva solo per il computer, e quando è stato corretto il
telefono comunque non si collegava. La pagina sull'iPhone appariva minuscola, perché
mancava una singola riga che dice al browser di adattarsi allo schermo. Una fotografia
da quarantotto megapixel veniva rifiutata perché troppo grande. Gli incavi per le dita
finivano sul bordo esterno del contenitore invece che su ogni singola tasca, ed erano
larghi il doppio del necessario. E l'opzione che ammorbidisce il contorno sembrava non
fare niente: in realtà funzionava, ma l'anteprima mostrava un disegno che non la teneva
in conto, quindi per chi guardava lo schermo era come se il comando fosse rotto.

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

![Verifica della scala di stampa sul telefono](img/07-telefono.jpeg)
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
| 1 | `img/01-home.jpeg` | dopo l'introduzione |
| 2 | `img/03-modello.jpeg` | nel paragrafo su come funziona |
| 3 | `img/06-scansione.jpeg` | a chiusura del paragrafo sulla scansione |
| 4 | `img/08-telefono.jpeg` | nella sezione sull'iPhone come strumento |
| 5 | `img/07-telefono.jpeg` | nel paragrafo su ciò che è rimasto umano |
