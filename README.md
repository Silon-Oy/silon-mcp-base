# silon-mcp-base

Silon Oy:n etäliittimien (remote MCP -palvelimien) yhteinen pohja, Python-paketti `silon_mcp`.
Liitin kuvaa vain omat työkalunsa, ja pohja hoitaa kaiken muun:

| Osa | Moduuli | Mitä tekee |
|---|---|---|
| Kirjautuminen | `oauth/` | OAuth 2.1 -valtuutuspalvelin Claudelle MCP SDK:n auth-moduulin päälle: dynaaminen rekisteröinti, PKCE (S256), sallitut paluuosoitteet ja Google-kirjautuminen. Koodeista, tunnisteista ja `state`-arvoista tallennetaan SQLiteen vain SHA-256-tiivisteet. |
| Pääsy | `oauth/access.py` | Sallitut käyttäjät: sähköpostiosoite (`ALLOWED_EMAILS`) tai Google Workspace -verkkotunnus allekirjoitetusta `hd`-tiedosta (`ALLOWED_DOMAINS`). Lista tarkistetaan jokaisella tunnisteen käytöllä, joten poisto tehoaa heti. |
| Käyttäjäkohtaiset työkalut | `permissions.py` | Jokainen työkalu kuuluu ryhmään, ja oikeustiedosto (TOML) antaa ryhmiä osoitteelle tai verkkotunnukselle. Ilman tiedostoa jokainen sallittu käyttäjä saa kaikki ryhmät. |
| Luku ja kirjoitus erikseen | `tools.py`, `changelog.py` | Kirjoittava työkalu merkitään `writes=True`. Sen jokaisesta kutsusta tallentuu muutoslokiin rivi ennen kirjoitusta (kuka, mikä työkalu, millä argumenteilla), ja lopputulos kirjataan kutsun jälkeen. Jos riviä ei saada talteen, kirjoitusta ei tehdä. Kirjoitusta ei koskaan yritetä uudelleen. |
| Hyväksyntälomake | `approval.py`, `tools.py` | Työkalu, jolla on `approval`-funktio, suoritetaan vasta, kun käyttäjä on hyväksynyt sen Claudessa avautuvalla lomakkeella. Lomake pätee samalle käyttäjälle, työkalulle ja argumenteille kerran ja kymmenen minuuttia. Jos tilanne on muuttunut sillä välin, lomake näytetään uudelleen. Vaatii asiakkaan, joka tukee MCP-versiota 2026-07-28 ja lomakkeita; muuten kutsu hylätään. |
| Tuloksen sallittujen kenttien lista | `allowlist.py` | Työkalun tulos kulkee sen `output_schema`-listan läpi, joten palvelun myöhemmin lisäämä kenttä ei vuoda mallille. |
| Lokit | `log.py` | JSON-rivit: aikaleima, vakavuus, viesti ja ketjutunniste (`request_id`) omissa kentissään. Sähköpostiosoitteet näkyvät vain tiivisteinä, ja rekisteröidyt salaisuudet, tiivisteet ja henkilötunnukset peitetään. |
| Rajat | `ratelimit.py`, `tools.py`, `oauth/google.py` | Käyttäjäkohtainen pyyntöraja minuutissa, aikaraja jokaiselle työkalukutsulle ja eksplisiittinen aikakatkaisu Googlen kutsuille. |
| Sovellus | `app.py` | `create_app` kokoaa edellä olevat Starlette-sovellukseksi (`/mcp`, kirjautumisreitit, `/health`), ja `serve` käynnistää sen. |

## Käyttö liittimessä

Riippuvuus versiotagilla:

```toml
dependencies = ["silon-mcp @ git+https://github.com/Silon-Oy/silon-mcp-base@v0.2.0"]
```

Liitin kuvaa työkalunsa ja käynnistää palvelimen:

```python
from silon_mcp.app import create_app, serve
from silon_mcp.tools import Tool, ToolContext


async def whoami(context: ToolContext) -> dict:
    return {"email": context.user_email}


TOOLS = [Tool(name="whoami", description="…", handler=whoami, group="read")]

if __name__ == "__main__":
    raise SystemExit(serve(lambda settings: create_app(settings, TOOLS, name="oma-liitin")))
```

Kokonainen esimerkki, jossa on luku- ja kirjoitustyökalu, Dockerfile ja asetuspohja:
[`examples/minimal_connector/`](examples/minimal_connector/).

Liittimen omat asetukset luetaan erikseen. Jos ne ovat virheellisiä, liittimen `build`-funktio
nostaa `ConfigError`in, ja `serve` lopettaa paluuarvolla 2 kertomatta arvoa. Liittimen omat
lokikentät sallitaan `serve(..., extra_log_fields=[...])`-parametrilla.

## Asetukset

Kaikki muuttujat ja niiden rajat ovat `src/silon_mcp/config.py`:n alussa. Pakollisia ovat
`PUBLIC_URL`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `ALLOWED_REDIRECT_URIS` ja vähintään
toinen muuttujista `ALLOWED_EMAILS` ja `ALLOWED_DOMAINS`. Ilman niitä palvelin ei käynnisty.

Google-kirjautumiseen tarvitaan Google Cloud Consolessa OAuth-asiakas (tyyppi Web
application), jonka sallittu paluuosoite on `<PUBLIC_URL>/oauth/google/callback`. Clauden
paluuosoitteet ovat `silon_mcp.config.CLAUDE_REDIRECT_URIS`:ssä, ja ne annetaan
`ALLOWED_REDIRECT_URIS`-muuttujaan.

Kun `PUBLIC_URL` on julkinen osoite, palvelin vastaa vain sen isäntänimeen (`/health` on
poikkeus) ja voi kuunnella osoitetta 127.0.0.1 käänteisen välityspalvelimen takana.

## Kehitys

```bash
uv sync
uv run ruff check . && uv run ruff format --check .
uv run pytest
docker build -f examples/minimal_connector/Dockerfile -t silon-minimal-connector .
bash scripts/docker-smoke.sh silon-minimal-connector
```

Testit eivät käytä verkkoa: Google korvataan `tests/helpers.py`:n `FakeGoogle`-väärennöksellä.

## Versiot

Semanttinen versio `pyproject.toml`:ssä ja sama tagi (`v0.2.0`). Liittimet kiinnittävät tagin,
joten muutos ei siirry liittimeen ennen kuin sen riippuvuus päivitetään.

## Lisenssi

MIT, ks. [LICENSE](LICENSE).
