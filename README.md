# Incohérences entre marchés liés de Polymarket

Repère les marchés crypto et météo dont les prix se contredisent, et mesure
combien de ces écarts resteraient rentables après frais. **Aucun ordre n'est passé.**

Pas besoin de prédire quoi que ce soit : si « BTC > 90 000 » se vend moins cher que
« BTC > 92 000 », un des deux prix est faux.

## Méthode

1. **Catalogue** (`catalogue.py`) : chaque marché ouvert devient une condition du type
   « telle grandeur tombe dans tel intervalle ».
2. **Groupes** : marchés portant sur la même grandeur, ou sur deux grandeurs toujours
   dans le même ordre.
3. **Logique** (`logique.py`) : un programme linéaire cherche le panier d'achats qui
   maximise `encaissement dans le pire des cas - coût - frais`, avec les prix et les
   quantités réellement proposés à la vente. Il faut au moins 0,5 c de gain par dollar
   garanti, 0,10 $ au total, et la taille d'ordre minimale sur chaque jambe.
4. **Relevé** (`releve.py`) : un passage toutes les 30 secondes. Un écart n'est retenu
   qu'après relecture de tous les carnets du groupe dans la même requête, puis il est
   suivi jusqu'à sa disparition.

| Famille | Règle |
|---|---|
| Seuils et tranches de cours | « above » et « price on » au même instant, même bougie Binance |
| Cours touché | « touche 55 000 » implique « touche 54 000 » |
| Périodes emboîtées | touché aujourd'hui implique touché cette semaine, ce mois, cette année |
| Cours final / touché | cours de midi au-dessus de X implique X touché ce jour-là |
| Échéances | « avant juin » implique « avant décembre », si les règles sont identiques |
| Seuils | « FDV above $300M » implique « above $200M » |
| Températures | une seule tranche gagne ; minimum du jour ≤ maximum du jour |
| Gagnant unique | au plus une réponse gagne |

Frais : `taux × p × (1 − p)` par part, taux lu dans l'API pour chaque marché.

## Résultats

[`data/bilan.md`](data/bilan.md), mis à jour pendant les relevés. Détail dans
`data/ecarts/` (un écart par ligne) et `data/releves/` (un passage par ligne).

## Utilisation

```bash
pip install -r requirements.txt
python -m incoherences.releve --dry-run              # un passage, sans enregistrer
python -m incoherences.releve --minutes 60           # une heure de relevé
python -m incoherences.bilan                         # bilan
python -m pytest -q tests
```

Sur GitHub, le relevé tourne presque en continu si le dépôt est public (minutes
gratuites). Si le dépôt est privé, il se limite à 2 minutes par lancement pour ménager
le quota mensuel.

## Limites

- « Garanti » suppose une résolution conforme aux règles. Un litige, une annulation ou
  un partage à parts égales peut casser la garantie.
- Le cours qui tombe exactement sur un seuil est négligé.
- Le gain suppose que toutes les jambes sont achetées aux prix affichés. En pratique,
  un robot plus rapide peut prendre l'une d'elles avant.
- L'argent reste bloqué jusqu'à la dernière échéance, parfois plus d'un an : le bilan
  sépare ces écarts-là.
- Un écart plus court que 30 secondes peut passer inaperçu.
- Les « Up or Down » ne sont pas couverts : leur référence vient de Chainlink, pas de
  Binance.
