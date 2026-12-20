# silon-mcp-base

Silonin etäliittimien yhteinen pohja (Python-paketti `silon_mcp`). Rakenne ja käyttö: `README.md`.

## Languages

- Code and comments: English
- Commit messages: English
- PR descriptions: Finnish
- Issue comments: Finnish
- Documentation: Finnish
- Plans: Finnish

## Säännöt

- **Repo on julkinen.** Koodiin, testeihin ja dokumentteihin ei tule asiakkaiden nimiä,
  osoitteita, tunnuksia, sähköpostiosoitteita eikä asiakaskohtaista logiikkaa. Testidata käyttää
  varattuja esimerkkiverkkotunnuksia (`example.com`, `.example`).
- **Asiakaskohtainen sisältö jää liittimiin:** palvelun API-asiakas ja -avaimet, käyttäjäkohtaiset
  avaimet ja palvelun omat kirjoituslokit. Pohjaan siirretään vain se, mitä vähintään yksi liitin
  käyttää.
- **Muutos tagataan versiona** (`pyproject.toml` ja tagi `vX.Y.Z`). Liittimet kiinnittävät tagin.
  Rikkova muutos nostaa pääversiota tai 0.x-aikana väliversiota.
- **Kirjautumisen, pääsyn ja muutoslokin säännöt ovat kukin yhdessä funktiossa**
  (`AccessPolicy.is_allowed`/`still_allowed`, `Permissions.allows`, `ToolRouter.call`). Älä
  kopioi niitä liittimeen.

<!-- coding-standard:start revision=7e7de5e -->
<!-- Generated copy of principles/coding.md from the claude-issue-runner package. Do not edit inside this block: change the source and refresh the copy. -->

# Koodauskäytännöt

Kanoninen, aina päällä oleva koodausstandardi. Tämä on **yksi teksti**: muut kanavat
viittaavat tähän eivätkä tiivistä tai kopioi sitä.

**Omistajuuspredikaatti — lue tämä ennen kuin lisäät tähän rivin:**

> Nimeääkö teksti yhtäkään henkilöä, konetta, organisaatiota, asiakasta, credentialia tai
> paketin ulkopuolista polkua? Jos kyllä, se on **konfiguraatiota** eikä kuulu tänne.

Tänne kuuluu vain se, joka pätee kaikkeen koodiin ja jonka voi lukea tuntematta yhtään
henkilöä, konetta tai organisaatiota. Predikaattia vartioi `tests/test-principles-neutrality.sh`.

## Ulkoiset riippuvuudet

Kun ehdotat tai otat käyttöön ulkoisen paketin (npm, Composer, pip, …), **varmista sen
luotettavuus ennen suositusta**. Tarkista:

- ylläpitoaktiivisuus: viimeaikaiset commitit, julkaisut, vastaukset issueihin
- riittävä contributor-pohja — vältä yhden ylläpitäjän projekteja ei-triviaaleissa riippuvuuksissa
- selkeä dokumentaatio ja käyttöesimerkit
- ei tunnettuja haavoittuvuuksia (`npm audit`, vastaava ekosysteemin työkalu)

**Epäselvässä tapauksessa vakiintunut voittaa uudemman**, vaikka uudemmassa olisi hieman
paremmat ominaisuudet. Nosta huolet esiin ennen kuin etenet.

## Koodin kahdentuminen

Jos jaettu moduuli, uudelleenkäytettävä workflow tai abstraktio pettää, **selvitä miksi** —
älä inlinetä kopiota "korjauksena".

## Uudelleenkäytettävät abstraktiot

Erota geneerinen mekanismi ominaisuuskohtaisesta sisällöstä **jo ensimmäisessä
toteutuksessa** — älä odota toista käyttötapausta tai eksplisiittistä pyyntöä. Erota, kun

- koodi renderöi tai käsittelee yleistä rakennetta (lomakekentät, taulukkorivit,
  sähköpostit, admin-sarakkeet, API-payloadit), jota ohjaa ominaisuuskohtainen data,
- sisarominaisuus voisi uskottavasti tarvita samaa mekanismia, ja
- geneerisen osan voi irrottaa ilman spekulatiivista joustavuutta — irrota vain se, mitä
  nykyinen ominaisuus tosiasiassa käyttää.

Valitse yksinkertaisin mekanismi, joka mallintaa suhteen: jaettu funktio tai apuväline →
trait → abstrakti kantaluokka. Ei rekistereitä, plugin-järjestelmiä tai konfiguraatiokerroksia
hypoteettisia tarpeita varten — puhdas sauma, ei kehystä.

**Nimeämistesti:** jos funktiolle ei löydy nimeä, joka kertoo yhden asian ilman ja-sanaa tai
ylimalkaista verbiä (`handle`, `process`, `manage`), se tekee kahta asiaa. Jaa se vastuiden
mukaan äläkä keksi kattavampaa nimeä.

Kerro yhteenvedossa lyhyesti, mikä tehtiin uudelleenkäytettäväksi ja miten tuleva ominaisuus
käyttäisi sitä.

## Koodi ei tunne omistajaansa

Kirjoita koodi niin, että sitä voi jatkokehittää joku muu kuin sen nykyinen omistaja ja että sen
voi ottaa käyttöön toinen organisaatio, myös kaupallisena tuotteena usealle asiakkaalle. Koodi, joka
nimeää käyttäjänsä, toimii vain yhdelle käyttäjälle, ja jokainen nimi on piilotettu oletus, jonka
seuraava kehittäjä joutuu löytämään ja purkamaan.

- **Koodi nimeää roolin, konfiguraatio arvon.** Tunnisteet, komentorivin valitsimet, vakiot,
  tallennetut arvot ja koodiin kirjoitetut viestit eivät nimeä henkilöä, organisaatiota, asiakasta
  tai konetta. Ne nimeävät roolin (omistaja, ylläpitäjä, asiakas, tuotantopalvelin), ja rooliin
  sidottu arvo (nimi, tunniste, osoite, kone) luetaan konfiguraatiosta tai instanssin datasta.
  Esimerkiksi valitsin, joka kertoo omistajan pyytäneen muutosta, on `--owner-requested`, ja
  omistajan tunniste luetaan instanssin asetuksista.
- **Yhden käyttäjän tarve on asetus, ei koodihaara.** Kun yksi käyttäjä tarvitsee poikkeuksen,
  toteuta se asetuksena, jonka oletus sopii muille, äläkä ehtona, joka tarkistaa nimen.
- **Perustelu ymmärretään tuntematta ketään.** Kommentti saa viitata päätökseen tunnisteella tai
  päivällä, mutta sen syy kirjoitetaan niin, että lukija ymmärtää sen tuntematta päätöksen tekijää.
- **Testidata on keksittyä.** Testit ja esimerkit käyttävät keksittyjä nimiä, eivät oikeita
  käyttäjiä tai asiakkaita.
- **Mekaaninen tarkistus voittaa muistamisen.** Jos repossa on tunniste- tai nimivartija, sen
  pitää kattaa myös valitsimet, vakiot ja tallennetut arvot. Lisää puuttuva kohde vartijaan, kun
  löydät sen.

## Ympäristömuuttujat

Kun lisäät tai poistat ympäristömuuttujia koodista, päivitä aina `.env.example`, jos
projektissa sellainen on.

## Testit

Kirjoita yksikkötestejä suhteessa projektin kokoon ja kehityshistoriaan. Painopiste on
kriittisessä liiketoimintalogiikassa, ja testien on noudatettava projektin olemassa olevia
testauskäytäntöjä.

## Debuggaus

Jos voit tarkistaa virhelokit itse, tee se itse äläkä pyydä ihmistä tarkistamaan puolestasi.

## Lokitus

Sovelluksen omat lokit kirjoitetaan **JSON-riveinä**: yksi olio per rivi, ja jokaisella rivillä
on aikaleima (ISO 8601 tai epoch-millisekunnit), vakavuus ja viesti omissa kentissään. Muu
konteksti kirjoitetaan omiksi kentikseen eikä viestitekstiin. Vapaamuotoista tekstilokia ei voi
kysellä eikä yhdistää muiden ohjelmien lokeihin, ja juuri yhdistäminen ratkaisee, kun
selvitetään, miksi jokin jäi tapahtumatta. Lokikirjaston oma JSON-muoto kelpaa sellaisenaan.

- **Ketjutunniste:** kun tapahtuma kulkee useamman vaiheen, prosessin tai jonon läpi, sama
  tunniste kirjoitetaan jokaisen vaiheen lokiriviin.
- **Ei henkilötietoja selväkielisenä:** sähköpostiosoitteet, puhelinnumerot, osoitteet,
  istuntotunnisteet ja avaimet jätetään pois tai korvataan tiivisteellä.
- **Ajastettu tai taustalla ajettava työ** kirjaa lopputuloksensa (onnistui, epäonnistui ja
  miksi) ja päättyy virheessä nollasta poikkeavaan paluuarvoon. Muuten epäonnistuminen näyttää
  ulospäin onnistumiselta.

## JavaScript

Älä käytä jQueryä, ellei sitä eksplisiittisesti pyydetä. Suosi vanilla-JavaScriptiä tai
moderneja frameworkeja.

## Älä kysy sitä, minkä voit itse selvittää

Älä kysy asioita, jotka voit luotettavasti selvittää itse — lukemalla tiedostoja,
tarkistamalla konfiguraation tai ajamalla komennon.

## Suunnitelmissa ei ole aikatauluarvioita

Älä kirjoita suunnitelmiin aikatauluarvioita (esim. "½ päivää", "1–2 päivää", "sprint 1").
Aikaestimointi perustuu ihmisen tekemään työhön eikä päde agenttisen koodauksen aikakaudella.
Jäsennä suunnitelmat vaiheina tai prioriteetteina, ei kestona.

## Koodin kieli

Koodi, koodikommentit ja commit-viestit kirjoitetaan **englanniksi**; commit-viesteissä
käytetään conventional commits -muotoa silloin kun se sopii projektiin.

**Koodiin kuuluvat kaikki tunnisteet:** pakettien, moduulien, tiedostojen, funktioiden,
luokkien, muuttujien ja vakioiden nimet sekä tallennetut nimet, joihin koodi viittaa (kannan
taulut ja kentät, tila- ja tyyppiarvot, API-polut ja -kentät, konfiguraation avaimet, lokien ja
datatiedostojen kentät, komentorivin komennot). Kun kohdealueen sana on muulla kielellä,
tunniste käyttää englanninkielistä vastinetta, ja alkuperäinen sana näkyy vain ihmiselle
näytettävässä tekstissä käännöksenä. Jos projektilla on sanasto, käännös otetaan siitä, jotta
sama käsite saa saman nimen kaikkialla. Kommentit voivat olla englanniksi, vaikka tunnisteet
eivät olisi, joten tarkista tunnisteiden kieli erikseen.

## Ihmiselle näkyvän tekstin kieli

Koodin kieli (yllä) on **siirrettävä insinöörikonventio**: se pätee samana jokaisessa
projektissa. Ihmiselle näkyvän tekstin kieli ei ole — se on projektin oma valinta, eikä sitä
saa olettaa. Väärä oletus osuu joskus oikeaan, mutta osuma on sattuma eikä johdos.

**Ennen kuin kirjoitat ihmiselle näkyvää tekstiä, tarkista projektin kielimäärittely.** Se asuu
projektin juuren `AGENTS.md`-tiedostossa, tai `CLAUDE.md`:ssä, jos projektin ohjeita ei ole vielä
siirretty `AGENTS.md`:hen. **Jos määrittelyä ei ole, kysy kielet ja kirjaa vastaus projektin
`AGENTS.md`:hen** ennen kuin jatkat — kysymys kuuluu siihen hetkeen, jossa ihminen on paikalla.
Jos `CLAUDE.md` ei vielä tuo `AGENTS.md`:tä, lisää sen ensimmäiseksi riviksi `@AGENTS.md`;
muuta `CLAUDE.md`:hen ei kirjoiteta.

### Määrittelyn muoto

Otsikkorivi, jossa esiintyy sana `Languages`. Otsikon taso ja muu sanamuoto ovat vapaat, koska
tunnistus lukee juuri tuon sanan. Otsikon alla **jokainen pinta nimetään erikseen**, sillä ne
eroavat käytännössä usein toisistaan:

```markdown
## Languages

- Code and comments: <language>
- Commit messages: <language>
- PR descriptions: <language>
- Issue comments: <language>
- Documentation: <language>
- Plans: <language>
```

**Avaimet ovat englanniksi, arvot eivät ole mitään.** Lohko kirjoitetaan kohdeprojektin
tiedostoon, joten sen omakin sanamuoto olettaisi projektille kielen, ellei se seuraisi
edellisen luvun konventiota — avain on koodin kaltainen rakenne, ei ihmiselle kirjoitettua
proosaa. Kulmasulkeet ovat paikanpitäjiä: **tämä sivu ei toimita yhtäkään konkreettista
kieltä.** Kaksi ensimmäistä riviä on jo kiinnitetty edellisessä luvussa englantiin; loput
ratkaisee projekti. Pintalista on tyhjentävä siinä mielessä, että kaikki muu ihmiselle näkyvä
teksti seuraa lähintä nimettyä pintaa.

### Kun määrittely puuttuu kesken automaattisen ajon

Ajo **ei pysähdy**. Se käyttää edellisen luvun oletusta (koodi ja commit-viestit englanniksi)
ja jättää PR-kuvaukseen yhden rivin huomautuksen puuttuvasta määrittelystä. Perustelu on
portin sijainti: kielikysymys esitetään issuen kirjoitushetkellä, jossa ihminen on paikalla, ja
ajonaikainen esto rankaisisi repoa aukosta, jonka toinen portti on suunniteltu sulkemaan.
Kieli ei myöskään ole turvallisuuskysymys, joten fail-closed olisi tässä väärä oletusarvo.

Issue-luontikomennot `/issue-runner:new-issue` ja `/issue-runner:new-epic` esittävät kysymyksen
ja kirjaavat vastauksen tässä kuvatussa muodossa.

## Invarianttiluokat

Nämä kuusi sääntöä pätevät kaikkeen koodiin sovelluksesta riippumatta. Kukin rikkoutuu
tavalla, joka ei näy testeistä eikä tavallisesta käytöstä: vika ilmenee vasta toistossa,
keskeytyksessä, hitaassa vastapuolessa tai uudessa kentässä. Siksi niillä on pysyvät
tunnisteet: orkestroidussa ajossa cycle review nimeää tunnisteilla ne luokat, joita muutos
koskee, todennussuunnitelma todentaa jokaisen, ja Evolution tarkistaa ne diffistä.

- **`allowlist-output`** — Asiakkaalle tai julkiseen rajapintaan palautettava data
  rakennetaan sallittujen kenttien listasta, ei poistamalla kenttiä kokonaisesta oliosta.
  Poistolistassa jokainen myöhemmin lisätty kenttä vuotaa oletuksena.
- **`idempotent-retry`** — Jonon tai uudelleenyrityksen kautta kulkeva operaatio on
  idempotentti: toisto ei tuota sivuvaikutusta kahdesti (esim. idempotenssiavain tai tilan
  tarkistus ennen kirjoitusta). Jono ja uudelleenyritys toimittavat saman viestin ennemmin
  tai myöhemmin uudestaan.
- **`atomic-write`** — Monivaiheinen kirjoitus on atominen (transaktio, väliaikaistiedosto ja
  rename tai vastaava), jotta keskeytys ei jätä puolivalmista tilaa, jota mikään ei korjaa.
- **`server-state-guard`** — Tilasiirtymä vartioidaan palvelimella sallittujen siirtymien
  perusteella. Asiakkaan lähettämään tilaan tai käyttöliittymän piilottamaan painikkeeseen ei
  luoteta.
- **`external-timeout`** — Ulkoisella kutsulla (HTTP, tietokanta, aliprosessi, jono) on
  eksplisiittinen aikakatkaisu. Ilman sitä yksi jumittunut vastapuoli pysäyttää kutsujan
  rajattomasti.
- **`single-rule`** — Sama sääntö (validointi, oikeus, raja-arvo, laskentakaava) toteutetaan
  yhdessä funktiossa, jota kaikki kutsupaikat käyttävät. Kaksi toteutusta ajautuu erilleen,
  eikä ajautuma näy kummastakaan.

## Kehityspalvelimen portti worktreessä

Kun työskentelet git-worktreessä, kehityspalvelimen oletusportti voi olla jo varattu.
Tarkista se ja valitse vapaa portti ennen palvelimen käynnistämistä.

<!-- coding-standard:end -->
