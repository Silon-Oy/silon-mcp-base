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
