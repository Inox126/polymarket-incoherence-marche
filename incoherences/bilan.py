"""
Bilan des relevés : combien d'écarts, combien d'argent, combien de temps.

    python -m incoherences.bilan      # affiche et écrit data/bilan.md
"""

from __future__ import annotations

import json

import pandas as pd

from .releve import DATA_DIR

RAPIDE_J = 31       # au-delà, l'argent reste bloqué trop longtemps pour un si petit gain
FUSION_S = 900      # même écart revu après une coupure plus courte : c'est le même


def charger(dossier: str) -> pd.DataFrame:
    fs = sorted((DATA_DIR / dossier).glob("*.csv"))
    return pd.concat([pd.read_csv(f) for f in fs], ignore_index=True) if fs else pd.DataFrame()


def fusionner(e: pd.DataFrame) -> pd.DataFrame:
    """Recolle un écart qui clignote ou que l'arrêt d'un relevé a coupé en deux."""
    e = e.assign(debut=pd.to_datetime(e["debut"]), fin=pd.to_datetime(e["fin"]))
    e = e.sort_values(["groupe", "debut"])
    trou = (e["debut"] - e.groupby("groupe")["fin"].shift()).dt.total_seconds()
    e["episode"] = (~(trou <= FUSION_S)).cumsum()
    debut, fin = (e.groupby("episode")[c].agg(f) for c, f in (("debut", "min"), ("fin", "max")))
    e = e.sort_values("gain", ascending=False).drop_duplicates("episode").set_index("episode")
    e["debut"], e["fin"] = debut, fin
    e["duree_s"] = (e["fin"] - e["debut"]).dt.total_seconds()
    e["annuel"] = e["rendement"] * 365 / e["jours"].clip(lower=1)
    return e


def duree(s: float) -> str:
    return "un seul passage" if s < 1 else f"{s:.0f} s" if s < 120 else (
        f"{s / 60:.0f} min" if s < 7200 else f"{s / 3600:.1f} h")


def rapport() -> str:
    r, e = charger("releves"), charger("ecarts")
    if r.empty:
        return "# Bilan\n\nAucun relevé pour l'instant.\n"
    ts = pd.to_datetime(r["ts"])
    pas = ts.sort_values().diff().dt.total_seconds()
    suivi = pas[pas < 300].sum() / 3600
    out = ["# Bilan des incohérences", "",
           f"Du {ts.min():%d/%m/%Y %H:%M} au {ts.max():%d/%m/%Y %H:%M} UTC : {len(r)} passages, "
           f"{suivi:.1f} h réellement surveillées, {r['marches'].iloc[-1]} marchés dans "
           f"{r['groupes'].iloc[-1]} groupes au dernier passage.", "",
           "| En moyenne à chaque passage | Groupes |", "|---|---|",
           f"| Incohérents avant frais | {r['avant_frais'].mean():.1f} |",
           f"| Encore incohérents après frais et marge | {r['apres_frais'].mean():.1f} |",
           f"| Confirmés, carnets relus, sans doublon | {r['confirmes'].mean():.1f} |", ""]
    if e.empty:
        out.append("Aucun écart rentable confirmé.")
    else:
        e = fusionner(e)
        out += ["## Écarts confirmés", "",
                "Gain garanti maximal de chaque écart, frais déduits. L'argent reste bloqué "
                "jusqu'à la dernière échéance.", "",
                "| Argent bloqué | Écarts | Gain total | Mise totale | Gain médian | Durée médiane |",
                "|---|---|---|---|---|---|"]
        for nom, g in ((f"{RAPIDE_J} jours ou moins", e[e["jours"] <= RAPIDE_J]),
                       (f"plus de {RAPIDE_J} jours", e[e["jours"] > RAPIDE_J])):
            if len(g):
                out.append(f"| {nom} | {len(g)} | {g['gain'].sum():.2f} $ | {g['mise'].sum():.0f} $ | "
                           f"{g['gain'].median():.2f} $ | {duree(g['duree_s'].median())} |")
        out += ["", "| Famille | Écarts | Gain total |", "|---|---|---|"]
        for f, g in sorted(e.groupby("famille"), key=lambda x: -x[1]["gain"].sum()):
            out.append(f"| {f} | {len(g)} | {g['gain'].sum():.2f} $ |")
        out += ["", "## Les 15 plus gros", ""]
        for _, l in e.nlargest(15, "gain").iterrows():
            out.append(f"- **{l['gain']:.2f} $ pour {l['mise']:.0f} $** ({l['rendement']:.1%}, soit "
                       f"{l['annuel']:.0%} par an), bloqué {l['jours']:.0f} j, visible "
                       f"{duree(l['duree_s'])}, le {l['debut']:%d/%m %H:%M}")
            for j in json.loads(l["jambes"]):
                out.append(f"    - {j['cote']} à {j['prix']:.3f} × {j['quantite']:.0f} : {j['marche']}")
    couts = pd.DataFrame([json.loads(c) for c in r["couts"]])
    out += ["", "## À quelle distance d'un écart ?", "",
            "Coût, frais compris, du panier le moins cher qui rapporte 1 $ à coup sûr. "
            "Sous 1, il y a un gain.", "", "| Famille | Meilleur | Médian |", "|---|---|---|"]
    for f in couts.min().sort_values().index:
        out.append(f"| {f} | {couts[f].min():.4f} | {couts[f].median():.4f} |")
    return "\n".join(out) + "\n"


def main() -> None:
    txt = rapport()
    print(txt)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "bilan.md").write_text(txt, encoding="utf-8")


if __name__ == "__main__":
    main()
